"""Local review of decoded DDO capture bundles and external research references."""

from __future__ import annotations

import argparse
import csv
import difflib
import gzip
import hashlib
import json
import math
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Iterable
from uuid import uuid4

from .capture_quality import identify_zones, measure_loss

SCHEMA_VERSION = 1
PACKET_FILE = re.compile(r"packets\.part(\d+)\.jsonl\.gz")
EXPORT_FILES = {"README.md", "client_log.txt", "server_log.txt", "manifest.json"}
QUEST_UI = {"action_result", "panel", "dialogue", "dialogue_close", "banner", "objectives", "area_info", "xp_popup", "npc_speech"}
QUEST_REQUESTS = {"use_timed_object", "quest_entrance"}
REFERENCES = (
    ("DDO Nexus", "https://ddonexus.com/", "Quest objectives, NPC locations, maps and reported loot sightings."),
    ("Mapster", "https://beta.dungeonhelper.com/plugins/mapster/", "Live objects and community pins, plus route and map exports."),
    ("DDO DAT Reader API", "https://github.com/morrikan/ddo-dat-api", "Independent property collections, object IDs and treasure tables."),
    ("Dungeon Helper game data", "https://dungeonhelper.com/ai/", "Quest XP and favor by difficulty, arcs, spells and recipes."),
    ("DDOBuilderV2", "https://github.com/Maetrim/DDOBuilderV2", "Character templates, feat and enhancement prerequisites."),
    ("Fred and Trove", "https://dungeonhelper.com/", "Character build and inventory exports for test fixtures."),
    ("DDO Gear Planner", "https://github.com/illusionistpm/ddo-gear-planner", "Equipment, augments, filigrees and set bonuses."),
    ("DDO Quest Tracker", "https://github.com/Kiytan/DDOQT-DHPlugin", "Per-character completion, difficulty and favor CSV exports."),
    ("DDO Puzzles", "https://grimorde.com/ddo-puzzles/", "Puzzle inputs, layouts and expected outcomes."),
    ("DDO Lite Tools", "https://github.com/ChristopherGLewis/ddo-lite-tools", "Independent build and Cannith crafting reference."),
    ("dclog", "https://github.com/n0la/dclog", "Historical reference for classifying combat-log events."),
    ("DDO Audit", "https://www.ddoaudit.com/about", "Population and grouping context for prioritizing playtesting."),
)


def file_fingerprint(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def write_json(path: Path, data: Any) -> None:
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temporary.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def packet_files(folder: Path) -> list[Path]:
    parts = [(int(match[1]), p) for p in folder.iterdir()
             if (match := PACKET_FILE.fullmatch(p.name)) and p.is_file() and not p.is_symlink()]
    parts.sort()
    if [number for number, _ in parts] != list(range(1, len(parts) + 1)) or not parts:
        raise ValueError("Expected consecutive capture parts beginning with packets.part01.jsonl.gz.")
    return [path for _, path in parts]


def artifact_info(path: Path) -> dict[str, Any]:
    return {"name": path.name, "bytes": path.stat().st_size, "sha256": file_fingerprint(path)}


def export_files(folder: Path) -> list[Path]:
    parts = packet_files(folder)
    documents = sorted(p for p in folder.iterdir() if p.name in EXPORT_FILES and p.is_file() and not p.is_symlink())
    manifest = load_manifest(folder)
    if manifest:
        artifacts = [artifact_info(p) for p in [*parts, *documents] if p.name != "manifest.json"]
        if manifest.get("files") != artifacts:
            raise ValueError("Capture files differ from the manifest. Decode the source again before publishing.")
    return [*parts, *documents]


def load_manifest(folder: Path) -> dict[str, Any]:
    path = folder / "manifest.json"
    if not path.exists():
        return {}
    if path.is_symlink():
        raise ValueError("A capture manifest must be a regular file in the session folder.")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("Unsupported capture manifest version.")
    return data


def read_records(folder: Path) -> Iterable[dict[str, Any]]:
    files = export_files(folder)
    for path in files:
        if not PACKET_FILE.fullmatch(path.name):
            continue
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            for line_number, line in enumerate(handle, 1):
                try:
                    row = json.loads(line)
                    if not isinstance(row, dict) or not isinstance(row.get("t"), (int, float)) or not math.isfinite(row["t"]):
                        raise ValueError("Expected a record with a finite timestamp.")
                except ValueError as exc:
                    raise ValueError(f"{path.name}:{line_number}: {exc}") from exc
                yield row


def session_manifest(
    folder: Path, records: list[dict], markers: list[dict], zones: list[dict], loss: dict,
    *, mode: str, install: Path | None, stats: dict[str, Any], log_highlights: list[str],
    revision: str = "", content_revision: str | None = None,
) -> dict[str, Any]:
    from . import __version__
    from . import capture_decode

    client = {}
    if install is not None:
        for name in ("dndclient64.exe", "client_general.dat"):
            path = install / name
            if path.is_file():
                try:
                    client[name] = artifact_info(path)
                except OSError:
                    continue
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "ddo_capture",
        "mode": mode,
        "decoder": {"version": __version__, "commit": revision or None,
                    "sha256": file_fingerprint(Path(capture_decode.__file__))},
        "offline_world_content": content_revision,
        "local_client_fingerprints": client,
        "duration_seconds": records[-1]["t"] if records else 0,
        "stats": stats,
        "quality": loss,
        "zones": zones,
        "markers": sorted(markers, key=lambda row: row["t"]),
        "client_log_highlights": log_highlights,
        "files": [artifact_info(p) for p in export_files(folder)],
    }


def capture_context(folder: Path, rows: list[dict]) -> dict[str, Any]:
    manifest = load_manifest(folder)
    if manifest:
        return manifest
    return {"zones": identify_zones(rows), "markers": [], "quality": measure_loss(rows), "mode": "legacy"}


def observed_spawns(rows: Iterable[dict], begin: float, entry_seconds: float) -> list[dict[str, Any]]:
    spawns: dict[tuple[Any, str], dict[str, Any]] = {}
    positions: dict[tuple[Any, str], dict[str, Any]] = {}
    for row in rows:
        for movement in row.get("entity_moves", []):
            coords = [movement.get(axis) for axis in ("x", "y", "z")]
            if movement.get("iid") and all(isinstance(v, (int, float)) and math.isfinite(v) for v in coords):
                positions.setdefault((row.get("port"), movement["iid"]), {
                    "xyz": [round(v, 2) for v in coords],
                    "landblock": movement.get("landblock"), "room": movement.get("room"),
                })
        for spawn in row.get("spawn", []):
            if not spawn.get("iid") or not spawn.get("did"):
                continue
            key = (row.get("port"), spawn["iid"])
            observed = spawns.setdefault(key, {
                "did": spawn["did"], "name": spawn.get("name") or "",
                "time": round(row["t"] - begin, 3),
                "phase": "entry" if row["t"] <= begin + entry_seconds else "later",
            })
            if not observed["name"]:
                observed["name"] = spawn.get("name") or ""
    for key, observed in spawns.items():
        observed["first_position"] = positions.get(key)
    return sorted(spawns.values(), key=lambda spawn: (spawn["time"], spawn["did"]))


def select_records(
    rows: list[dict], context: dict, zone: str | None, start: float | None, end: float | None,
) -> tuple[list[dict], float]:
    if not rows:
        raise ValueError("Capture has no packet records.")
    begin = rows[0]["t"] if start is None else start
    cutoff = rows[-1]["t"] if end is None else end
    ports = set()
    if zone:
        matches = [hint for hint in context["zones"]
                   if zone.casefold() in (hint["key"].casefold(), hint["name"].casefold())]
        if len(matches) != 1:
            raise ValueError(f"Could not identify a single zone for {zone!r}. Check the manifest or use explicit times.")
        hint = matches[0]
        ports.add(hint["port"])
        # Zone name hints can occur after the first packets. Supply an explicit start for entry comparisons.
        begin = hint["t0"] if start is None else start
        cutoff = hint["t1"] if end is None else end
    if cutoff < begin:
        raise ValueError("End time must be at or after start time.")
    if not math.isfinite(begin) or not math.isfinite(cutoff):
        raise ValueError("Capture times must be finite.")
    selected = [row for row in rows if begin <= row["t"] <= cutoff and (not ports or row.get("port") in ports)]
    if not selected:
        raise ValueError("No records match the selected interval.")
    return selected, begin


def coverage(folder: Path, *, zone: str | None = None, start: float | None = None,
             end: float | None = None, entry_seconds: float = 10.0, reference: Path | None = None) -> dict[str, Any]:
    rows = list(read_records(folder))
    context = capture_context(folder, rows)
    selected, begin = select_records(rows, context, zone, start, end)
    entities = observed_spawns(selected, begin, entry_seconds)
    first = [entity for entity in entities if entity["phase"] == "entry"]
    later = [entity for entity in entities if entity["phase"] == "later"]
    first_ids = {entity["did"] for entity in first}
    wanted = read_references(reference) if reference else []
    seen_ids = {entity["did"].casefold() for entity in entities}
    seen_names = {entity["name"].casefold() for entity in entities if entity["name"]}
    observed, unresolved = [], []
    for item in wanted:
        found = item.get("did", "").casefold() in seen_ids if item.get("did") else item["name"].casefold() in seen_names
        (observed if found else unresolved).append(item)
    return {
        "schema_version": SCHEMA_VERSION, "kind": "zone_coverage", "session": folder.name,
        "zone": zone, "zone_hints": context["zones"], "window_start": begin,
        "window_end": selected[-1]["t"], "entry_seconds": entry_seconds,
        "window_basis": "explicit start" if start is not None else ("inferred zone hint" if zone else "first capture record"),
        "quality": measure_loss(selected), "records": len(selected),
        "counts": {"entry_entities": len(first), "later_entities": len(later),
                   "entry_templates": len(first_ids),
                   "templates_first_seen_later": len({entity["did"] for entity in later} - first_ids)},
        "entities": entities, "reference_observed": observed, "reference_unobserved": unresolved,
    }


def compare_zone_coverage(entry: dict, walkthrough: dict) -> dict:
    def counts(report: dict) -> Counter:
        return Counter(entity["did"] for entity in report["entities"])

    left, right = counts(entry), counts(walkthrough)
    names = {entity["did"]: entity["name"] for entity in walkthrough["entities"] if entity["name"]}
    return {
        "schema_version": SCHEMA_VERSION, "kind": "zone_coverage_comparison",
        "entry": entry["session"], "walkthrough": walkthrough["session"],
        "entry_quality": entry["quality"], "walkthrough_quality": walkthrough["quality"],
        "new_templates": [{"did": did, "name": names.get(did, ""), "count": right[did]}
                          for did in sorted(right.keys() - left.keys())],
        "count_changes": [{"did": did, "name": names.get(did, ""), "entry": left[did], "walkthrough": right[did]}
                          for did in sorted(left.keys() | right.keys()) if left[did] != right[did]],
    }


def read_references(path: Path) -> list[dict[str, str]]:
    """Load a manually curated CSV of public/reference observations; network access is unnecessary."""
    with path.open(encoding="utf-8-sig", newline="") as handle:
        table = csv.DictReader(handle)
        if not table.fieldnames or not {"name", "source"}.issubset(table.fieldnames):
            raise ValueError("Reference CSV must have name and source columns. did and kind are optional.")
        result = []
        for number, row in enumerate(table, 2):
            fields = {k: (row.get(k) or "").strip() for k in ("name", "source", "did", "kind")}
            if not fields["name"] or not fields["source"]:
                raise ValueError(f"Reference CSV row {number} needs a name and source.")
            result.append(fields)
        return result


def quest_events(rows: Iterable[dict], markers: Iterable[dict], begin: float, end: float) -> list[dict]:
    events = []
    for row in rows:
        for field, allowed in (("requests", QUEST_REQUESTS), ("ui", QUEST_UI)):
            for item in row.get(field, []):
                if item.get("kind") in allowed:
                    event = {"time": round(row["t"] - begin, 3), "event": item["kind"], "source": field}
                    if field == "ui" and (strings := row.get("strings")):
                        event["packet_strings"] = strings[:8]
                    events.append(event)
    for item in markers:
        if begin <= item["t"] <= end:
            events.append({"time": round(item["t"] - begin, 3), "event": "marker", "source": "note", "note": item["marker"]})
    return sorted(events, key=lambda event: event["time"])


def timeline(folder: Path, *, zone: str | None = None, start: float | None = None,
             end: float | None = None, marker: str | None = None) -> tuple[list[dict], dict, dict]:
    rows = list(read_records(folder))
    context = capture_context(folder, rows)
    if marker:
        matches = [item["t"] for item in context["markers"] if item["marker"].strip().casefold() == marker.strip().casefold()]
        if len(matches) != 1:
            raise ValueError(f"{folder.name}: expected exactly one marker called {marker!r}.")
        start = matches[0]
    selected, begin = select_records(rows, context, zone, start, end)
    window = {"start": begin, "end": selected[-1]["t"], "quality": measure_loss(selected)}
    return quest_events(selected, context["markers"], begin, window["end"]), context, window


def compare(reference: Path, candidate: Path, *, zone: str | None = None, marker: str | None = None,
            reference_end: float | None = None, candidate_end: float | None = None, match_text: bool = False) -> dict:
    left, left_context, left_window = timeline(reference, zone=zone, marker=marker, end=reference_end)
    right, right_context, right_window = timeline(candidate, zone=zone, marker=marker, end=candidate_end)
    left = [event for event in left if event["source"] != "note"]
    right = [event for event in right if event["source"] != "note"]
    if len(left) + len(right) > 12_000:
        raise ValueError("Narrow the comparison to a single zone or a marker closer to the action.")

    def key(event: dict) -> tuple:
        return event["source"], event["event"], tuple(event.get("packet_strings", [])) if match_text else ()

    matcher = difflib.SequenceMatcher(None, list(map(key, left)), list(map(key, right)), autojunk=False)
    differences = [{"change": tag, "reference_index": i, "candidate_index": j,
                    "reference": left[i:i_end], "candidate": right[j:j_end]}
                   for tag, i, i_end, j, j_end in matcher.get_opcodes() if tag != "equal"]
    return {
        "schema_version": SCHEMA_VERSION, "kind": "capture_comparison", "zone": zone, "aligned_on": marker,
        "matches_packet_strings": match_text,
        "reference": {"session": reference.name, "events": len(left), "window": left_window,
                      "decoder": left_context.get("decoder"), "client_log_highlights": left_context.get("client_log_highlights", [])},
        "candidate": {"session": candidate.name, "events": len(right), "window": right_window,
                      "decoder": right_context.get("decoder"), "client_log_highlights": right_context.get("client_log_highlights", [])},
        "first_difference": differences[0] if differences else None, "differences": differences,
    }


def draft(folder: Path, *, zone: str | None = None, start: float | None = None, end: float | None = None) -> dict:
    events, context, window = timeline(folder, zone=zone, start=start, end=end)
    return {
        "schema_version": SCHEMA_VERSION, "kind": "quest_draft", "zone": zone, "session": folder.name,
        "status": "needs_review", "window": window, "mode": context.get("mode"),
        "event_counts": dict(Counter(event["event"] for event in events)),
        "observations": events, "reviewed_rules": [],
    }


def add_parser(subparsers: Any) -> None:
    parser = subparsers.add_parser("research", help="Review decoded captures and prepare quest evidence")
    actions = parser.add_subparsers(dest="research_action", required=True)
    for name, label in (("coverage", "List objects observed at entry and later"),
                        ("draft", "Produce a reviewable quest timeline")):
        command = actions.add_parser(name, help=label)
        command.add_argument("session", type=Path)
        command.add_argument("--zone", help="Exact zone name or capture zone key")
        command.add_argument("--start", type=float, help="Start in capture seconds")
        command.add_argument("--end", type=float, help="End in capture seconds")
        command.add_argument("--output", type=Path, help="Save JSON for the Research page")
        if name == "coverage":
            command.add_argument("--entry-seconds", type=float, default=10.0)
            command.add_argument("--reference", type=Path, help="CSV with name, source and optional did, kind")
    comparison = actions.add_parser("compare", help="Compare the observed quest event order between two sessions")
    comparison.add_argument("reference", type=Path)
    comparison.add_argument("candidate", type=Path)
    comparison.add_argument("--zone")
    comparison.add_argument("--marker", help="Start both timelines at a shared named marker")
    comparison.add_argument("--reference-end", type=float, help="End in reference capture seconds")
    comparison.add_argument("--candidate-end", type=float, help="End in candidate capture seconds")
    comparison.add_argument("--match-text", action="store_true", help="Compare packet-wide string annotations as well as event types")
    comparison.add_argument("--output", type=Path)
    zones = actions.add_parser("compare-zone", help="Compare template coverage from an entry and walkthrough")
    zones.add_argument("entry", type=Path, help="Entry-only decoded session")
    zones.add_argument("walkthrough", type=Path, help="Walkthrough decoded session")
    zones.add_argument("--zone", required=True)
    zones.add_argument("--entry-start", type=float)
    zones.add_argument("--walkthrough-start", type=float)
    zones.add_argument("--output", type=Path)
    validator = actions.add_parser("validate-quest", help="Validate a JSON or JSON.GZ runtime quest definition")
    validator.add_argument("quest", type=Path)
    scenario = actions.add_parser("test-quest", help="Exercise a quest definition with a headless scenario")
    scenario.add_argument("quest", type=Path)
    scenario.add_argument("scenario", type=Path)
    scenario.add_argument("--output", type=Path)
    scenario.add_argument("--minimize", type=Path, metavar="SCENARIO_JSON",
                          help="Save a smaller scenario that reproduces the same failed expectation")
    checkpoint = actions.add_parser("checkpoint", help="Copy an offline SQLite save to a new disposable database")
    checkpoint.add_argument("database", type=Path)
    checkpoint.add_argument("snapshot", type=Path)
    plan = actions.add_parser("plan-tests", help="Generate quest test cases covering every valid pair of conditions")
    plan.add_argument("conditions", type=Path, help="JSON with dimensions and optional exclude rules")
    plan.add_argument("--output", type=Path)
    content = actions.add_parser("content-version", help="Fingerprint quest and world data independently of the app")
    content.add_argument("data", type=Path, help="Path to the application's data folder")
    content.add_argument("--output", type=Path)
    tree = actions.add_parser("tree", help="Packet -> sub-object -> decoded field tree (aclogview style)")
    tree.add_argument("session", type=Path)
    tree.add_argument("--start", type=float, help="Start in capture seconds")
    tree.add_argument("--end", type=float, help="End in capture seconds")
    tree.add_argument("--port", type=int, help="Only this server port")
    tree.add_argument("--dir", choices=("C->S", "S->C"), help="Only one direction")
    tree.add_argument("--grep", help="Only packets whose names, flags, strings or bytes contain this text")
    tree.add_argument("--limit", type=int, default=2000, help="Most packets to include (default 2000)")
    tree.add_argument("--output", type=Path, help="Save JSON for the Research page")
    actions.add_parser("sources", help="List DDO research tools")


def content_version(data: Path) -> dict:
    paths = [p for name in ("quests", "zones") for p in (data / name).glob("*.json.gz") if p.is_file()]
    paths += [p for name in ("zone_catalog.json.gz", "zone_heightmaps.json.gz")
              if (p := data / name).is_file()]
    if not paths:
        raise ValueError("No quest or zone content found.")
    files = [{"path": path.relative_to(data).as_posix(), "sha256": file_fingerprint(path)} for path in sorted(paths)]
    revision = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
    return {"schema_version": SCHEMA_VERSION, "kind": "world_content", "revision": revision, "files": files}


def main(args: argparse.Namespace) -> int:
    import sqlite3
    from .quest_lab import load_document, minimize_scenario, pairwise_plan, run_scenario, save_checkpoint, validate_quest

    try:
        action = args.research_action
        success = True
        if action == "sources":
            result = [{"name": name, "url": url, "use": use} for name, url, use in REFERENCES]
        elif action == "compare":
            result = compare(args.reference, args.candidate, zone=args.zone, marker=args.marker,
                             reference_end=args.reference_end, candidate_end=args.candidate_end, match_text=args.match_text)
        elif action == "compare-zone":
            result = compare_zone_coverage(
                coverage(args.entry, zone=args.zone, start=args.entry_start),
                coverage(args.walkthrough, zone=args.zone, start=args.walkthrough_start),
            )
        elif action == "validate-quest":
            errors = validate_quest(load_document(args.quest))
            result = {"valid": not errors, "errors": errors}
            success = not errors
        elif action == "test-quest":
            quest, scenario = load_document(args.quest), load_document(args.scenario)
            result = run_scenario(quest, scenario)
            success = result["passed"]
            if args.minimize:
                if args.minimize.resolve() in (args.scenario.resolve(), args.quest.resolve()):
                    raise ValueError("Write a minimized scenario to a different file.")
                write_json(args.minimize, minimize_scenario(quest, scenario))
        elif action == "checkpoint":
            result = save_checkpoint(args.database, args.snapshot)
        elif action == "plan-tests":
            result = pairwise_plan(load_document(args.conditions))
        elif action == "tree":
            from .message_tree import build_tree

            if args.limit <= 0:
                raise ValueError("The packet limit must be positive.")
            result = build_tree(read_records(args.session), start=args.start, end=args.end, port=args.port,
                                direction=args.dir, grep=args.grep, limit=args.limit)
        elif action == "content-version":
            result = content_version(args.data)
        elif action == "coverage":
            if not math.isfinite(args.entry_seconds) or args.entry_seconds < 0:
                raise ValueError("Entry duration must be finite and nonnegative.")
            result = coverage(args.session, zone=args.zone, start=args.start, end=args.end,
                              entry_seconds=args.entry_seconds, reference=args.reference)
        else:
            result = draft(args.session, zone=args.zone, start=args.start, end=args.end)
        if output := getattr(args, "output", None):
            write_json(output, result)
            print(output)
        else:
            print(json.dumps(result, indent=2, allow_nan=False))
        return 0 if success else 1
    except (OSError, ValueError, EOFError, KeyError, TypeError, sqlite3.Error) as exc:
        print(f"Research error: {exc}", file=sys.stderr)
        return 1


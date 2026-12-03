"""Compare an offline playthrough capture with the live reference, zone by zone.

Usage:
    python tools/compare_sessions.py --db strings.db <live session dir> <offline session dir> [report.md]

Both arguments are capture sessions as uploaded by the capture tool (`packets.partNN.jsonl.gz`).
For every zone the offline run visited, its quest messages (objectives, banners, dialogue windows) are
lined up against the live visit to the same zone. The report shows:

* how many of the live quest messages the offline run reproduced, and in what order
* the FIRST live message the offline run never sent: where the script stalled, plus what the live
  player had just done (used X / killed Y / walked to Z), which is what to try or fix
* messages the offline run sent that live never did
* combat/physics totals (kills, deaths, monster movement, physics replies, XP) side by side
* the player's own notes (markers) from the offline recording, with times
"""

from __future__ import annotations

import difflib
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import build_grotto_quest as G  # noqa: E402
import build_quest_scripts as Q  # noqa: E402
import build_zone_streams as Z  # noqa: E402
from ddo_offline.capture_decode import annotate, load_string_tokens  # noqa: E402


def load_all(session_dir: Path) -> list[dict]:
    files = sorted(session_dir.glob("packets.part*.jsonl.gz")) if session_dir.is_dir() else [session_dir]
    import gzip
    import json

    recs: list[dict] = []
    for f in files:
        with gzip.open(f, "rt", encoding="utf-8") as fh:
            recs.extend(json.loads(line) for line in fh if line.strip())
    recs.sort(key=lambda r: r.get("t", 0.0))
    return recs


def name_visit(s: dict, tokens) -> str:
    counts: Counter = Counter()
    for r in s["recs"]:
        if r["dir"] != "S->C":
            continue
        for h, d in r.get("pieces", []):
            if h.startswith(("0240", "0250")):
                for txt in annotate([(bytes.fromhex(h), bytes.fromhex(d))], "S->C", tokens).get("strings", []):
                    if txt in Z.ZONES or txt in Z.ZONE_HINTS:
                        counts[txt] += 1
    hint = next((Z.ZONE_HINTS[t] for t in Z.ZONE_HINTS if counts.get(t)), None)
    if hint:
        return hint[1]
    return Z.ZONES.get(counts.most_common(1)[0][0], "") if counts else ""


def quest_messages(recs: list[dict], tokens) -> list[tuple[float, str]]:
    out = []
    for t, kind, strings in Q._ui_events(recs, tokens):
        key = f"{kind}: " + " | ".join(x.replace("\n", " ")[:60] for x in strings[:2])
        if not out or out[-1][1] != key:
            out.append((t, key))
    return out


def totals(recs: list[dict]) -> dict[str, int]:
    died = G.deaths(recs)
    moves = sum(len(r.get("entity_moves", [])) for r in recs)
    if not moves:
        moves = sum(
            1 for r in recs if r["dir"] == "S->C" for h, _ in r.get("pieces", []) if h.startswith("030002") and h[26:28] == "53"
        )
    phys = sum(len(r.get("physics", [])) for r in recs)
    player_deaths = 0
    for r in recs:
        for p in r.get("physics", []):
            tr = p.get("trailer", "")
            if isinstance(tr, str) and len(tr) >= 22 and tr[20:22] == "03":
                player_deaths += 1
                break
    xp = sum(v for _t, v in Q._xp_changes(recs))
    return {"monsters killed": len(died), "monster/NPC movement updates": moves, "physics replies": phys,
            "physics replies while dead": player_deaths, "XP gained": xp}


def what_player_did(recs: list[dict], t: float) -> str:
    acts = [a for a in Q._client_actions(recs) if t - 20 <= a[0] <= t]
    died = [i for i, dt in G.deaths(recs).items() if t - 5 <= dt <= t]
    parts = []
    if acts:
        last = acts[-1]
        parts.append("dialogue click" if last[1] == "click" else f"used {last[2]}")
    if died:
        parts.append(f"killed {len(died)} monster(s)")
    if not parts:
        pos = G.player_positions([r for r in recs if r["t"] <= t])
        if pos:
            x, y, z = pos[-1][1:]
            parts.append(f"walked to ({x:.1f}, {y:.1f}, {z:.1f})")
    return ", ".join(parts) or "?"


def compare(live_dir: Path, offline_dir: Path, tokens) -> str:
    live_recs, off_recs = load_all(live_dir), load_all(offline_dir)
    live_visits = [v for v in Z.split_sessions([r for r in live_recs if r.get("port") not in (2900, 9006)])]
    off_visits = [v for v in Z.split_sessions([r for r in off_recs if r.get("port") not in (2900, 9006)])]
    for v in live_visits + off_visits:
        v["slug"] = name_visit(v, tokens)
    lines = ["# Offline vs live comparison", ""]
    lines.append(f"Live zones visited: {', '.join(v['slug'] or '?' for v in live_visits)}")
    lines.append(f"Offline zones visited: {', '.join(v['slug'] or '?' for v in off_visits)}")
    lines.append("")
    for ov in off_visits:
        slug = ov["slug"]
        cands = [lv for lv in live_visits if lv["slug"] == slug]
        lines.append(f"## {slug or 'unknown zone'}")
        if not cands:
            lines += ["No live reference for this zone.", ""]
            continue
        lv = max(cands, key=lambda v: len(v["recs"]))
        lm, om = quest_messages(lv["recs"], tokens), quest_messages(ov["recs"], tokens)
        lk, ok = [k for _, k in lm], [k for _, k in om]
        sm = difflib.SequenceMatcher(a=lk, b=ok, autojunk=False)
        matched = sum(b.size for b in sm.get_matching_blocks())
        pct = 100.0 * matched / len(lk) if lk else 100.0
        lines.append(f"Quest messages reproduced: **{matched}/{len(lk)} ({pct:.0f}%)**, offline sent {len(ok)}.")
        missing = [(i1, i2) for tag, i1, i2, _j1, _j2 in sm.get_opcodes() if tag in ("delete", "replace")]
        if missing:
            i = missing[0][0]
            t_live, key = lm[i]
            t0 = lv["recs"][0]["t"]
            lines.append("")
            lines.append(f"**First live message the offline run never sent** (live +{t_live - t0:.0f}s into the zone):")
            lines.append(f"- `{key}`")
            lines.append(f"- live player had just: {what_player_did(lv['recs'], t_live)}")
            more = [lm[j][1] for a, b in missing for j in range(a, b)][1:8]
            if more:
                lines.append("- also missing: " + "; ".join(f"`{m}`" for m in more))
        extra = [ok[j] for tag, _i1, _i2, j1, j2 in sm.get_opcodes() if tag in ("insert", "replace") for j in range(j1, j2)]
        if extra:
            lines.append("")
            lines.append("Offline-only messages: " + "; ".join(f"`{e}`" for e in extra[:8]))
        lt, ot = totals(lv["recs"]), totals(ov["recs"])
        lines.append("")
        lines.append("| | live | offline |")
        lines.append("|---|---|---|")
        for k in lt:
            lines.append(f"| {k} | {lt[k]} | {ot[k]} |")
        lines.append("")
    markers = [r for r in off_recs if r.get("marker")]
    if markers:
        lines.append("## Your notes")
        for r in markers:
            lines.append(f"- {r['t']:.0f}s: {r['marker']}")
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    db = None
    if argv[:1] == ["--db"]:
        db, argv = Path(argv[1]), argv[2:]
    if len(argv) < 2:
        print(__doc__)
        return 2
    tokens = load_string_tokens(db)
    if not tokens:
        print("need --db with the full string tables")
        return 2
    report = compare(Path(argv[0]), Path(argv[1]), tokens)
    if len(argv) > 2:
        Path(argv[2]).write_text(report, encoding="utf-8")
    print(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

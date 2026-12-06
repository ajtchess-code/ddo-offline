"""Export quest template properties and their direct DAT references from a local install."""

import argparse
import gzip
import json
import re
import sys
from collections import Counter
from dataclasses import asdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ddo_offline.dat_reader import TurbineDatArchive  # noqa: E402
from ddo_offline.enum_reader import iter_enum_entries  # noqa: E402
from ddo_offline.gamelogic_records import (  # noqa: E402
    parse_quest_dungeon_events,
    parse_quest_payload_prefix,
    parse_quest_slot_table,
    parse_template_header,
)
from ddo_offline.property_schema import MASTER_PROPERTY_LIST_DID, parse_property_definitions_bytes  # noqa: E402
from ddo_offline.string_table import iter_localized_strings  # noqa: E402
from ddo_offline.weenie_reader import parse_weenie_properties  # noqa: E402


def references(value, path=()):
    """Yield typed DID candidates with their property paths."""
    if isinstance(value, dict):
        for key, child in value.items():
            yield from references(child, (*path, key))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from references(child, (*path, index))
    elif isinstance(value, str) and re.fullmatch(r"0x[0-9A-Fa-f]{8}", value):
        if path and path[-1] != "token_id":
            did = int(value, 16)
            if did >> 24 in (0x07, 0x0A, 0x0C, 0x25, 0x2A, 0x70, 0x78, 0x79):
                yield did, path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("install", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    root = args.install
    logic = root / "client_gamelogic.dat"
    general = root / "client_general.dat"
    english = root / "client_local_English.dat"
    strings = {(table, token): value for table, token, value in iter_localized_strings(english)}
    enums = {}
    for did, value, name in iter_enum_entries(general):
        enums.setdefault(did, {})[value] = name
    index = {}
    for file in (logic, general, english, *sorted(root.glob("client_sound*.dat*"))):
        with TurbineDatArchive(file) as arc:
            for entry in arc.iter_entries():
                index.setdefault(entry.did, file.name)

    args.out.mkdir(parents=True, exist_ok=True)
    totals = Counter()
    missing = Counter()
    with TurbineDatArchive(logic) as arc, gzip.open(
        args.out / "quest-templates.jsonl.gz", "wt", encoding="utf-8"
    ) as export:
        master = arc.find_entry(MASTER_PROPERTY_LIST_DID)
        definitions = parse_property_definitions_bytes(arc.read_entry_data(master))
        for entry in arc.iter_entries():
            if entry.did >> 24 != 0x70:
                continue
            header_data = arc.read_entry_data(entry)
            header = parse_template_header(header_data)
            if header is None or header.kind != "quest":
                continue
            totals["quest_headers"] += 1
            section = header.quest_section
            prefix = None
            slot_table = None
            dungeon_events = None
            if section is not None:
                prefix = parse_quest_payload_prefix(header_data, section)
                if prefix is not None:
                    slot_table = parse_quest_slot_table(header_data, section, prefix)
                    if slot_table is not None:
                        totals["decoded_quest_slot_tables"] += 1
                        totals["quest_slot_table_entries"] += len(slot_table.entries)
                        dungeon_events = parse_quest_dungeon_events(header_data, section, slot_table)
                        if dungeon_events is not None:
                            totals["verified_quest_event_tables"] += 1
                            totals["quest_header_dungeon_events"] += len(dungeon_events)
                            totals["quest_event_tagged_blocks"] += sum(
                                event.tagged_fields is not None for event in dungeon_events
                            )
                            totals["quest_event_text_slots"] += sum(len(event.text_slots) for event in dungeon_events)
                            totals["quest_events_with_slot_bounds"] += sum(
                                event.header_slot_ref is not None and event.last_slot_before_next_event is not None
                                for event in dungeon_events
                            )
                    totals["decoded_quest_payload_prefixes"] += 1
                    totals["quest_payloads_with_extra_entries"] += bool(prefix.extra_entries)
                totals["decoded_quest_header_sections"] += 1
                totals["quest_header_slot_ids"] += len(section.slot_ids)
            record_id = 0x79000000 | (entry.did & 0xFFFFFF)
            record = arc.find_entry(record_id)
            if record is None:
                totals["missing_property_records"] += 1
                continue
            decoded = parse_weenie_properties(arc.read_entry_data(record), definitions, strings, enums)
            full = decoded["decoded_properties"] == decoded["declared_properties"]
            totals["complete_property_records" if full else "partial_property_records"] += 1
            props = decoded["properties"]
            totals["dungeon_quests" if props.get("Quest_IsDungeonQuest") else "other_quest_templates"] += 1
            refs = []
            for did, path in references(props):
                archive = index.get(did)
                if archive is None:
                    missing[f"0x{did:08X}"] += 1
                refs.append({"did": f"0x{did:08X}", "path": path, "archive": archive})
            totals["reference_occurrences"] += len(refs)
            export.write(json.dumps({
                "did": entry.did_hex,
                "property_did": record.did_hex,
                "complete": full,
                "header_section": asdict(section) if section is not None else None,
                "header_payload_prefix": asdict(prefix) if prefix is not None else None,
                "header_slot_table": asdict(slot_table) if slot_table is not None else None,
                "header_dungeon_events": (
                    [asdict(event) for event in dungeon_events] if dungeon_events is not None else None
                ),
                "header_links": [f"0x{did:08X}" for did in header.links],
                "properties": props,
                "references": refs,
            }, ensure_ascii=False) + "\n")
    summary = {
        **totals,
        "unresolved_reference_candidates": dict(sorted(missing.items())),
        "unresolved_reference_occurrences": sum(missing.values()),
    }
    (args.out / "coverage.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(dict(totals), len(missing), "unresolved distinct reference candidates", flush=True)


if __name__ == "__main__":
    main()

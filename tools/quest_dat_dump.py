"""Export quest event definitions and matching placement evidence from a local DDO install."""

from __future__ import annotations

import argparse
import json
import sys
from contextlib import ExitStack
from dataclasses import asdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ddo_offline import areas, templates  # noqa: E402
from ddo_offline.cellmesh import DungeonReader  # noqa: E402
from ddo_offline.dat_reader import TurbineDatArchive  # noqa: E402
from ddo_offline.enum_reader import iter_enum_entries  # noqa: E402
from ddo_offline.graphics_records import parse_places_table  # noqa: E402
from ddo_offline.npc_places import PLACES_TABLE_DID  # noqa: E402
from ddo_offline.placed_objects import parse_placed_objects  # noqa: E402
from ddo_offline.sound_records import parse_sound_record, sound_cue_media_did  # noqa: E402


def dictionaries(value):
    """Yield property collections, including collections nested inside arrays."""
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from dictionaries(child)
    elif isinstance(value, list):
        for child in value:
            yield from dictionaries(child)


def dungeon_events(properties, event_names, blocks):
    by_name = {}
    for block, objects in blocks.items():
        for obj in objects:
            by_name.setdefault(obj.name.casefold(), []).append({"cell_record": block, "id": obj.id})

    for key, value in properties.items():
        for collection in dictionaries(value):
            event = collection.get("DungeonEvent_Entry")
            if not isinstance(event, dict):
                continue
            event_id = event.get("DungeonEvent_ID")
            keywords = (
                event.get("DungeonEvent_SourceKeyword"),
                event.get("DungeonEvent_ScriptedEventKeyword"),
                event.get("DungeonEvent_DestinationKeyword"),
            )
            yield {
                "property": key,
                "event_name": event_names.get(event_id),
                "definition": value,
                "matching_named_objects": {
                    keyword: by_name[keyword.lstrip("*").casefold()]
                    for keyword in keywords
                    if isinstance(keyword, str) and keyword.lstrip("*").casefold() in by_name
                },
            }


def narration_assets(root: Path, cue_ids: set[int]) -> dict:
    sounds = {}
    with ExitStack() as stack:
        general = stack.enter_context(TurbineDatArchive(root / "client_general.dat"))
        media_paths = [root / "client_local_English.dat", *sorted(root.glob("client_sound*.dat*"))]
        media_archives = [
            stack.enter_context(TurbineDatArchive(path))
            for path in media_paths if path.is_file()
        ]
        for cue_id in sorted(cue_ids):
            cue = general.find_entry(cue_id)
            media_id = sound_cue_media_did(general.read_entry_data(cue)) if cue else None
            details = {"media_did": f"0x{media_id:08X}" if media_id else None}
            if media_id is not None:
                for archive in media_archives:
                    entry = archive.find_entry(media_id)
                    if entry is None:
                        continue
                    sound = parse_sound_record(archive.read_entry_data(entry))
                    if sound:
                        details.update(archive=archive.filepath.name, container=sound.container,
                                       audio_bytes=len(sound.audio))
                        break
            sounds[f"0x{cue_id:08X}"] = details
    return sounds


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ddo_dir", type=Path)
    parser.add_argument("quest", nargs="+", type=lambda value: int(value, 16),
                        help="Story quest or dungeon quest template ID in hexadecimal")
    parser.add_argument("--area", action="append", default=[], type=lambda value: int(value, 16),
                        help="Include named map placements for this area ID (repeatable)")
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()

    root = args.ddo_dir
    templates.configure(root)
    definitions = templates.property_definitions()
    event_enum = next(prop.enum_did for prop in definitions.values() if prop.name == "DungeonEvent_ID")
    general = root / "client_general.dat"
    event_names = {value: name for enum, value, name in iter_enum_entries(general) if enum == event_enum}
    with TurbineDatArchive(general) as archive:
        places = parse_places_table(archive.read_entry_data(archive.find_entry(PLACES_TABLE_DID)))
    area_by_id = {area.did: area for area in areas.build_area_catalog(root)}
    reader = DungeonReader(root)
    quests = {}
    cue_ids = set()
    for quest in args.quest:
        quest_props = templates.template_properties(quest)
        if not quest_props:
            parser.error(f"Template 0x{quest:08X} was not found")
        goals = [
            int(section["Quest_GoalAdvancer"], 16)
            for section in dictionaries(quest_props)
            if section.get("Quest_GoalAdvancementType") == "dungeon quest" and section.get("Quest_GoalAdvancer")
        ]
        if quest_props.get("Quest_IsDungeonQuest"):
            goals = [quest]
        dungeons = {}
        for goal in dict.fromkeys(goals):
            props = templates.template_properties(goal) or {}
            cue_ids.update(
                int(value, 16)
                for collection in dictionaries(props)
                for key, value in collection.items()
                if key in ("DMText_Sound", "DMText_Sound_Loc") and isinstance(value, str)
                and value.startswith("0x2A")
            )
            area_id = int(props.get("Quest_DestinationAreaDID") or "0", 16)
            area = area_by_id.get(area_id)
            spawn = areas.spawn_point(reader, area) if area else None
            map_places = [p for p in places if p.area == area_id]
            candidate_blocks = {(p.region, *p.landblock) for p in map_places}
            if spawn:
                candidate_blocks.add((spawn[0], area.block_x, area.block_y))
            blocks = {}
            for region, x, y in sorted(candidate_blocks):
                cell_record = 0x80200000 | region << 16 | x << 8 | y
                with TurbineDatArchive(root / f"client_cell_{region}.dat") as archive:
                    entry = archive.find_entry(cell_record)
                    if entry is not None:
                        blocks[f"0x{cell_record:08X}"] = parse_placed_objects(
                            archive.read_entry_data(entry), cell_record, definitions
                        )
            entrance = props.get("Teleport_Destination")
            dungeons[f"0x{goal:08X}"] = {
                "properties": props,
                "area": asdict(area) if area else None,
                "generic_spawn": spawn,
                "map_places": [asdict(p) for p in map_places],
                "cell_blocks": {block: [asdict(obj) for obj in objects] for block, objects in blocks.items()},
                "entrance_candidates": [
                    {"cell_record": block, "id": obj.id, "position": obj.position}
                    for block, objects in blocks.items() for obj in objects
                    if entrance and obj.name == entrance
                ],
                "events": list(dungeon_events(props, event_names, blocks)),
            }
        quests[f"0x{quest:08X}"] = {
            "name": templates.resolve_string(quest_props.get("Quest_Name")),
            "properties": quest_props,
            "dungeons": dungeons,
        }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    selected_places = {}
    for area_id in dict.fromkeys(args.area):
        area = area_by_id.get(area_id)
        placements = []
        for place in places:
            if place.area != area_id:
                continue
            props = templates.template_properties(place.template) or {}
            placements.append({
                **asdict(place),
                "name": templates.resolve_string(props.get("Name")),
                "bestows": props.get("Quest_BestowList", []),
                "advances": props.get("Quest_AdvanceList", []),
                "script_table": props.get("Entity_ClassScriptTable"),
            })
        selected_places[f"0x{area_id:08X}"] = {"area": asdict(area) if area else None, "placements": placements}
    result = {
        "quests": quests,
        "selected_areas": selected_places,
        "narration_assets": narration_assets(root, cue_ids),
    }
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()

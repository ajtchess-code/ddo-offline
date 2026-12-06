"""The other record types in client_gamelogic.dat and client_general.dat.

| Range       | What                                    | Decoder                          |
|-------------|-----------------------------------------|----------------------------------|
| 0x70XXXXXX  | template header: script package, links  | parse_template_header            |
| 0x79XXXXXX  | template properties                     | weenie_reader.parse_weenie_properties |
| 0x47XXXXXX  | entity description (how a thing looks)  | parse_entity_desc                |
| 0x78XXXXXX  | movement / controller presets           | parse_property_record            |
| 0x23XXXXXX  | enum name tables (client_general.dat)   | enum_reader.parse_enum_mapper_bytes |
| 0x34000000  | property definitions                    | property_schema                  |
| 0x56000000  | WLIB, the compiled script library       | parse_wlib (container + text)    |
| 0x07XXXXXX  | node-graph scripts (effects, sound)     | script_graph_text (text only)    |
| 0x0cXXXXXX  | node-graph dialogue and logic           | script_graph_text (text only)    |
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Any, Optional

from .weenie_reader import _read_varint, parse_weenie_properties

# Script package id in a template header -> what kind of template it is (named from the
# properties the templates of each package carry; DDO 2026).
PACKAGE_KINDS: dict[int, str] = {
    1177: "agent",  # creatures, NPCs, pets
    376: "item",  # weapons, armour, ingredients, augments ...
    1254: "effect",
    2108: "recipe",
    1440: "feat",
    551: "treasure",
    2114: "ingredient_rule",
    1207: "spell_action",
    1251: "effect_damage",
    2494: "web_store_item",
    359: "quest",
    1941: "effect_damage_2",
    2624: "achievement",
    2235: "path_directory",
    2879: "monster_manual",
    1726: "mod",
    1524: "creation_effect",
    2050: "feat_2",
    976: "ui_area",
    1450: "spell_action_2",
    2109: "eldritch_device",
    1378: "alert",
    1526: "advancement",
    1686: "benefit",
    488: "henchman",
}


@dataclass
class QuestTemplateSection:
    slot_ids: tuple[int, ...]
    payload_offset: int
    payload_size: int


@dataclass
class TemplateHeader:
    did: int
    package: int
    links: list[int] = field(default_factory=list)  # other templates this one depends on

    quest_section: Optional[QuestTemplateSection] = None

    @property
    def kind(self) -> str:
        return PACKAGE_KINDS.get(self.package, f"package_{self.package}")


def parse_template_header(data: bytes) -> Optional[TemplateHeader]:
    """0x70 record: u32 did, u32 script package, u8 2, u8 n, then n links. Reads template links
    (kind 67) and the slot directory in package-359 quest headers."""
    if len(data) < 10:
        return None
    did, package = struct.unpack_from("<II", data, 0)
    if package == 359:
        return TemplateHeader(did, package, quest_section=_parse_quest_template_section(data))
    links = []
    n = data[9]
    pos = 10
    for _ in range(n):
        if pos + 8 > len(data):
            break
        kind, ref = struct.unpack_from("<II", data, pos)
        if kind == 67 and ref >> 24 == 0x70:
            links.append(ref)
        pos += 8
    return TemplateHeader(did, package, links)


def _parse_quest_template_section(data: bytes) -> Optional[QuestTemplateSection]:
    # The section starts with a packed count and a table of little-endian IDs.
    if len(data) < 20 or data[8:13] != b"\x02\x00\x00\x00\x00":
        return None
    (size,) = struct.unpack_from("<I", data, 13)
    end = 17 + size
    if end != len(data) - 2 or data[end:] != b"\x00\x00":
        return None
    if size < (2 if data[17] & 0x80 else 1):
        return None
    count, offset = _read_varint(data, 17)
    payload_offset = offset + count * 4
    if payload_offset > end:
        return None
    ids = struct.unpack_from(f"<{count}I", data, offset)
    return QuestTemplateSection(ids, payload_offset, end - payload_offset)


@dataclass
class QuestPayloadPrefix:
    extra_entries: tuple[tuple[int, int], ...]
    max_slot_id: int
    remaining_offset: int


# Fixed package-359 block shared by both observed payload variants.
_QUEST_PACKAGE_BLOCK = bytes.fromhex(
    "67 01 02 00 a3 2c 08 09 01 83 6a ba 04 01 00 00 00 00 67 01 03 00 00 00"
)


def parse_quest_payload_prefix(data: bytes, section: QuestTemplateSection) -> Optional[QuestPayloadPrefix]:
    """Read the two observed prefixes, leaving entry semantics and the following body opaque."""
    offset = section.payload_offset
    end = offset + section.payload_size
    if end > len(data) or offset + 2 > end or not section.slot_ids:
        return None
    (variant,) = struct.unpack_from("<H", data, offset)
    offset += 2
    entries = ()
    if variant == 2:
        if offset + 4 > end:
            return None
        tag, count = struct.unpack_from("<HH", data, offset)
        offset += 4
        entries_end = offset + count * 5
        if tag != 1386 or entries_end > end:
            return None
        entries = tuple(struct.iter_unpack("<IB", data[offset:entries_end]))
        offset = entries_end
    elif variant != 1:
        return None

    block_end = offset + len(_QUEST_PACKAGE_BLOCK)
    if block_end + 4 > end or data[offset:block_end] != _QUEST_PACKAGE_BLOCK:
        return None
    (max_slot_id,) = struct.unpack_from("<I", data, block_end)
    if max_slot_id != max(section.slot_ids):
        return None
    return QuestPayloadPrefix(entries, max_slot_id, block_end + 4)


@dataclass
class QuestSlotTable:
    tag: int
    entries: tuple[tuple[int, int], ...]  # (code, slot ID)
    remaining_offset: int


def parse_quest_slot_table(
    data: bytes, section: QuestTemplateSection, prefix: QuestPayloadPrefix
) -> Optional[QuestSlotTable]:
    """Read the slot cross-reference table after the package prefix."""
    offset = prefix.remaining_offset
    end = section.payload_offset + section.payload_size
    if end > len(data) or offset + 8 > end:
        return None
    if data[offset:offset + 6] != b"\x00\x00\x00\x00\x10\x00":
        return None
    tag = data[offset + 6]
    count_offset = offset + 7
    count_size = 2 if data[count_offset] & 0x80 else 1
    if count_offset + count_size > end:
        return None
    count, start = _read_varint(data, count_offset)
    table_end = start + count * 8
    if table_end > end:
        return None
    entries = tuple(struct.iter_unpack("<II", data[start:table_end]))
    valid_slots = set(section.slot_ids)
    if any(slot not in valid_slots for _, slot in entries):
        return None
    return QuestSlotTable(tag, entries, table_end)


@dataclass
class QuestEventTextSlot:
    slot_id: int
    token_id: Optional[int] = None
    table_did: Optional[int] = None
    text: Optional[str] = None


@dataclass
class QuestDungeonEvent:
    slot_id: int
    event_id: int
    source_did: Optional[int]
    offset: int
    destination_did: Optional[int] = None
    source_keyword: Optional[str] = None
    scripted_event_keyword: Optional[str] = None
    event_number: Optional[int] = None
    header_slot_ref: Optional[int] = None
    last_slot_before_next_event: Optional[int] = None
    description_token_id: Optional[int] = None
    description_table_did: Optional[int] = None
    text_slots: list[QuestEventTextSlot] = field(default_factory=list)
    tagged_fields: Optional[dict[int, int | str]] = None
    delete_npc_on_arrival: Optional[bool] = None


def _event_tag_value(data: bytes, tag: bytes, width: int) -> Optional[str]:
    offset = data.find(tag)
    if offset < 0:
        return None
    offset += len(tag)
    if offset >= len(data) or (data[offset] & 0x80 and offset + 1 >= len(data)):
        return None
    count, start = _read_varint(data, offset)
    end = start + width * count
    if not count or end > len(data):
        return None
    encoding = "utf-16-le" if width == 2 else "utf-8"
    try:
        text = data[start:end].decode(encoding)
    except UnicodeDecodeError:
        return None
    return text if text.isprintable() else None


def _read_event_tagged_block(tail: bytes) -> Optional[tuple[dict[int, int | str], int]]:
    if len(tail) < 4 or tail[:3] != b"\x6d\x00\x00":
        return None
    if tail[3] & 0x80 and len(tail) < 5:
        return None
    count, offset = _read_varint(tail, 3)
    fields: dict[int, int | str] = {}
    for _ in range(count):
        if offset + 8 > len(tail):
            return None
        tag, duplicate = struct.unpack_from("<II", tail, offset)
        offset += 8
        if tag != duplicate or tag in fields:
            return None
        if tag == 0x1000208F:
            if offset >= len(tail) or (tail[offset] & 0x80 and offset + 1 >= len(tail)):
                return None
            size, start = _read_varint(tail, offset)
            offset = start + size
            if offset > len(tail):
                return None
            try:
                fields[tag] = tail[start:offset].decode("utf-8")
            except UnicodeDecodeError:
                return None
            continue
        width = {0x10005EAA: 4, 0x1000121E: 4, 0x10001CD2: 1}.get(tag)
        if width is None or offset + width > len(tail):
            return None
        fields[tag] = int.from_bytes(tail[offset:offset + width], "little")
        offset += width
    end = offset + 4
    if tail[offset:end] != bytes(4) or tail[end:end + 2] not in (b"\x7f\x00", b"\x97\x00"):
        return None
    return fields, end


def _read_event_text_slots(tail: bytes, event: QuestDungeonEvent) -> list[QuestEventTextSlot]:
    last_slot = event.last_slot_before_next_event
    first_slot = event.slot_id + 3
    if last_slot is None or last_slot <= first_slot:
        return []

    # The text records are consecutive and precede the keyword.
    start = tail.find(b"\x7f\x00")
    if start < 0:
        return []
    footer = b"\x00\x01\x00\x00\x00\x00\x00"
    slots = []
    for slot in range(first_slot, last_slot):
        if start + 3 > len(tail) or tail[start:start + 2] != b"\x7f\x00":
            return []
        flag = tail[start + 2]
        value = start + 3
        if flag == 0 and value + 8 <= len(tail):
            token, table_did = struct.unpack_from("<II", tail, value)
            if table_did >> 24 != 0x25:
                return []
            value_end = value + 8
            entry = QuestEventTextSlot(slot, token, table_did)
        elif flag == 1 and value < len(tail):
            if tail[value] & 0x80 and value + 1 >= len(tail):
                return []
            count, text_start = _read_varint(tail, value)
            value_end = text_start + count * 2
            try:
                text = tail[text_start:value_end].decode("utf-16-le")
            except UnicodeDecodeError:
                return []
            entry = QuestEventTextSlot(slot, text=text)
        else:
            return []
        start = value_end + len(footer)
        if tail[value_end:start] != footer:
            return []
        slots.append(entry)
    return slots if tail[start:start + 2] == b"\x97\x00" else []


def parse_quest_dungeon_events(
    data: bytes, section: QuestTemplateSection, table: QuestSlotTable
) -> Optional[list[QuestDungeonEvent]]:
    """Locate event records and cross-check their order and IDs against the slot table."""
    end = section.payload_offset + section.payload_size
    if end > len(data):
        return None
    marker = b"\x6a\x05\xff\xff\xff\xff"
    offset = table.remaining_offset
    events = []
    for event_id, slot_id in table.entries:
        start = data.find(marker, offset, end)
        if start < 0 or start + 54 > end:
            return None
        (source_did,) = struct.unpack_from("<I", data, start + 34)
        (observed_event_id,) = struct.unpack_from("<I", data, start + 50)
        if observed_event_id != event_id:
            return None
        (header_slot_ref,) = struct.unpack_from("<I", data, start + 6)
        (number,) = struct.unpack_from("<i", data, start + 14)
        last_slot = None
        if start + 58 <= end:
            (last_slot,) = struct.unpack_from("<I", data, start + 54)
        events.append(QuestDungeonEvent(
            slot_id, event_id, source_did or None, start,
            event_number=number if number >= 0 else None,
            header_slot_ref=header_slot_ref if header_slot_ref == slot_id + 2 else None,
            last_slot_before_next_event=last_slot,
        ))
        offset = start + 54
    if data.find(marker, offset, end) >= 0:
        return None
    # Search only within this event. Some companion values are omitted from the header.
    for index, event in enumerate(events):
        next_offset = events[index + 1].offset if index + 1 < len(events) else end
        next_slot = events[index + 1].slot_id if index + 1 < len(events) else max(section.slot_ids)
        if event.last_slot_before_next_event != next_slot - 1:
            event.last_slot_before_next_event = None
        tail = data[event.offset + 66:next_offset]
        tagged = _read_event_tagged_block(tail)
        if tagged is not None:
            event.tagged_fields, tagged_end = tagged
            destination = event.tagged_fields.get(0x1000121E)
            if isinstance(destination, int) and destination >> 24 == 0x70:
                event.destination_did = destination
            keyword = event.tagged_fields.get(0x1000208F)
            if isinstance(keyword, str):
                event.scripted_event_keyword = keyword
            delete_on_arrival = event.tagged_fields.get(0x10001CD2)
            if delete_on_arrival in (0, 1):
                event.delete_npc_on_arrival = bool(delete_on_arrival)
            tail = tail[tagged_end:]
        description_offset = tail.find(b"\x7f\x00\x00")
        if description_offset >= 0 and description_offset + 11 <= len(tail):
            token, table_did = struct.unpack_from("<II", tail, description_offset + 3)
            if table_did >> 24 == 0x25:
                event.description_token_id = token
                event.description_table_did = table_did
        event.text_slots = _read_event_text_slots(tail, event)
        event.source_keyword = _event_tag_value(tail, b"\x97\x00", 2)
    return events


def parse_property_record(data: bytes, prop_defs: dict, string_lookup=None, enum_lookup=None) -> dict[str, Any]:
    """Any record that is `u32 did, u8 version, packed count, properties` (0x78, 0x79)."""
    return parse_weenie_properties(data, prop_defs, string_lookup, enum_lookup)


@dataclass
class EntityDesc:
    did: int
    kind: int
    visual_desc: int
    properties: dict[str, Any]
    controller: Optional[int] = None  # 0x78 movement preset


def parse_entity_desc(data: bytes, prop_defs: dict, string_lookup=None, enum_lookup=None) -> Optional[EntityDesc]:
    """0x47 record: u32 kind (139 or 651), u32 did, u32 1, u32 visual description (0x1f id),
    properties (version byte, count, entries), then for kind 651 `u8 1, u32 0x78 preset`."""
    if len(data) < 18:
        return None
    kind, did, _one, visual = struct.unpack_from("<IIII", data, 0)
    r = parse_weenie_properties(struct.pack("<I", did) + data[16:], prop_defs, string_lookup, enum_lookup)
    used = 16 + r.get("bytes_consumed", 4) - 4
    controller = None
    if used + 5 <= len(data) and data[used] == 1:
        controller = struct.unpack_from("<I", data, used + 1)[0]
    return EntityDesc(did, kind, visual, r.get("properties", {}), controller)


WLIB_MARKER = 0xFEDC1234
WLIB_SECTIONS = {1: "bytecode", 2: "string_literals", 16: "functions", 64: "version", 512: "debug_1", 1024: "debug_2"}


@dataclass
class WLib:
    version: int
    sections: dict[str, tuple[int, int]]  # name -> (offset, size) in the record
    strings: list[str]


def parse_wlib(data: bytes) -> Optional[WLib]:
    """0x56000000: u32 did, "BS", 2 bytes, u32 version (38), u32 checksum, then sections, each
    `u32 0xFEDC1234, u32 type, u32 size, data`. The bytecode is stripped of names and uses a
    DDO-specific instruction set (opcodes up to 0xAE); the string literals are UTF-16."""
    if len(data) < 16 or data[4:6] != b"BS":
        return None
    (version,) = struct.unpack_from("<I", data, 8)
    pos = 16
    sections: dict[str, tuple[int, int]] = {}
    strings: list[str] = []
    while pos + 12 <= len(data):
        marker, kind, size = struct.unpack_from("<III", data, pos)
        if marker != WLIB_MARKER:
            break
        body = pos + 12
        name = WLIB_SECTIONS.get(kind, f"section_{kind}")
        sections[name] = (body, size)
        if kind == 2:
            (count,) = struct.unpack_from("<I", data, body)
            p = body + 4
            for _ in range(count):
                n, p = _read_varint(data, p)
                strings.append(data[p : p + 2 * n].decode("utf-16-le", errors="replace"))
                p += 2 * n
        pos = body + size
    return WLib(version, sections, strings)


def script_graph_text(data: bytes, min_len: int = 6) -> list[str]:
    """Designer comments and node names in a 0x07/0x0c node-graph script: length-prefixed
    (packed length) ASCII strings. The graph itself isn't decoded."""
    out = []
    i = 0
    n = len(data)
    while i < n:
        length, p = _read_varint(data, i) if i + 1 < n else (0, i + 1)
        if length >= min_len and p + length <= n and all(32 <= c < 127 or c in (9, 10, 13) for c in data[p : p + length]):
            out.append(data[p : p + length].decode("ascii"))
            i = p + length
        else:
            i += 1
    return out


def dialogue_flow(data: bytes, text_lookup: dict) -> list[tuple[str, str]]:
    """Readable flow of a node-graph script, in order: ("label"|"goto"|"call", name) and
    ("npc"|"option"|"text", English text). Node layouts aren't fully decoded; this follows the
    recognisable pieces: text references `<u32 token><u32 table 0x25......> 00 01 00`, and
    `01 <type> <len> <name>` for Label (0x30), Goto (0x31) and named calls (0x1b).
    `text_lookup` maps (table, token) -> text."""
    out: list[tuple[str, str]] = []
    i, n = 0, len(data)
    while i < n - 12:
        if data[i + 7] == 0x25 and data[i + 8 : i + 11] == b"\x00\x01\x00":
            tok, tab = struct.unpack_from("<II", data, i)
            text = text_lookup.get((tab, tok))
            if text:
                if data[i - 2 : i] == b"\x1a\x00":
                    kind = "option"
                elif data[i - 5 : i - 1] == b"\xff\xff\xff\xff":
                    kind = "npc"
                else:
                    kind = "text"
                out.append((kind, text))
                i += 11
                continue
        if data[i] == 1 and data[i + 1] in (0x30, 0x31, 0x1B) and 3 <= data[i + 2] <= 60:
            ln = data[i + 2]
            name = data[i + 3 : i + 3 + ln]
            if len(name) == ln and all(32 <= c < 127 for c in name):
                out.append(({0x30: "label", 0x31: "goto", 0x1B: "call"}[data[i + 1]], name.decode()))
                i += 3 + ln
                continue
        i += 1
    return out


# Node types of the node-graph scripts (enum 0x230000d7 in client_general.dat).
SCRIPT_NODE_TYPES = {
    1: "Particle", 2: "Sound", 3: "Random", 4: "Timer", 5: "Collection", 6: "Appearance", 7: "Run",
    8: "StreakInfo", 9: "Streak", 10: "Color", 11: "Decal", 12: "Light", 13: "MeshFX", 14: "CameraShake",
    15: "Switch", 16: "ScalarBlend", 17: "WaveformBlend", 18: "Animation", 19: "PhysicsImpulse",
    20: "GameCallback", 21: "CinematicCamera", 22: "StoryHook", 23: "PlayerPhysics", 24: "SetProperty",
    25: "Sequence", 26: "Scriptlet", 27: "ScriptletParameter", 28: "Listener", 29: "ListenerEvent",
    30: "Detect", 31: "MoveTo", 32: "OnStop", 34: "When", 35: "DistanceCheck", 37: "FireMissile",
    38: "MonitorObjects", 39: "HeadingCheck", 40: "Execute", 41: "OverlayAfterEffect",
    42: "MotionBlurAfterEffect", 43: "BloomAfterEffect", 44: "While", 45: "WhenRunning",
    46: "RemoveObjects", 47: "AddObjects", 48: "Label", 49: "Goto", 51: "EntityVFX", 52: "Conversation",
    53: "Beam", 56: "SoundEnvironment", 57: "Raycast", 58: "ModifyCompositorColor",
    59: "ModifyCompositorLayer", 60: "TextureCompositor", 61: "EditMaterial", 62: "DepthFogAfterEffect",
    63: "SetResult", 64: "RemoveProperty", 65: "WhileResident", 66: "Math", 67: "MeshDeformer",
    69: "CustomLightingAfterEffect", 72: "TestCrash",
}


# --- Property group table (client_gamelogic.dat 0x43001000) --------------------------------


@dataclass(frozen=True)
class PropertyGroupEntry:
    prop_id: int
    value: int
    flag: int


@dataclass(frozen=True)
class PropertyGroup:
    group_id: int
    group_flag: int
    entries: tuple[PropertyGroupEntry, ...]
    sub_triples: tuple[tuple[int, int, int], ...]
    tail_flag: int


@dataclass(frozen=True)
class PropertyGroupTable:
    version: int
    groups: tuple[PropertyGroup, ...]
    trailing_byte: int


def parse_property_group_table(data: bytes) -> Optional[PropertyGroupTable]:
    """Decode the 0x43001000 property group table in client_gamelogic.dat."""
    if len(data) < 3:
        return None
    version, n_groups = data[0], data[1]
    offset = 2
    groups: list[PropertyGroup] = []
    for _ in range(n_groups):
        if offset + 6 > len(data):
            return None
        (gid,) = struct.unpack_from("<I", data, offset)
        gflag = data[offset + 4]
        offset += 5
        if offset >= len(data) or (data[offset] & 0x80 and offset + 1 >= len(data)):
            return None
        cnt, offset = _read_varint(data, offset)
        entries_end = offset + cnt * 9
        if entries_end + 1 > len(data):
            return None
        entries = tuple(
            PropertyGroupEntry(pid, val, efl)
            for pid, val, efl in struct.iter_unpack("<IIB", data[offset:entries_end])
        )
        offset = entries_end
        if offset >= len(data) or (data[offset] & 0x80 and offset + 1 >= len(data)):
            return None
        sub_cnt, offset = _read_varint(data, offset)
        sub_end = offset + sub_cnt * 12
        if sub_end + 1 > len(data):
            return None
        sub_triples = tuple(struct.iter_unpack("<III", data[offset:sub_end]))
        tail_flag = data[sub_end]
        offset = sub_end + 1
        groups.append(PropertyGroup(gid, gflag, entries, sub_triples, tail_flag))
    if offset + 1 != len(data):
        return None
    return PropertyGroupTable(version, tuple(groups), data[offset])


# --- WLIB package singleton records (client_gamelogic.dat 0x76xxxxxx) ----------------------


@dataclass(frozen=True)
class PackageSingleton:
    did: int
    package_id: int
    slot_ids: tuple[int, ...]
    payload: bytes
    strings: tuple[str, ...]


def parse_package_singleton(data: bytes) -> Optional[PackageSingleton]:
    """Decode a 0x76 WLIB package singleton record (`0x7600009B`, `0x760000BB`).

    Shares the `02 00 00 00 00 <u32 size> <payload> 00 00` container framing with package-359
    quest headers, plus UTF-16LE `0x0097`-tagged strings (e.g. `;target`, `;loc` macro tokens).
    """
    if len(data) < 20 or data[8:13] != b"\x02\x00\x00\x00\x00":
        return None
    did, package_id = struct.unpack_from("<II", data, 0)
    if (did >> 24) != 0x76:
        return None
    (size,) = struct.unpack_from("<I", data, 13)
    end = 17 + size
    if end != len(data) - 2 or data[end:] != b"\x00\x00":
        return None
    if size < 5:
        return None
    (slot_count,) = struct.unpack_from("<I", data, 17)
    # Followed by u8 0 then slot_count * u32
    slots_start = 22
    slots_end = slots_start + slot_count * 4
    if slots_end > end or data[21] != 0:
        return None
    slot_ids = struct.unpack_from(f"<{slot_count}I", data, slots_start)
    payload = data[slots_end:end]

    # Extract 0x0097-tagged UTF-16LE strings (e.g. chat macro tokens in 0x760000BB)
    strings: list[str] = []
    i = 0
    plen = len(payload)
    while i + 3 <= plen:
        if payload[i] == 0x97 and payload[i + 1] == 0x00:
            clen = payload[i + 2]
            if 1 <= clen <= 128 and i + 3 + clen * 2 <= plen:
                try:
                    txt = payload[i + 3 : i + 3 + clen * 2].decode("utf-16-le")
                except UnicodeDecodeError:
                    txt = ""
                if txt and txt.isprintable():
                    strings.append(txt)
                    i += 3 + clen * 2
                    continue
        i += 1
    return PackageSingleton(did, package_id, slot_ids, payload, tuple(strings))


# --- Full 0x70 template headers (all 206,593 records in client_gamelogic.dat) --------------


@dataclass(frozen=True)
class TemplateLink:
    kind: int
    target_did: int
    flag: int


@dataclass(frozen=True)
class TemplateContainerSpec:
    flag: int
    container_type: int
    capacity: int
    unk: int
    filter_version: int
    filter_property_ids: tuple[int, ...]
    mode: int


@dataclass(frozen=True)
class TemplateHeaderFull:
    did: int
    package: int
    bucket_log2: int
    links: tuple[TemplateLink, ...]
    wlib_payload: bytes
    containers: tuple[TemplateContainerSpec, ...]
    override_property_ids: tuple[int, ...]

    @property
    def kind(self) -> str:
        return PACKAGE_KINDS.get(self.package, f"package_{self.package}")


def parse_template_header_full(data: bytes) -> Optional[TemplateHeaderFull]:
    """Decode a 0x70 template header end-to-end (typed 9-byte dependency links, serialized WLIB
    package payload, inventory/equipment containers, and property override bindings).

    Parses all 206,593 / 206,593 0x70 records in client_gamelogic.dat to exact EOF.
    """
    if len(data) < 19:
        return None
    did, package = struct.unpack_from("<II", data, 0)
    if (did >> 24) != 0x70:
        return None
    bucket_log2 = data[8]
    if data[9] & 0x80 and len(data) < 11:
        return None
    n_links, pos = _read_varint(data, 9)
    links_end = pos + n_links * 9
    if links_end + 7 > len(data):
        return None
    links = tuple(
        TemplateLink(lk, ldid, lfl)
        for lk, ldid, lfl in struct.iter_unpack("<IIB", data[pos:links_end])
    )
    pos = links_end
    if data[pos : pos + 3] != b"\x00\x00\x00":
        return None
    pos += 3
    (wlib_size,) = struct.unpack_from("<I", data, pos)
    pos += 4
    wlib_end = pos + wlib_size
    if wlib_end + 2 > len(data):
        return None
    wlib_payload = data[pos:wlib_end]
    pos = wlib_end

    has_containers = data[pos]
    pos += 1
    if has_containers not in (0, 1):
        return None
    containers: list[TemplateContainerSpec] = []
    if has_containers:
        if pos + 4 > len(data):
            return None
        (n_cont,) = struct.unpack_from("<I", data, pos)
        pos += 4
        for _ in range(n_cont):
            if pos + 15 > len(data):
                return None
            cfl = data[pos]
            ctype, cap, cunk = struct.unpack_from("<III", data, pos + 1)
            fver = data[pos + 13]
            pos += 14
            if pos >= len(data) or (data[pos] & 0x80 and pos + 1 >= len(data)):
                return None
            nf, pos = _read_varint(data, pos)
            fend = pos + nf * 8
            if fend + 1 > len(data):
                return None
            fpids: list[int] = []
            for p1, p2 in struct.iter_unpack("<II", data[pos:fend]):
                if p1 != p2:
                    return None
                fpids.append(p1)
            cmode = data[fend]
            pos = fend + 1
            containers.append(
                TemplateContainerSpec(cfl, ctype, cap, cunk, fver, tuple(fpids), cmode)
            )

    if pos >= len(data):
        return None
    has_props = data[pos]
    pos += 1
    if has_props not in (0, 1):
        return None
    override_pids: list[int] = []
    if has_props:
        if pos + 2 > len(data):
            return None
        pos += 1  # version byte
        if pos >= len(data) or (data[pos] & 0x80 and pos + 1 >= len(data)):
            return None
        np_, pos = _read_varint(data, pos)
        pend = pos + np_ * 8
        if pend > len(data):
            return None
        for p1, p2 in struct.iter_unpack("<II", data[pos:pend]):
            if p1 != p2:
                return None
            override_pids.append(p1)
        pos = pend

    if pos != len(data):
        return None
    return TemplateHeaderFull(
        did=did,
        package=package,
        bucket_log2=bucket_log2,
        links=links,
        wlib_payload=wlib_payload,
        containers=tuple(containers),
        override_property_ids=tuple(override_pids),
    )

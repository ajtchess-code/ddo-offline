import struct

from ddo_offline.gamelogic_records import (
    WLIB_MARKER,
    QuestPayloadPrefix,
    QuestSlotTable,
    QuestTemplateSection,
    parse_entity_desc,
    parse_quest_dungeon_events,
    parse_quest_payload_prefix,
    parse_quest_slot_table,
    parse_template_header,
    parse_wlib,
    script_graph_text,
)
from ddo_offline.property_schema import PropertyDefinition
from ddo_offline.weenie_reader import name_enum_value, parse_weenie_properties

DEFS = {
    0x2DB: PropertyDefinition(0x2DB, "Entity_CreationType", 8, enum_did=0x23000001),
    0x2C4: PropertyDefinition(0x2C4, "Render_LODClass", 8),
    0x10: PropertyDefinition(0x10, "DamageFlags", 15, enum_did=0x23000016),
    0x20: PropertyDefinition(0x20, "Quest_Trigger", 16, children=[0x21]),
    0x21: PropertyDefinition(0x21, "Quest_Flag", 1),
    0x22: PropertyDefinition(0x22, "DMText_RadiusMeters", 3),
}
ENUMS = {0x23000001: {7: "Monitor"}, 0x23000016: {1: "Slash", 3: "Bludgeon", 19: "Magic"}}
pair = lambda pid: struct.pack("<II", pid, pid)  # noqa: E731


def test_template_header_kind_and_links():
    data = struct.pack("<II", 0x7000D62D, 1254) + bytes([2, 1]) + struct.pack("<II", 67, 0x7000D62E) + b"\0" * 8
    h = parse_template_header(data)
    assert h.package == 1254 and h.kind == "effect" and h.links == [0x7000D62E]


def test_quest_template_section():
    prefix = bytes.fromhex("35 29 00 70 67 01 00 00 02 00 00 00 00")
    ids = tuple(range(128))
    for count, expected_ids in ((b"\x03", (0, 3, 4)), (b"\x80\x80", ids)):
        body = count + struct.pack(f"<{len(expected_ids)}I", *expected_ids) + b"\xaa\xff"
        data = prefix + struct.pack("<I", len(body)) + body + b"\x00\x00"
        header = parse_template_header(data)
        assert header.kind == "quest"
        assert header.quest_section.slot_ids == expected_ids
        assert header.quest_section.payload_offset == len(data) - 4
        assert header.quest_section.payload_size == 2
        assert parse_template_header(data[:-1]).quest_section is None


def test_quest_payload_prefix():
    common = bytes.fromhex(
        "67 01 02 00 a3 2c 08 09 01 83 6a ba 04 01 00 00 00 00 67 01 03 00 00 00"
    )
    for extra in ((), ((0x0FA32C09, 2), (0x05DC64CD, 0x82))):
        start = struct.pack("<H", 2 if extra else 1)
        if extra:
            start += struct.pack("<HH", 1386, len(extra))
            start += b"".join(struct.pack("<IB", *entry) for entry in extra)
        body = start + common + struct.pack("<I", 4) + b"\xaa"
        section = QuestTemplateSection((0, 3, 4), 0, len(body))
        prefix = parse_quest_payload_prefix(body, section)
        assert prefix.extra_entries == extra
        assert prefix.max_slot_id == 4
        assert prefix.remaining_offset == len(body) - 1
        assert parse_quest_payload_prefix(body[:-2], section) is None


def test_quest_slot_table():
    slots = tuple(range(128))
    entries = tuple((16, slot) for slot in slots)
    data = bytes.fromhex("00 00 00 00 10 00 03 80 80")
    data += b"".join(struct.pack("<II", *entry) for entry in entries)
    prefix = QuestPayloadPrefix((), 127, 0)
    section = QuestTemplateSection(slots, 0, len(data))
    table = parse_quest_slot_table(data, section, prefix)
    assert table.tag == 3
    assert table.entries == entries
    assert table.remaining_offset == len(data)
    assert parse_quest_slot_table(data[:-1], section, prefix) is None
    assert parse_quest_slot_table(data, QuestTemplateSection(slots[:-1], 0, len(data)), prefix) is None


def test_quest_dungeon_event_agrees_with_slot_table():
    body = bytearray(58)
    body[4:10] = bytes.fromhex("6a 05 ff ff ff ff")
    struct.pack_into("<I", body, 38, 0x70009F8C)
    struct.pack_into("<I", body, 54, 2)
    section = QuestTemplateSection((0, 4), 0, len(body))
    table = QuestSlotTable(1, ((2, 4),), 0)
    event, = parse_quest_dungeon_events(bytes(body), section, table)
    assert (event.slot_id, event.event_id, event.source_did, event.offset) == (4, 2, 0x70009F8C, 4)
    assert parse_quest_dungeon_events(bytes(body), section, QuestSlotTable(1, ((13, 4),), 0)) is None


def test_quest_event_destination_and_keywords():
    body = bytearray(66)
    body[:6] = bytes.fromhex("6a 05 ff ff ff ff")
    struct.pack_into("<I", body, 50, 16)
    body += bytes.fromhex("6d 00 00 03 1e 12 00 10 1e 12 00 10 9d 27 00 70")
    body += bytes.fromhex("8f 20 00 10 8f 20 00 10 09") + b"null_null"
    body += bytes.fromhex("d2 1c 00 10 d2 1c 00 10 00")
    body += bytes.fromhex("00 00 00 00 97 00 05") + "*boss".encode("utf-16-le")
    section = QuestTemplateSection((4,), 0, len(body))
    event, = parse_quest_dungeon_events(bytes(body), section, QuestSlotTable(1, ((16, 4),), 0))
    assert event.destination_did == 0x7000279D
    assert event.source_keyword == "*boss"
    assert event.scripted_event_keyword == "null_null"
    assert event.tagged_fields == {0x1000121E: 0x7000279D, 0x1000208F: "null_null", 0x10001CD2: 0}
    assert event.delete_npc_on_arrival is False
    body[74] ^= 1  # Break the duplicated tag.
    invalid, = parse_quest_dungeon_events(bytes(body), section, QuestSlotTable(1, ((16, 4),), 0))
    assert invalid.tagged_fields is None


def test_quest_event_number_and_description_reference():
    # Storehouse Templar description reference from 0x70002CE4.
    body = bytearray(66)
    body[:6] = bytes.fromhex("6a 05 ff ff ff ff")
    struct.pack_into("<I", body, 6, 6)
    struct.pack_into("<i", body, 14, 3)
    struct.pack_into("<I", body, 50, 2)
    struct.pack_into("<I", body, 54, 8)
    body += bytes.fromhex("7f 00 00 81 b1 83 0b 4e 1d 00 25")
    event, = parse_quest_dungeon_events(
        bytes(body), QuestTemplateSection((4, 6, 8, 9), 0, len(body)), QuestSlotTable(1, ((2, 4),), 0)
    )
    assert event.event_number == 3
    assert (event.header_slot_ref, event.last_slot_before_next_event) == (6, 8)
    assert event.description_token_id == 0x0B83B181
    assert event.description_table_did == 0x25001D4E


def test_quest_event_text_slots():
    body = bytearray(66)
    body[:6] = bytes.fromhex("6a 05 ff ff ff ff")
    struct.pack_into("<I", body, 50, 13)
    struct.pack_into("<I", body, 54, 19)
    body += bytes.fromhex("7f 00 00 51 ef 64 01 4e 1d 00 25 00 01 00 00 00 00 00")
    body += bytes.fromhex("7f 00 00 61 40 6c 0f 4e 1d 00 25 00 01 00 00 00 00 00")
    body += bytes.fromhex("97 00 00")
    table = QuestSlotTable(1, ((13, 14),), 0)
    section = QuestTemplateSection((14, 16, 17, 18, 19, 20), 0, len(body))
    event, = parse_quest_dungeon_events(bytes(body), section, table)
    assert [(ref.slot_id, ref.token_id) for ref in event.text_slots] == [(17, 0x0164EF51), (18, 0x0F6C4061)]


def test_quest_event_inline_text_slot():
    body = bytearray(66)
    body[:6] = bytes.fromhex("6a 05 ff ff ff ff")
    struct.pack_into("<I", body, 50, 13)
    struct.pack_into("<I", body, 54, 44)
    text = "A" * 127
    body += bytes.fromhex("7f 00 01 7f") + text.encode("utf-16-le")
    body += bytes.fromhex("00 01 00 00 00 00 00 97 00 00")
    table = QuestSlotTable(1, ((13, 40),), 0)
    section = QuestTemplateSection((40, 42, 43, 44, 45), 0, len(body))
    event, = parse_quest_dungeon_events(bytes(body), section, table)
    ref, = event.text_slots
    assert (ref.slot_id, ref.text, ref.token_id, ref.table_did) == (43, text, None, None)


def test_entity_desc_with_controller():
    props = b"\x00\x02" + pair(0x2DB) + struct.pack("<i", 7) + pair(0x2C4) + struct.pack("<i", 23)
    data = struct.pack("<IIII", 651, 0x4700059E, 1, 0x1F000072) + props + b"\x01" + struct.pack("<I", 0x7800000C)
    e = parse_entity_desc(data, DEFS, enum_lookup=ENUMS)
    assert e.did == 0x4700059E and e.visual_desc == 0x1F000072 and e.controller == 0x7800000C
    assert e.properties == {"Entity_CreationType": "Monitor", "Render_LODClass": 23}


def test_enum_and_flag_names():
    assert name_enum_value("0x0000000000040004", DEFS[0x10], ENUMS) == ["Bludgeon", "Magic"]
    assert name_enum_value(7, DEFS[0x2DB], ENUMS) == "Monitor"
    assert name_enum_value(7, DEFS[0x2DB], None) == 7


def test_mixed_array_elements_are_named():
    body = pair(0x20) + struct.pack("<I", 2) + struct.pack("<I", 0x21) + b"\x01"
    body += struct.pack("<I", 0x22) + struct.pack("<f", 20.0)
    r = parse_weenie_properties(struct.pack("<I", 0x79000001) + b"\x01\x01" + body, DEFS)
    assert r["properties"]["Quest_Trigger"] == [True, {"DMText_RadiusMeters": 20.0}]


def test_wlib_container_and_strings():
    strings = struct.pack("<I", 2) + b"\x02" + "Hi".encode("utf-16-le") + b"\x03" + "/go".encode("utf-16-le")
    code = struct.pack("<I", 4) + b"\x10\x00\x00\x00"
    data = struct.pack("<I", 0x56000000) + b"BS\x01\x1a" + struct.pack("<II", 38, 0x115504B9)
    data += struct.pack("<III", WLIB_MARKER, 1, len(code)) + code
    data += struct.pack("<III", WLIB_MARKER, 2, len(strings)) + strings
    w = parse_wlib(data)
    assert w.version == 38 and w.strings == ["Hi", "/go"]
    assert set(w.sections) == {"bytecode", "string_literals"}


def test_script_graph_text():
    assert script_graph_text(b"\x01\x15pulse the health ring\x00\x02ab") == ["pulse the health ring"]


def test_dialogue_flow():
    from ddo_offline.gamelogic_records import dialogue_flow

    npc = b"\x01\x34\xba\x04\x00\x00\xff\xff\xff\xff\x00" + struct.pack("<II", 7, 0x25007E5A) + b"\x00\x01\x00"
    opt = b"\x1a\x00" + struct.pack("<II", 8, 0x25007E5A) + b"\x00\x01\x00"
    label = b"\x01\x30\x05hello"
    goto = b"\x01\x31\x05hello" + b"\0" * 12
    lookup = {(0x25007E5A, 7): "Welcome!", (0x25007E5A, 8): "Goodbye."}
    assert dialogue_flow(label + npc + opt + goto, lookup) == [
        ("label", "hello"), ("npc", "Welcome!"), ("option", "Goodbye."), ("goto", "hello")]


def test_property_group_table_and_package_singleton():
    from ddo_offline.gamelogic_records import parse_package_singleton, parse_property_group_table

    # 0x43001000 PropertyGroupTable
    pg = struct.pack("<BBIBB", 1, 1, 0x10000001, 1, 1)
    pg += struct.pack("<IIB", 0x100004AC, 2, 1)
    pg += struct.pack("<BIIIBB", 1, 0x100004AC, 0, 0x100004AD, 1, 0)
    parsed_pg = parse_property_group_table(pg)
    assert parsed_pg is not None and len(parsed_pg.groups) == 1
    assert parsed_pg.groups[0].entries[0].prop_id == 0x100004AC
    assert parsed_pg.groups[0].sub_triples == ((0x100004AC, 0, 0x100004AD),)
    assert parse_property_group_table(pg[:-1]) is None

    # 0x76 PackageSingleton
    token = b"\x97\x00\x04" + ";loc".encode("utf-16-le")
    body = struct.pack("<IBII", 2, 0, 6, 7) + token
    p76 = struct.pack("<II5sI", 0x760000BB, 187, b"\x02\x00\x00\x00\x00", len(body)) + body + b"\x00\x00"
    parsed_76 = parse_package_singleton(p76)
    assert parsed_76 is not None and parsed_76.slot_ids == (6, 7)
    assert parsed_76.strings == (";loc",)
    assert parse_package_singleton(p76[:-1]) is None

    # 0x70 TemplateHeaderFull (1 link, WLIB payload, 1 container with 1 filter prop, 2 override props)
    from ddo_offline.gamelogic_records import parse_template_header_full

    wlib = b"\x01\x00\x00\x00\x00"
    t70 = struct.pack("<IIBB", 0x700001FD, 1177, 2, 1)
    t70 += struct.pack("<IIB", 67, 0x70000690, 0x10) + b"\x00\x00\x00"
    t70 += struct.pack("<I", len(wlib)) + wlib
    t70 += struct.pack("<BI", 1, 1)
    t70 += struct.pack("<BIIIBBIIB", 1, 0x12, 99, 0, 1, 1, 0x224, 0x224, 3)
    t70 += struct.pack("<BBB4I", 1, 1, 2, 0x10000877, 0x10000877, 0x10000E4E, 0x10000E4E)
    parsed_70 = parse_template_header_full(t70)
    assert parsed_70 is not None and parsed_70.kind == "agent"
    assert len(parsed_70.links) == 1 and parsed_70.links[0].target_did == 0x70000690
    assert len(parsed_70.containers) == 1 and parsed_70.containers[0].capacity == 99
    assert parsed_70.override_property_ids == (0x10000877, 0x10000E4E)
    assert parse_template_header_full(t70[:-1]) is None

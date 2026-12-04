import struct

from ddo_offline.gamelogic_records import (
    WLIB_MARKER,
    parse_entity_desc,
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

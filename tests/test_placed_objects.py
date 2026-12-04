import struct

from ddo_offline.placed_objects import block_word, parse_placed_objects, patrol_routes
from ddo_offline.property_schema import PropertyDefinition

DID = 0x80220001


def entry(oid, name, pos, props=b"\x00\x00"):
    head = struct.pack("<IIIII", 0x59E, 20, oid, block_word(DID), 0x4700086B)
    head += struct.pack("<7f", *pos, 1.0, 0.0, 0.0, 0.0)
    return head + props + bytes([len(name)]) + name.encode()


def scale_prop():
    # version 0, one property: Render_AdjustableScale (0x213) = (2, 2, 2)
    return b"\x00\x01" + struct.pack("<II3f", 0x213, 0x213, 2.0, 2.0, 2.0)


PROPS = {0x213: PropertyDefinition(prop_id=0x213, name="Render_AdjustableScale", data_type=4)}


def test_block_word():
    assert block_word(0x80220001) == 0x01200010
    assert block_word(0x802207B6) == 0x01207B60
    assert block_word(0x80232CBC) == 0x0132CBC0


def test_entries_names_follow_properties():
    data = b"\x00" * 7 + entry(5, "Light", (1, 2, 3), scale_prop()) + entry(6, "st_crate.entity", (4, 5, 6))
    objs = parse_placed_objects(data, DID, PROPS)
    assert [(o.id, o.name, o.position) for o in objs] == [(5, "Light", (1, 2, 3)), (6, "st_crate.entity", (4, 5, 6))]
    assert objs[0].properties == {"Render_AdjustableScale": [2.0, 2.0, 2.0]}


def test_patrol_route_from_links():
    from ddo_offline.placed_objects import PlacedObject

    def node(name, link, x):
        props = {"Entity_InstanceScriptTable": {"ScriptTable_Scripts": [{"ScriptTable_ScriptRoots": [
            {"ScriptTable_NodeTargets": [{"ScriptTable_NodeTargetEx": {
                "ScriptTable_NodeProperties": [f"Link_to_{link}"] if link else []}}]}]}]}}
        return PlacedObject(name, 0, 20, 0, 0, (x, 0.0, 0.0), (1, 0, 0, 0), props)

    objs = [node("P_start", "P_002", 0), node("P_002", "P_003", 5), node("P_003", None, 9)]
    assert [[o.name for o in r] for r in patrol_routes(objs)] == [["P_start", "P_002", "P_003"]]

import struct

from ddo_offline.envcells import envcell_did, parse_envcells, room_at


def _room(number, region, x_lb, y_lb, pos, rot=None, mesh=0x0100025A, portals=(), stab=()):
    flags = 0x3B if rot else 0x1B
    word = (y_lb << 24) | (x_lb << 16) | (region << 8) | flags
    out = struct.pack("<HIH", number, word, number) + struct.pack("<3f", *pos)
    if rot:
        out += struct.pack("<4f", *rot)
    out += struct.pack("<II", 4, mesh)
    out += struct.pack("<I", len(portals))
    for idx, other, other_idx in portals:
        out += struct.pack("<IHH", idx, other, other_idx) + b"\0" * 6 + b"\x01"
    out += struct.pack("<I", len(stab)) + struct.pack(f"<{len(stab)}H", *stab)
    out += b"\0" * 6 + b"\x03\x13\x02\x00\x00"  # undecoded tail
    return out


def _record(region, x_lb, y_lb, rooms):
    head = struct.pack("<III", envcell_did(region, x_lb, y_lb), 1, 0) + b"\x02" + bytes([len(rooms)])
    return head + b"".join(rooms)


def test_parse_rooms_positions_meshes_and_doorways():
    data = _record(3, 0x03, 0x01, [
        _room(2, 3, 0x03, 0x01, (0.0, -15.0, -75.0), rot=(1.0, 0.0, 0.0, 0.0), mesh=0x01000276,
              portals=[(0, 3, 1)], stab=[3]),
        _room(3, 3, 0x03, 0x01, (0.0, 15.0, -75.0), mesh=0x0100028D, portals=[(0, 4, 0), (1, 2, 0)], stab=[2, 4]),
        _room(4, 3, 0x03, 0x01, (7.5, 15.0, -70.0), rot=(0.70711, 0.0, 0.0, 0.70711), portals=[(0, 3, 0)]),
    ])
    rooms = parse_envcells(data, 3)
    assert [r.cell for r in rooms] == [2, 3, 4]
    r3 = room_at(rooms, 3)
    assert (r3.x, r3.y, r3.z) == (0.0, 15.0, -75.0)
    assert r3.mesh_did == 0x0100028D and r3.pack_flags == 4
    assert r3.portals == [(0, 4, 0), (1, 2, 0)] and r3.stab == [2, 4]
    assert r3.landblock == (0x03, 0x01) and r3.region == 3
    assert abs(room_at(rooms, 4).rotation[3] - 0.70711) < 1e-5
    # every doorway leads to a room that has a doorway back
    by = {r.cell: r for r in rooms}
    for r in rooms:
        for _idx, other, _oi in r.portals:
            assert any(p[1] == r.cell for p in by[other].portals)


def test_other_region_bytes_are_ignored():
    data = _record(2, 0x10, 0x08, [_room(5, 2, 0x10, 0x08, (1.0, 2.0, 3.0))])
    assert parse_envcells(data, 3) == []
    assert [r.cell for r in parse_envcells(data, 2)] == [5]


def test_envcell_did():
    assert envcell_did(1, 0xA4, 0xE3) == 0x8021A4E3


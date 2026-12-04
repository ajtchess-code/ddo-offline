import math
import struct

from ddo_offline.cellmesh import (
    FLOOR_OFFSET_M,
    DungeonFloor,
    calibrate_dungeon,
    dungeon_block_did,
    parse_cellmesh,
)
from ddo_offline.envcells import EnvCell

TILE = 0x0100025A
RAMP = 0x01000300


def _mesh_bytes(did, verts, tris):
    out = struct.pack("<IB", did, 1) + bytes([len(verts)])
    out += b"".join(struct.pack("<3f", *v) for v in verts)
    out += bytes([len(tris)]) + b"".join(struct.pack("<3H", *t) for t in tris)
    return out + b"\x01" + b"\0" * 20  # render data follows


def _tile():
    h = 3.75
    verts = [(h, -h, 0.0), (-h, -h, 0.0), (0.0, 0.0, 0.0), (-h, h, 0.0), (h, h, 0.0)]
    return parse_cellmesh(_mesh_bytes(TILE, verts, [(0, 1, 2), (1, 3, 2), (2, 3, 4), (0, 2, 4)]))


def _ramp():
    # 7.5 m long, rises 2.5 m towards +x, plus one wall that must not count as floor
    verts = [(-3.75, -3.75, 0.0), (3.75, -3.75, 2.5), (3.75, 3.75, 2.5), (-3.75, 3.75, 0.0),
             (-3.75, -3.75, 5.0), (-3.75, 3.75, 5.0)]
    return parse_cellmesh(_mesh_bytes(RAMP, verts, [(0, 1, 2), (0, 2, 3), (0, 3, 5), (0, 5, 4)]))


def test_parse_collision_shell():
    mesh = _tile()
    assert mesh.did == TILE and len(mesh.vertices) == 5 and len(mesh.triangles) == 4
    assert parse_cellmesh(b"\x0c\x00\x00\x01\x00" + b"\0" * 40) is None  # no-shell variant


def test_floor_heights_with_room_offset_and_rotation():
    rooms = [
        EnvCell(2, 0, 10.0, 20.0, -75.0, mesh_did=TILE),
        # ramp turned 90 degrees: it now rises towards +y
        EnvCell(3, 0, 10.0, 27.5, -75.0, rotation=(math.cos(math.pi / 4), 0, 0, math.sin(math.pi / 4)), mesh_did=RAMP),
    ]
    floor = DungeonFloor.build(rooms, {TILE: _tile(), RAMP: _ramp()})
    assert floor.rooms == 2 and not floor.missing_meshes
    assert abs(floor.floor_below(11.0, 21.0, -74.0) - (-75.0)) < 1e-4
    assert abs(floor.floor_below(10.0, 27.5, -73.0) - (-73.75)) < 1e-3  # middle of the ramp
    assert abs(floor.floor_below(10.0, 31.0, -72.0) - (-72.583)) < 1e-2  # near its top
    assert floor.floor_below(50.0, 50.0, 0.0) is None
    assert floor.floor_below(11.0, 21.0, -80.0) is None  # floor is above us


def test_missing_mesh_is_reported():
    floor = DungeonFloor.build([EnvCell(2, 0, 0, 0, 0, mesh_did=0x01009999)], {})
    assert floor.rooms == 0 and floor.missing_meshes == {0x01009999}


def test_calibration_picks_the_region_players_stand_in():
    good = DungeonFloor.build([EnvCell(2, 0, 0.0, 0.0, -10.0, mesh_did=TILE)], {TILE: _tile()})
    wrong = DungeonFloor.build([EnvCell(2, 0, 0.0, 0.0, -40.0, mesh_did=TILE)], {TILE: _tile()})

    class Reader:
        def floor(self, region, cell_id):
            return {1: wrong, 3: good}.get(region)

    samples = [(i * 0.5 - 3, 1.0, -10.0 + FLOOR_OFFSET_M) for i in range(12)]
    zd = calibrate_dungeon(Reader(), 0x0208105F, samples)
    assert zd is not None and zd.region == 3 and zd.on_floor == 1.0
    assert abs(zd.height(0.0, 0.0, -9.0) - (-10.0 + FLOOR_OFFSET_M)) < 1e-6
    assert calibrate_dungeon(Reader(), 0x0208105F, samples[:3]) is None


def test_block_id_from_position_word():
    # Heyton's Rest: word 0x0208105f lives in record 0x80211008 of client_cell_1.dat
    assert dungeon_block_did(1, 0x0208105F) == 0x80211008


WALL = 0x01000400


def _walled_tile():
    # floor tile with a wall across x = 2, from y -3.75..3.75, 0..4 m high
    h = 3.75
    verts = [(h, -h, 0.0), (-h, -h, 0.0), (0.0, 0.0, 0.0), (-h, h, 0.0), (h, h, 0.0),
             (2.0, -h, 0.0), (2.0, h, 0.0), (2.0, h, 4.0), (2.0, -h, 4.0)]
    tris = [(0, 1, 2), (1, 3, 2), (2, 3, 4), (0, 2, 4), (5, 6, 7), (5, 7, 8)]
    return parse_cellmesh(_mesh_bytes(WALL, verts, tris))


def test_walls_block_and_slide():
    from ddo_offline.cellmesh import ZoneDungeon

    floor = DungeonFloor.build([EnvCell(2, 0, 0.0, 0.0, 0.0, mesh_did=WALL)], {WALL: _walled_tile()})
    assert floor.wall_between(0.0, 0.0, 3.0, 0.0, 0.0)  # straight through the wall
    assert not floor.wall_between(0.0, 0.0, 0.0, 3.0, 0.0)  # along it
    assert not floor.wall_between(0.0, 0.0, 1.0, 0.0, 0.0)  # short of it
    assert floor.wall_between(0.0, 0.0, 1.8, 0.0, 0.0)  # body radius reaches it
    assert not floor.wall_between(0.0, 0.0, 3.0, 0.0, 5.0)  # above it
    zd = ZoneDungeon(floor, 1, 1.0, 10)
    assert zd.clip_move(0.0, 0.0, 0.0, 3.0, 1.0) == (0.0, 1.0)  # slides along the wall
    assert zd.clip_move(0.0, 0.0, 0.0, 0.5, 0.5) == (0.5, 0.5)
    # the floor still works with a wall in the mesh
    assert abs(floor.floor_below(0.5, 0.5, 1.0) - 0.0) < 1e-6


def test_physics_mesh_and_scaled_shape():
    import struct as _s

    from ddo_offline.cellmesh import DungeonFloor, parse_physics_mesh, physics_mesh_did

    verts = [(-1, -1, 0), (1, -1, 0), (1, 1, 0), (-1, 1, 0)]
    data = bytes([4]) + b"".join(_s.pack("<3f", *v) for v in verts) + bytes([2]) + _s.pack("<6H", 0, 1, 2, 0, 2, 3) + b"tail"
    mesh = parse_physics_mesh(data)
    assert mesh is not None and len(mesh.triangles) == 2
    floor = DungeonFloor()
    floor.add_shape(mesh, (1.0, 0.0, 0.0, 0.0), (10.0, 10.0, 2.0), (3.0, 3.0, 1.0))
    assert floor.heights(12.5, 7.6) == [2.0]       # inside the 6 x 6 m scaled deck
    assert floor.heights(13.5, 10.0) == []          # outside it
    tail = bytes(16) + b"\x00" + _s.pack("<I", 0x6600091C)
    assert physics_mesh_did(tail) == 0x6600091C
    assert physics_mesh_did(bytes(21)) is None

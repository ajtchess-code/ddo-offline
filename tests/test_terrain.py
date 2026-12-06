"""Real-terrain ground: per-zone calibration against recorded positions, and following it in play."""

from __future__ import annotations

import math
import random
import struct
import unittest

from ddo_offline.terrain import (
    HEIGHT_OFFSET_M,
    HEIGHT_SCALE,
    TerrainGrid,
    TerrainMaterialLayer,
    calibrate,
    parse_regional_tile_record,
    parse_terrain_collision_tree,
    parse_terrain_footer,
    parse_terrain_layers,
    parse_terrain_material_geometry,
    parse_terrain_material_layers,
    parse_terrain_tile,
    parse_terrain_tile_metadata,
    terrain_terminal_cell,
)

LB = 0x7C8B67DF  # Korthos Village, outdoor (instance 0x7c, X 0x67, Y 0x8b)


def _hill(i: int, j: int) -> int:
    return int(7000 + 150 * math.sin(i / 5.0) + 100 * math.cos(j / 7.0))  # gentle hills, a few metres


class FakeReader:
    """Region 1 has the real terrain; region 2 has unrelated values at the same landblocks."""

    def __init__(self) -> None:
        self.grids = {}
        for x, y in ((0x67, 0x8B), (0x68, 0x8B)):
            self.grids[(1, x, y)] = TerrainGrid(1, x, y, [_hill(i + (x - 0x67) * 32, j) for i in range(33) for j in range(33)], 33)
            self.grids[(2, x, y)] = TerrainGrid(2, x, y, [(i * 7919 + j * 104729) % 20000 for i in range(33) for j in range(33)], 33)

    def grid(self, region, x, y):
        return self.grids.get((region, x, y))


def _ground(reader, x, y):
    return reader.grid(1, 0x67, 0x8B).height_at(x, y)


def _samples(reader, n=200, structures=0.3, seed=1):
    r = random.Random(seed)
    out = []
    for _ in range(n):
        x, y = r.uniform(1, 159), r.uniform(1, 159)
        z = _ground(reader, x, y) + (r.uniform(1.0, 6.0) if r.random() < structures else r.uniform(-0.05, 0.05))
        out.append((LB, x, y, z))
    return out


class TestCalibration(unittest.TestCase):
    def test_finds_the_region_and_scale_despite_structures(self) -> None:
        reader = FakeReader()
        zt = calibrate(reader, _samples(reader))
        self.assertIsNotNone(zt)
        self.assertEqual(zt.region, 1)
        self.assertGreater(zt.on_ground, 0.6)
        self.assertLess(zt.below, 0.05)
        self.assertAlmostEqual(zt.height(LB, 50.0, 60.0), _ground(reader, 50.0, 60.0), delta=0.05)
        # Past the east edge: the neighbouring landblock's grid.
        self.assertAlmostEqual(zt.height(LB, 170.0, 60.0), reader.grid(1, 0x68, 0x8B).height_at(10.0, 60.0), delta=0.05)

    def test_measured_scale(self) -> None:
        grid = TerrainGrid(1, 0, 0, [6551] * 1089, 33)  # a Korthos Village value
        self.assertAlmostEqual(grid.height_at(80.0, 80.0), 6551 * 2000 / 65536 + 0.06, places=6)
        self.assertAlmostEqual(HEIGHT_SCALE, 2000 / 65536)
        self.assertAlmostEqual(HEIGHT_OFFSET_M, 0.06)

    def test_no_match_means_no_terrain(self) -> None:
        reader = FakeReader()
        r = random.Random(2)
        noise = [(LB, r.uniform(0, 160), r.uniform(0, 160), r.uniform(200, 260)) for _ in range(200)]
        self.assertIsNone(calibrate(reader, noise))
        self.assertIsNone(calibrate(reader, _samples(reader, n=5)))
        dungeon = [(0x01E3A45F, x, y, z) for _, x, y, z in _samples(reader)]
        self.assertIsNone(calibrate(reader, dungeon))


class TestFollowingTerrain(unittest.TestCase):
    def _state(self):
        from ddo_offline.world_combat import LiveZoneCombatState

        reader = FakeReader()
        samples = _samples(reader, structures=0.0)
        st = LiveZoneCombatState.create_for_zone("korthos_village", "Hero")
        st.cell_id = LB
        st.terrain = calibrate(reader, samples)
        st.ground_samples = samples
        st.pos_x, st.pos_y = 40.0, 40.0
        st.pos_z = st.terrain.height(LB, 40.0, 40.0)
        return st, reader

    def test_walking_stays_on_the_ground(self) -> None:
        from ddo_offline.turbine_protocol import TurbineSession
        from tests.test_walk_stop import _frame

        st, reader = self._state()
        sess = TurbineSession(channel="zone", endpoint=("127.0.0.1", 1), session_id=1)
        sess.seq_server = 2
        for tick in range(1000, 1040):  # walk for 4 seconds
            st.handle_movement_packet(sess, _frame(tick, 0x81, yaw=0x20))
            self.assertLess(abs(st.pos_z - _ground(reader, st.pos_x, st.pos_y)), 0.2)
        self.assertGreater(math.hypot(st.pos_x - 40.0, st.pos_y - 40.0), 3.0)

    def test_a_recorded_floor_above_the_terrain_is_kept(self) -> None:
        st, reader = self._state()
        t = st.terrain.height(LB, 80.0, 80.0)
        st.ground_samples = st.ground_samples + [(LB, 80.0, 80.0, t + 2.0)]  # a dock 2 m up
        self.assertAlmostEqual(st._terrain_ground(80.3, 80.2, t + 2.0), t + 2.0, places=3)
        self.assertAlmostEqual(st._terrain_ground(80.3, 80.2, t), t + 2.0, places=3)  # within reach
        self.assertAlmostEqual(st._terrain_ground(90.0, 90.0, t), st.terrain.height(LB, 90.0, 90.0), places=3)


if __name__ == "__main__":
    unittest.main()

def test_terrain_layers_after_extended_payload():
    count = 33 * 33
    did, room_did = 0x80013493, 0x80213493
    primary = struct.pack("<4I", did, room_did, 0, count) + bytes(count * 2)
    secondary = bytes([1]) + struct.pack("<I", count) + bytes(count * 2)
    body = b"sample"
    extended = bytes([1]) + struct.pack("<4fI", 1, 2, 3, 4, len(body)) + body
    layers = struct.pack("<I", count) + bytes(count) + struct.pack("<I", 289) + bytes(289 * 4)
    for flag in (b"", bytes([1])):
        data = primary + secondary + extended + flag + layers
        result = parse_terrain_layers(data)
        assert result and result.room_record_did == room_did
        assert result.extended_values == (1, 2, 3, 4)
        assert result.extended_payload == body
        assert result.trailing_offset == len(data)
        assert parse_terrain_layers(data[:-1]) is None
        table = struct.pack("<IIIB4H", 1, 227, 0x4102C9F3, 0, 0, 140, 563, 498)
        rows, end = parse_terrain_material_layers(data + table, result)
        row, = rows
        assert (row.material_key, row.surface_did, row.values) == (227, 0x4102C9F3, (0, 140, 563, 498))
        assert end == len(data + table)
        assert parse_terrain_material_layers(data + table[:-1], result) is None

def test_terrain_material_geometry_long_index_count():
    count = 16386
    layer = TerrainMaterialLayer(227, None, 0, 0, count // 3, 0, 34)
    indices = bytes.fromhex("c0 00 02 40") + struct.pack("<3H", 0, 1, 33) * (count // 3)
    grid = bytes.fromhex("84 00") + struct.pack("<H", 227) * 1024
    data = indices + grid
    result = parse_terrain_material_geometry(data, [layer], 0)
    assert result.triangle_indices[:3] == (0, 1, 33)
    assert len(result.triangle_indices) == count
    assert result.tile_material_keys == (227,) * 1024
    assert result.trailing_offset == len(data)
    assert parse_terrain_material_geometry(data[:-1], [layer], 0) is None

def test_terrain_footer_second_material_set_and_extension():
    from dataclasses import replace
    from ddo_offline.terrain import TerrainLayers

    terrain = TerrainLayers(None, (), b"", (), 0)
    empty_geometry = parse_terrain_material_geometry(b"\0\0", [], 0)
    extension = b"\1" + struct.pack("<4fI", 1, 2, 3, 4, 3) + b"abc"
    data = bytes(6) + extension + b"\1"
    geometry = replace(empty_geometry, trailing_offset=0)
    footer = parse_terrain_footer(data, terrain, geometry)
    assert footer.secondary_materials == [] and footer.secondary_geometry.tile_material_keys == ()
    assert (footer.extended_values, footer.extended_payload, footer.final_flag) == ((1, 2, 3, 4), b"abc", 1)
    assert parse_terrain_footer(data + b"\0", terrain, geometry) is None

def test_terrain_collision_tree_requires_every_grid_triangle():
    def branch(start, end):
        if end - start == 1:
            return b"\x51" + struct.pack(">H", start)
        midpoint = (start + end) // 2
        left = branch(start, midpoint)
        return b"\x23\x80\x7f" + struct.pack(">HH", 0, len(left)) + left + branch(midpoint, end)

    values = (-0.05, -0.05, 2, 103973.421875)
    root = bytes.fromhex("27 00 ff 26 00 ff")
    tree = parse_terrain_collision_tree(values, root + branch(0, 2048))
    assert tree and tree.terminal_ids == tuple(range(2048))
    assert [cut.axis for cut in tree.root_cuts] == ["Y", "X"]
    assert parse_terrain_collision_tree(values, root + branch(0, 2047)) is None

def test_terrain_terminal_cells():
    assert terrain_terminal_cell(0) == terrain_terminal_cell(1) == (0, 0)
    assert terrain_terminal_cell(62) == (31, 0)
    assert terrain_terminal_cell(64) == (0, 1)
    assert terrain_terminal_cell(2047) == (31, 31)
    with unittest.TestCase().assertRaises(ValueError):
        terrain_terminal_cell(2048)

def test_terrain_tile_links_and_packed_normal():
    did = 0x80510006
    samples = struct.pack("<HBBB", 1234, 127, 255, 127) * (99 * 99)
    footer = struct.pack("<6I", 0x40000001, 0, 0x41000002, 0, 0, 0x27010000)
    payload = struct.pack("<2I", did, 99 * 99) + samples + b"extra" + footer
    tile = parse_terrain_tile(payload)
    assert tile.regional_record_did == 0x27010000 and tile.extra == b"extra"
    assert tile.sample_at(98, 98) == (1234, (-0.5 / 127.5, 1.0, -0.5 / 127.5))
    assert parse_terrain_tile(payload[:-1]) is None

    row = struct.pack("<IHff", 133, 2, 8, -3)
    record = struct.pack("<IBB", tile.regional_record_did, 1, 1) + row + struct.pack("<IIff", 0x40000003, 0, 0, 1)
    companion = parse_regional_tile_record(record)
    assert companion.render_textures == (0x40000003,)
    assert companion.entries[0].values == (8, -3)
    assert parse_regional_tile_record(record[:-1]) is None

def test_terrain_tile_metadata_with_second_sample_layer():
    bounds = bytearray(622)
    struct.pack_into("<I6fH9I", bounds, 8, 1089, 0, 0, 1, 160, 160, 2, 0,
                     0, 2048, 6144, 512, 7680, 128, 8064, 32, 0)
    samples = bytes(1089 * 5)
    second = b"\1" + struct.pack("<I", 1089) + samples
    detail = struct.pack("<fBBfI", 160, 1, 12, 50, 1)
    detail += struct.pack("<H5fB", 129, 100, 10, 200, 1, 150, 3)
    data = bytes(bounds) + second + bytes(bounds) + detail
    from ddo_offline.terrain import TerrainTile
    metadata = parse_terrain_tile_metadata(TerrainTile(0x80510006, b"", (), (), 0x27010000, data))
    assert metadata.second_samples == samples
    assert metadata.primary_landblocks[0].lod_ranges[0] == (0, 2048)
    assert metadata.details.tagged_heights == ((12, 50),)
    assert metadata.details.instances[0].companion_key == 129

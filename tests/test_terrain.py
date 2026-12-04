"""Real-terrain ground: per-zone calibration against recorded positions, and following it in play."""

from __future__ import annotations

import math
import random
import unittest

from ddo_offline.terrain import HEIGHT_OFFSET_M, HEIGHT_SCALE, TerrainGrid, calibrate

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

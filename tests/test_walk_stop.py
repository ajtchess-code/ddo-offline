"""Walking then stopping must leave the player standing on the floor (no repeated fall/jump start)."""

from __future__ import annotations

import struct
import unittest

from ddo_offline.ddo_world_flow import inspect_zone_stream_state, parse_physics_75
from ddo_offline.turbine_protocol import TurbineSession
from ddo_offline.world_combat import JUMP_ACTION_SIG, LiveZoneCombatState

# Real Harbor reply while running and jumping: vel flags 0x44 (vy + vertical speed), trailer byte 9 = 03.
HARBOR_JUMP_POS = (80.94, 92.71)
HARBOR_FLOOR_Z = 143.593


def _frame(tick: int, move: int, yaw: int = 0xBC, newest_action: int = 0, with_jump: bool = False) -> bytes:
    d = bytearray(46)
    struct.pack_into("<I", d, 18, tick)
    d[22:26] = bytes([move] * 4)
    d[29] = newest_action
    d[30:34] = bytes([yaw] * 4)
    extra = b"\x00\x00\x00\x01" + (JUMP_ACTION_SIG + b"\x02\x00\x01\x03" + bytes(8) if with_jump else bytes(8))
    body = bytes(d[:42]) + extra
    return b"\x03\x40\x02\x01\x00\x27" + struct.pack("<H", len(body)) + body


def _reply(pkt: bytes) -> dict:
    i = pkt.find(b"\x03\x40\x05")
    return parse_physics_75(pkt[i + 8 :])


class TestWalkStop(unittest.TestCase):
    def setUp(self) -> None:
        self.sess = TurbineSession(channel="zone", endpoint=("127.0.0.1", 1), session_id=1)
        self.sess.seq_server = 2

    def test_parser_reads_airborne_replies(self) -> None:
        body = bytearray(11 + 14)
        body[1] = 0x44
        body += struct.pack("<ff", 3.0, 6.2) + bytes.fromhex("10010000000810000003040c04000000ffff7fff")
        ph = parse_physics_75(bytes(body))
        self.assertTrue(ph["airborne"])
        self.assertAlmostEqual(ph["vz"], 6.2, places=3)
        self.assertEqual(len(ph["trailer"]), 20)

    def test_recorded_jumps_are_not_floor_heights(self) -> None:
        info = inspect_zone_stream_state("the_harbor")
        for _rm, x, y, z in info["path_samples"]:
            if abs(x - HARBOR_JUMP_POS[0]) < 4 and abs(y - HARBOR_JUMP_POS[1]) < 4:
                self.assertLess(z, HARBOR_FLOOR_Z + 0.2)
        self.assertEqual(info["ground_trailer"][6] & 0x10, 0)
        self.assertEqual(info["move_trailer"][9], 0x01)

    def test_standing_after_a_walk_keeps_the_same_floor_height(self) -> None:
        st = LiveZoneCombatState.create_for_zone("the_harbor", "Hero")
        st.pos_x, st.pos_y, st.pos_z = HARBOR_JUMP_POS[0] + 6.0, HARBOR_JUMP_POS[1], HARBOR_FLOOR_Z
        tick = 1000
        for _ in range(12):  # run west past the spot where the recorded player jumped
            st.handle_movement_packet(self.sess, _frame(tick, 0x81))
            tick += 1
        self.assertFalse(st.airborne)
        self.assertLess(abs(st.pos_z - HARBOR_FLOOR_Z), 0.3)
        replies = []
        for _ in range(40):  # stop and stand for 4 seconds
            pkt = st.handle_movement_packet(self.sess, _frame(tick, 0x80))
            tick += 1
            if pkt:
                replies.append(_reply(pkt))
        self.assertGreater(len(replies), 3)
        settled = replies[1:]
        self.assertEqual({r["z"] for r in settled}.__len__(), 1)
        for r in settled:
            self.assertEqual(r["vel_flags"], 0)
            self.assertFalse(r["airborne"])

    def test_a_repeated_jump_record_does_not_jump_again_after_landing(self) -> None:
        st = LiveZoneCombatState.create_for_zone("the_grotto", "Hero")
        st.path_samples = []
        st.handle_movement_packet(self.sess, _frame(100, 0x80))
        st.handle_movement_packet(self.sess, _frame(101, 0x80, newest_action=3, with_jump=True))
        self.assertTrue(st.airborne)
        tick = 102
        jumps = 1
        # The client keeps the jump record in its frames for a while; it lands while it is still there.
        while tick < 130:
            was = st.airborne
            st.handle_movement_packet(self.sess, _frame(tick, 0x80, newest_action=3, with_jump=True))
            if st.airborne and not was:
                jumps += 1
            tick += 1
        self.assertEqual(jumps, 1)
        self.assertFalse(st.airborne)


if __name__ == "__main__":
    unittest.main()

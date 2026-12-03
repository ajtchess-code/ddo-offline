"""Jumping: detection of the client's jump action and airborne physics replies (live-capture fixtures)."""

from __future__ import annotations

import struct
import unittest

from ddo_offline.ddo_world_flow import parse_physics_75
from ddo_offline.turbine_protocol import TurbineSession
from ddo_offline.world_combat import (
    JUMP_ACTION_SIG,
    JUMP_VZ_MPS,
    LiveZoneCombatState,
    build_physics_ack_75_sub_object,
)

# Real server replies from a live session (2026-12-02): rising while running, and falling in the Grotto.
REAL_AIRBORNE = [
    "03400598007535000044f8020000df658cc600af26944253a27742454d5d4323017b14be4020db6e40"
    "10010000000810000003040c04000000ffff7fff",
    "03400559017533000040bf0600005fa4e301080400159813c010002dc139f846c3fa0238490cc1"
    "10010000000800000003040c040000000a1944c3",
]


def _move_frame(tick: int, newest_action: int = 0, with_jump: bool = False, move: int = 0x80) -> bytes:
    d = bytearray(46)
    struct.pack_into("<I", d, 18, tick)
    d[22:26] = bytes([move] * 4)
    d[29] = newest_action
    d[30:34] = b"\x10\x10\x10\x10"
    extra = b"\x00\x00\x00\x01" + (JUMP_ACTION_SIG + b"\x02\x00\x01\x03" + bytes(8) if with_jump else bytes(8))
    body = bytes(d[:42]) + extra
    return b"\x03\x40\x02\x01\x00\x27" + struct.pack("<H", len(body)) + body


class TestJumping(unittest.TestCase):
    def test_airborne_replies_match_the_real_server(self) -> None:
        for hexpkt in REAL_AIRBORNE:
            real = bytes.fromhex(hexpkt)
            h, d = real[:8], real[8:]
            ph = parse_physics_75(d)
            p = 11 + (2 if ph["pos_flags"] & 8 else 0) + 14
            vy = 0.0
            if ph["vel_flags"] & 4:
                vy = struct.unpack_from("<f", d, p)[0]
                p += 4
            vz = struct.unpack_from("<f", d, p)[0]
            trailer = d[p + 4 :]
            ground = bytearray(trailer)
            ground[9] = 1
            ground[-4:] = bytes.fromhex("ffff7fff")
            built = build_physics_ack_75_sub_object(
                seq_0340_05=struct.unpack_from("<H", h, 3)[0], client_tick=ph["tick"], cell_id=ph["landblock"],
                x=ph["x"], y=ph["y"], z=ph["z"], yaw_byte=ph["yaw"], vy=vy, pos_flags=ph["pos_flags"],
                room=ph["room"], contact=ph["contact"], ground_trailer=bytes(ground), move_trailer=bytes(ground),
                vz=vz, fall_from_z=struct.unpack_from("<f", trailer, 16)[0] if vz < 0 else None,
            )
            self.assertEqual(built, real)

    def test_jump_rises_lands_and_reports_vertical_speed(self) -> None:
        st = LiveZoneCombatState.create_for_zone("the_grotto", "Hero")
        st.path_samples = []
        sess = TurbineSession(channel="zone", endpoint=("127.0.0.1", 1), session_id=1)
        sess.seq_server = 2
        st.handle_movement_packet(sess, _move_frame(100))
        z0 = st.pos_z
        pkt = st.handle_movement_packet(sess, _move_frame(101, newest_action=3, with_jump=True))
        self.assertTrue(st.airborne)
        body = pkt[pkt.find(b"\x03\x40\x05") + 8 :]
        ph = parse_physics_75(body)
        self.assertTrue(ph["vel_flags"] & 0x40)
        self.assertEqual(ph["trailer"][-20 + 9], 0x03)
        peak = st.pos_z
        tick = 102
        while st.airborne and tick < 140:
            st.handle_movement_packet(sess, _move_frame(tick))
            peak = max(peak, st.pos_z)
            tick += 1
        self.assertFalse(st.airborne)
        self.assertAlmostEqual(peak - z0, JUMP_VZ_MPS ** 2 / (2 * 25.5), delta=0.15)  # ~0.76 m like live
        self.assertLess(tick - 101, 9)  # ~0.5 s airtime

    def test_other_actions_are_not_jumps(self) -> None:
        st = LiveZoneCombatState.create_for_zone("the_grotto", "Hero")
        sess = TurbineSession(channel="zone", endpoint=("127.0.0.1", 1), session_id=1)
        st.handle_movement_packet(sess, _move_frame(100, newest_action=1, with_jump=False))
        self.assertFalse(st.airborne)


if __name__ == "__main__":
    unittest.main()

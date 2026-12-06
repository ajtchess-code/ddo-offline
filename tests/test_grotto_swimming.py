import random
import struct
import unittest

from ddo_offline.ddo_world_flow import PendingZoneTransfer, parse_physics_75
from ddo_offline.quest_script import make_runner
from ddo_offline.turbine_protocol import TurbineHandshakeHandler, TurbineSession
from ddo_offline.water import BREATH_SECONDS, GROTTO_POOL_LADDER_IID, GROTTO_SILVER_KEY_DID
from ddo_offline.world_combat import LiveZoneCombatState


class TestGrottoSwimming(unittest.TestCase):
    def test_dry_ladder_attaches_midway_and_tops_out_in_room_six(self) -> None:
        from ddo_offline.water import GROTTO_DRY_LADDER_IID

        cs = LiveZoneCombatState.create_for_zone("the_grotto_dungeon", "Hero")
        session = TurbineSession(channel="zone", endpoint=("127.0.0.1", 10548), session_id=2)
        cs.pos_x, cs.pos_y, cs.pos_z = -7.81, 19.47, -198.16  # 901.304 s
        cs.airborne = True

        for tick in range(1, 40):
            body = bytearray(46)
            struct.pack_into("<I", body, 18, tick)
            body[25] = 0xF8
            if tick == 1:
                body[42:] = b"\x01\x64\x75" + GROTTO_DRY_LADDER_IID
            header = bytes.fromhex("034002000027") + struct.pack("<H", len(body))
            cs.handle_movement_packet(session, header + body)
            if tick == 1:
                self.assertTrue(cs.climbing)
                self.assertFalse(cs.airborne)
                self.assertAlmostEqual(cs.pos_z, -198.06, places=2)
            elif not cs.climbing:
                break

        self.assertFalse(cs.climbing)
        ack = parse_physics_75(cs._ack75(tick)[8:])
        self.assertEqual(ack["room"], 6)
        self.assertFalse(ack["airborne"])
        self.assertIsNone(ack["climb_vz"])
        for axis, expected in zip("xyz", (-8.21, 20.33, -193.30)):
            self.assertAlmostEqual(ack[axis], expected, places=2)

        runner = make_runner("the_grotto")
        runner.done.update(("cellimas_intro", "ladder_gate"))
        self.assertFalse(runner.on_position(ack["x"], ack["y"], ack["z"], 1.0))
        self.assertFalse(runner.on_position(-6.87, 23.51, -199.95, 2.0))
        for x, y in ((-6.87, 23.51), (4.0, 32.0)):
            approach = make_runner("the_grotto")
            approach.done.update(runner.done)
            self.assertEqual(approach.on_position(x, y, -191.90, 3.0).completed, ["upper_ledge"])
            self.assertIn("next: crevice", approach.status())

    def test_live_ladder_descent_and_ascent_velocity_field(self) -> None:
        # Live capture 2026-12-06 at 1199.952 and 1223.455 seconds.
        for data, direction in (
            ("0008572b00005fa4e301086f008aef91bf8c482a4359ee4ac30002a4707dbf000302000020100000060401090000007c010001384e1a0408", -1),
            ("0008422c00005fa4e301086f008aef91bf7f482a4322a04ac30002a4707d3f000302000020100000060401090000007c010001384e1a0408", 1),
        ):
            ack = parse_physics_75(bytes.fromhex(data))
            self.assertEqual(ack["room"], 111)
            self.assertAlmostEqual(ack["climb_vz"], direction * 0.99, places=2)
            self.assertEqual(ack["trailer"][16:24], GROTTO_POOL_LADDER_IID)
            self.assertFalse(ack["airborne"])

    def test_dive_collect_key_surface_and_unlock(self) -> None:
        handler = TurbineHandshakeHandler(quiet=True)
        cs = LiveZoneCombatState.create_for_zone("the_grotto_dungeon", "Hero")
        session = TurbineSession(channel="zone", endpoint=("127.0.0.1", 10548), session_id=2)
        session.combat_state = cs
        session.zone_transfer = PendingZoneTransfer(
            handoff_token=bytes(8), char_iid=bytes.fromhex("1122334455667788"),
            char_name="Hero", entity_did=0x70000212, gender_enum=0x1000, subscription="DDO_OFFLINE_SUB",
        )
        runner = session.quest_runner = make_runner("the_grotto")
        key = next(beat for beat in runner.beats if beat["id"] == "key")
        exit_beat = next(beat for beat in runner.beats if beat["id"] == "unlock_exit")
        tick = 0

        def move(value: int, count: int = 1, pitch: int = 0, ladder: bool = False) -> None:
            nonlocal tick
            for _ in range(count):
                tick += 1
                body = bytearray(46)
                struct.pack_into("<I", body, 18, tick)
                body[25] = value
                body[41] = pitch
                if ladder:
                    body[42:] = b"\x01\x64\x75" + GROTTO_POOL_LADDER_IID
                header = bytes.fromhex("034002000027") + struct.pack("<H", len(body))
                cs.handle_movement_packet(session, header + body)

        cs.pos_x, cs.pos_y, cs.pos_z = -9.0, 170.0, -199.945
        move(0x08)
        self.assertFalse(cs.swimming)
        # Start at the previous objective and use its normal area trigger to open the pool.
        for beat in runner.beats:
            if beat["id"] == "locked_door_found":
                runner.on_position(*beat["pos"], 10.0)
                break
            runner.done.add(beat["id"])
        self.assertIn("locked_door_found", runner.fired)
        cs.pos_x, cs.pos_y, cs.pos_z = -9.0, 170.0, -199.945
        move(0x08)
        self.assertFalse(cs.swimming)
        cs.pos_x, cs.pos_y, cs.pos_z = key["pos"][0], key["pos"][1], -199.945
        self.assertFalse(runner.on_use(key["iid"], 11.0, position=(cs.pos_x, cs.pos_y, cs.pos_z)))
        self.assertFalse(runner.on_use(exit_beat["iid"], 11.0))

        move(0x08)
        self.assertTrue(cs.swimming)
        move(0xF8, 15, pitch=0xC0)  # look down and swim forward
        self.assertLess(cs.pos_z, -208.0)
        self.assertEqual(cs.room, 111)
        reply = parse_physics_75(cs._ack75(tick)[8:])
        self.assertLess(reply["swim_vz"], 0)

        handler._quest_emit(session, runner.on_position(cs.pos_x, cs.pos_y, cs.pos_z, 12.0))
        self.assertIn("key", runner.done)
        key_iid = session.grotto_key_iid
        self.assertEqual(cs.registered_items[key_iid], (GROTTO_SILVER_KEY_DID, "Silver Key"))
        self.assertIn(key_iid, cs.backpack_slots.values())

        hp = cs.hp
        self.assertIn(bytes.fromhex("0004005d86"), b"".join(cs.tick(session, 12.0)))
        cs.tick(session, 12.0 + BREATH_SECONDS - 0.01)
        self.assertEqual(cs.hp, hp)
        cs.tick(session, 12.0 + BREATH_SECONDS, rng=random.Random(0))
        self.assertLess(cs.hp, hp)

        self.assertIn(GROTTO_POOL_LADDER_IID, cs.spawn_names)
        move(0xF8, 10, pitch=0x40)  # look up and swim toward the ladder's reachable height
        move(0xF8, 4)             # swim north to the ladder
        move(0xF8, ladder=True)
        self.assertTrue(cs.climbing, (cs.pos_x, cs.pos_y, cs.pos_z, cs.swimming))
        climb_z = cs.pos_z
        move(0x08, 2)
        self.assertLess(cs.pos_z, climb_z)
        self.assertLess(parse_physics_75(cs._ack75(tick)[8:])["climb_vz"], 0)
        move(0xF8, 50)
        self.assertFalse(cs.swimming)
        self.assertFalse(cs.climbing)
        self.assertGreater(cs.pos_z, -201.0)
        self.assertIn(bytes.fromhex("0002005d86"), b"".join(cs.tick(session, 30.0)))
        hp = cs.hp
        cs.tick(session, 32.0)
        self.assertEqual(cs.hp, hp)

        handler._quest_emit(session, runner.on_use(exit_beat["iid"], 33.0))
        self.assertIn("unlock_exit", runner.done)
        self.assertNotIn(key_iid, cs.registered_items)
        self.assertFalse(runner.on_use(exit_beat["iid"], 34.0))

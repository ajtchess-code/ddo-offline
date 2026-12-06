import struct
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ddo_offline.action_script import (
    ATTACK_CHAIN_1HAND,
    ATTACK_CHAIN_AXE,
    ATTACK_CHAIN_PUNCH,
    ATTACK_CHAIN_STAFF,
    COMBAT_STYLE_1HAND,
    COMBAT_STYLE_STAFF,
    COMBAT_STYLE_UNARMED,
    ActionPlayer,
    action_library,
    patch_action_template,
)
from ddo_offline.ddo_world_flow import JEETS_GRANT_WEAPON_IID
from ddo_offline.turbine_protocol import TurbineHandshakeHandler, TurbineSession
from ddo_offline.world_combat import LiveZoneCombatState

PLAYER = bytes.fromhex("1122334455667788")


class TestActionLibrary(unittest.TestCase):
    def test_recorded_weapon_chains_are_available(self) -> None:
        lib = action_library()
        for act in ATTACK_CHAIN_STAFF + ATTACK_CHAIN_PUNCH:
            self.assertIn(act, lib.templates)
        self.assertEqual(lib.resolve(0x700056B7, COMBAT_STYLE_STAFF, 0), ATTACK_CHAIN_STAFF[0])
        self.assertIn(lib.resolve(0x700056B7, COMBAT_STYLE_1HAND, 1), ATTACK_CHAIN_1HAND)
        # an unrecorded weapon style still swings (staff chain)
        self.assertIn(lib.resolve(0x700056B7, 0x16, 1), ATTACK_CHAIN_STAFF)
        # spells/wands: the action the live server ran for the request
        self.assertIsNotNone(lib.resolve(0x7000459C, COMBAT_STYLE_UNARMED, 0))

    def test_templates_carry_no_recorded_character(self) -> None:
        live = bytes.fromhex("2817080000002a02")
        for tmpl in action_library().templates.values():
            for b in tmpl.bundles + ([tmpl.followup] if tmpl.followup else []):
                self.assertNotIn(live, b)

    def test_patch_fills_character_position_and_time(self) -> None:
        tmpl = action_library().templates[ATTACK_CHAIN_STAFF[0]].bundles[0]
        target = bytes.fromhex("aabbccddeeff0011")
        b = patch_action_template(tmpl, PLAYER, 0x0123, 0x01E3A47F, 0x08, 1, (1.0, 2.0, 3.0), (1, 0, 0, 0), target, 45_000_000.5)
        self.assertEqual(b[4:6], bytes([0x81, 0x23]))
        self.assertEqual(b[9:17], PLAYER)
        k = b.find(b"\x64\x8c") + 2
        self.assertEqual(struct.unpack_from("<IBH3f", b, k), (0x01E3A47F, 0x08, 1, 1.0, 2.0, 3.0))
        self.assertIn(b"\x64\x8d" + target, b)
        self.assertIn(struct.pack("<d", 45_000_000.5), b)

    def test_combo_cycles_and_resets(self) -> None:
        ap = ActionPlayer()
        acts = [ap.next_attack(COMBAT_STYLE_STAFF, t) for t in (0.0, 0.6, 1.2)]
        self.assertEqual(acts, list(ATTACK_CHAIN_STAFF[:3]))
        self.assertEqual(ap.next_attack(COMBAT_STYLE_STAFF, 10.0), ATTACK_CHAIN_STAFF[0])

    def test_second_action_ends_the_first(self) -> None:
        ap = ActionPlayer()
        where = {"landblock": 1, "xyz": (0.0, 0.0, 0.0)}
        first = ap.start(ATTACK_CHAIN_STAFF[0], PLAYER, where, None, 4.5e7)
        self.assertEqual([k for k, _ in first][:2], ["5f", "5f"])
        self.assertIn("4d", [k for k, _ in first])
        second = ap.start(ATTACK_CHAIN_STAFF[1], PLAYER, where, None, 4.5e7 + 1)
        self.assertEqual(second[0][0], "4e")
        self.assertEqual(second[1][1][-4:], b"\x00\x00\x00\x00")  # m_didCurrentAction cleared first


class TestClientActions(unittest.TestCase):
    def test_requests_skip_attacks_and_equips(self) -> None:
        from ddo_offline.action_script import client_action_requests

        body = (
            b"\x27" + b"\x5a\x75" + struct.pack("<I", 0x700001A5) + b"\x00"
            + b"\x5a\x75" + struct.pack("<I", 0x70002530) + b"\x5f\xc1" + bytes(8)
            + b"\x5a\x75" + struct.pack("<I", 0x700056B7) + b"\x00"
            + b"\x5a\x75" + struct.pack("<I", 0x700001A5) + b"\x00"
        )
        self.assertEqual(client_action_requests(body), [0x700001A5])

    def test_search_runs_its_recorded_script_once(self) -> None:
        st = LiveZoneCombatState(zone_slug="the_grotto", player_name="X", player_ac=1)
        sess = TurbineSession(channel="zone", endpoint=("127.0.0.1", 1), session_id=1)
        self.assertTrue(st.handle_client_action(sess, PLAYER, 0x700001A5, None))
        self.assertEqual(st.handle_client_action(sess, PLAYER, 0x700001A5, None), [])  # the client's resend


class TestBreakables(unittest.TestCase):
    def test_swing_breaks_a_barrel_instead_of_fighting_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            st = LiveZoneCombatState.create_for_zone("the_grotto", "X", db_path=Path(tmp) / "unused.db")
        barrel = bytes.fromhex("11000057c0581604")
        self.assertTrue(st.is_breakable(barrel))
        x, y, z = st.spawn_pos[barrel]
        sess = TurbineSession(channel="zone", endpoint=("127.0.0.1", 1), session_id=1)

        st.pos_x, st.pos_y, st.pos_z = x + 20, y, z
        self.assertTrue(st.handle_attack(sess, PLAYER, barrel))
        self.assertNotIn(barrel, st.broken)
        st.last_attack_ts = 0
        st.pos_x, st.pos_y, st.pos_z = x + 1, y, z
        pkts = st.handle_attack(sess, PLAYER, barrel)
        self.assertTrue(pkts)
        self.assertNotIn(barrel, st.monsters)
        self.assertIn(barrel, st.broken)
        raw = b"".join(pkts)
        self.assertIn(b"\x04\x00\x01\x00\x01\x00" + barrel + b"\x5f\x04\x00\x48\xb3\x01", raw)
        self.assertIn(barrel + b"\x5f\x07\x00\x02\x0e\x00\x00\x10\x00", raw)
        # already broken: nothing more to break
        st.last_attack_ts = 0
        self.assertEqual(st.break_object(barrel), [])

    def test_jeets_greataxe_swings_after_grotto_zone_entry(self) -> None:
        handler = TurbineHandshakeHandler(quiet=True)
        sess = TurbineSession(channel="zone", endpoint=("127.0.0.1", 1), session_id=1)
        sess.zone_transfer = SimpleNamespace(char_iid=PLAYER)
        shore = LiveZoneCombatState(zone_slug="the_grotto", player_name="X")
        axe_did = 0x7000B8F0
        shore.register_item(JEETS_GRANT_WEAPON_IID, axe_did, "Rusty Great Axe")
        equip = bytes.fromhex("5a75302500705fc1") + JEETS_GRANT_WEAPON_IID
        self.assertTrue(shore.handle_equip_actions(sess, PLAYER, equip))
        self.assertEqual(shore.combat_style(), 3)

        grotto = LiveZoneCombatState(zone_slug="the_grotto_dungeon", player_name="X")
        with tempfile.TemporaryDirectory() as tmp:
            with patch("ddo_offline.ddo_login_flow.DEFAULT_DB_PATH", Path(tmp) / "offline.db"):
                handler._persist_inventory(sess, shore)
                self.assertTrue(handler._restore_persisted_character_state(sess, grotto))
        self.assertEqual(grotto.weapon_did, axe_did)
        self.assertEqual(grotto.combat_style(), 3)
        swing = b"".join(grotto.handle_attack(sess, PLAYER, None))
        self.assertIn(b"\x5a\x74" + struct.pack("<I", ATTACK_CHAIN_AXE[0]), swing)
        self.assertNotIn(b"\x5a\x74" + struct.pack("<I", ATTACK_CHAIN_PUNCH[0]), swing)


if __name__ == "__main__":
    unittest.main()

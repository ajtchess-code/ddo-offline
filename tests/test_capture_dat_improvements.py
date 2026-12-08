from __future__ import annotations

import random
import sqlite3
import struct
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ddo_offline import action_script, bank_rpc, client_rpc, ddo_login_flow
from ddo_offline.chat_commands import dispatch_say_command
from ddo_offline.turbine_protocol import TurbineHandshakeHandler, TurbineSession
from ddo_offline.world_combat import (
    ACTION_DEFENSIVE_FIGHTING,
    ACTION_SEARCH,
    ACTION_SNEAK,
    SLOT_BACKPACK_BASE,
    LiveMonster,
    LiveZoneCombatState,
)


def _decode_utf16le_strings(blob: bytes) -> str:
    out: list[str] = []
    cur: list[str] = []
    i = 0
    while i + 1 < len(blob):
        lo, hi = blob[i], blob[i + 1]
        if hi == 0 and 0x20 <= lo <= 0x7E:
            cur.append(chr(lo))
            i += 2
        else:
            if len(cur) >= 4:
                out.append("".join(cur))
            cur = []
            i += 1
    if len(cur) >= 4:
        out.append("".join(cur))
    return " | ".join(out)


def _make_session_and_state() -> tuple[TurbineSession, LiveZoneCombatState]:
    session = TurbineSession(channel="zone", endpoint=("127.0.0.1", 50000), session_id=0x5555)
    session.seq_server = 30
    session.seq_client = 4
    session.zone_spawn_done = True
    session.zone_transfer = SimpleNamespace(
        char_iid=b"\xe2\x14\x08\x00\x00\x00\x55\x02",
        char_name="Sneakyfoot",
        zone_slug="the_grotto",
    )
    cs = LiveZoneCombatState(
        zone_slug="the_grotto",
        player_name="Sneakyfoot",
        class_name="Rogue",
        level=2,
        hp=18,
        max_hp=32,
        sp=0,
        max_sp=0,
        player_ac=15,
        attack_bonus=3,
        gold=200,
        abilities={"STR": 12, "DEX": 18, "CON": 14, "INT": 16, "WIS": 10, "CHA": 10},
    )
    session.combat_state = cs
    return session, cs


class TestCaptureDatImprovements(unittest.TestCase):
    def test_rpc_catalog_names_from_captures(self) -> None:
        self.assertEqual(client_rpc.INTERFACE_NAMES[0x895A], "Bank")
        self.assertEqual(client_rpc.INTERFACE_NAMES[0x875D], "AuctionHouse")
        self.assertEqual(client_rpc.INTERFACE_NAMES[0x85CC], "GuildAirship")
        self.assertEqual(client_rpc.INTERFACE_NAMES[0x88BE], "Hireling")
        self.assertEqual(client_rpc.INTERFACE_NAMES[0x88B4], "HirelingCommand")
        self.assertEqual(client_rpc.INTERFACE_NAMES[0x8A38], "ItemInspection")
        self.assertEqual(client_rpc.METHOD_NAMES[(0x895A, 0x0B)], "deposit_item")
        self.assertEqual(client_rpc.METHOD_NAMES[(0x895A, 0x0C)], "withdraw_item")
        self.assertEqual(client_rpc.METHOD_NAMES[(0x8412, 0x41)], "sort_inventory")

    def test_native_bank_rpc_roundtrip(self) -> None:
        session, cs = _make_session_and_state()
        assert session.zone_transfer is not None
        char_iid = session.zone_transfer.char_iid

        open_pkt = bank_rpc.build_open_bank_packet(session, cs)
        self.assertIn(b"\x00\x10\x00\x5a\x89", open_pkt)

        # Request tabs (0x895A/0x3C) -> replies with 0x895A/0x39
        tab_rpc = client_rpc.RpcCall(0x895A, 0x3C, struct.pack("<I", 2) + char_iid)
        tab_pkts = bank_rpc.handle_bank_rpc(session, cs, tab_rpc)
        self.assertTrue(any(b"\x00\x39\x00\x5a\x89" in p for p in tab_pkts))

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "offline.db"
            with patch("ddo_offline.ddo_login_flow.DEFAULT_DB_PATH", db):
                ring_iid = b"\x67\x30\xed\x0f\x03\x00\x2a\x03"
                cs.register_item(ring_iid, 0x7000A111, "Ring of Water Breathing", slot_id=SLOT_BACKPACK_BASE | 5, price=80)

                # Deposit via native 0x895A/0x0B
                dep_payload = struct.pack("<II", 0x80000000, 2) + ring_iid + char_iid
                dep_pkts = bank_rpc.handle_bank_rpc(session, cs, client_rpc.RpcCall(0x895A, 0x0B, dep_payload))
                self.assertNotIn(ring_iid, cs.registered_items)
                self.assertEqual(len(ddo_login_flow.load_bank_items(char_iid, db)), 1)
                self.assertIn("Deposited Ring of Water Breathing", _decode_utf16le_strings(b"".join(dep_pkts)))

                # Withdraw via native 0x895A/0x0C
                w_payload = b"\x00" * 8 + struct.pack("<I", 3) + ring_iid
                with closing(sqlite3.connect(db)) as conn:
                    with conn:
                        conn.execute(
                            "CREATE TRIGGER fail_withdraw BEFORE INSERT ON character_inventory "
                            "BEGIN SELECT RAISE(ABORT, 'save failed'); END"
                        )
                rpc = client_rpc.RpcCall(0x895A, 0x0C, w_payload)
                failed = bank_rpc.handle_bank_rpc(session, cs, rpc)
                self.assertIn("still in your vault", _decode_utf16le_strings(b"".join(failed)))
                self.assertEqual(len(ddo_login_flow.load_bank_items(char_iid, db)), 1)
                self.assertEqual(cs.registered_items, {})
                with closing(sqlite3.connect(db)) as conn:
                    with conn:
                        conn.execute("DROP TRIGGER fail_withdraw")
                w_pkts = bank_rpc.handle_bank_rpc(session, cs, rpc)
                self.assertEqual(len(ddo_login_flow.load_bank_items(char_iid, db)), 0)
                self.assertIn("Withdrew Ring of Water Breathing", _decode_utf16le_strings(b"".join(w_pkts)))

    def test_ranged_bow_and_crossbow_actions_and_ammo(self) -> None:
        lib = action_script.ActionLibrary()
        self.assertIn(action_script.ATTACK_BOW, lib.templates)
        self.assertIn(action_script.ATTACK_CROSSBOW, lib.templates)
        self.assertEqual(action_script.attack_action_for(action_script.COMBAT_STYLE_BOW, 0), (0x700056C5, 1.23))
        self.assertEqual(action_script.attack_action_for(action_script.COMBAT_STYLE_CROSSBOW, 0), (0x700056D5, 0.59))

        session, cs = _make_session_and_state()
        assert session.zone_transfer is not None
        cs.weapon_name = "Starter Light Crossbow"
        cs.ammo_count = 11
        mob_iid = b"\xaa\x01\x00\x00\x00\x00\x29\x03"
        cs.monsters[mob_iid] = LiveMonster(
            iid=mob_iid, entity_did=0x70001001, name="Sahuagin", max_hp=40, hp=40, ac=10,
            attack_bonus=2, damage_max=6, xp_reward=50, gold_reward=5,
        )

        pkts = cs.handle_attack(session, session.zone_transfer.char_iid, mob_iid, rng=random.Random(7))
        self.assertEqual(cs.ammo_count, 10)
        txt = _decode_utf16le_strings(b"".join(pkts))
        self.assertIn("Low ammo: 10 remaining", txt)

    def test_stealth_sneak_attack_defensive_search_potion_and_sort(self) -> None:
        handler = TurbineHandshakeHandler(quiet=True)
        session, cs = _make_session_and_state()
        assert session.zone_transfer is not None
        piid = session.zone_transfer.char_iid

        # Stealth toggle + Sneak Attack bonus on first strike
        s_pkts = cs.handle_client_action(session, piid, ACTION_SNEAK, None)
        self.assertTrue(cs.stealth_active)
        self.assertIn("Sneak mode enabled", _decode_utf16le_strings(b"".join(s_pkts)))

        mob_iid = b"\xbb\x01\x00\x00\x00\x00\x29\x03"
        cs.monsters[mob_iid] = LiveMonster(
            iid=mob_iid, entity_did=0x70001002, name="Sahuagin Scout", max_hp=50, hp=50, ac=5,
            attack_bonus=2, damage_max=6, xp_reward=50, gold_reward=5,
        )
        atk_pkts = cs.handle_attack(session, piid, mob_iid, rng=random.Random(42))
        self.assertFalse(cs.stealth_active)
        self.assertIn("Sneak Attack +", _decode_utf16le_strings(b"".join(atk_pkts)))

        # Defensive Fighting (+2 AC, -2 melee attack)
        base_ac = cs.effective_ac()
        base_atk = cs._attack_bonus_for(ranged=False)
        cs.handle_client_action(session, piid, ACTION_DEFENSIVE_FIGHTING, None)
        self.assertTrue(cs.defensive_fighting)
        self.assertEqual(cs.effective_ac(), base_ac + 2)
        self.assertEqual(cs._attack_bonus_for(ranged=False), base_atk - 2)

        # Search detects nearby secret door
        sec_iid = b"\xcc\x01\x00\x00\x00\x00\x29\x03"
        cs.spawn_names[sec_iid] = (0x70009999, "Secret Door")
        srch_pkts = cs.perform_search(session, piid, rng=random.Random(99))
        self.assertIn(sec_iid, cs.discovered_secrets)
        self.assertIn("Secret Door", _decode_utf16le_strings(b"".join(srch_pkts)))

        # Healing potion restores HP
        pot_iid = b"\xdd\x01\x00\x00\x04\x00\x29\x03"
        cs.register_item(pot_iid, 0x70001234, "Potion of Cure Light Wounds", slot_id=SLOT_BACKPACK_BASE | 8, price=20)
        hp_before = cs.hp
        pot_pkts = cs.use_healing_potion(session, pot_iid, rng=random.Random(3))
        self.assertGreater(cs.hp, hp_before)
        self.assertIn("Potion of Cure Light Wounds", _decode_utf16le_strings(b"".join(pot_pkts)))

        # Inventory sort compacts and orders alphabetically
        i2 = b"\xee\x01\x00\x00\x04\x00\x29\x03"
        cs.register_item(i2, 0x70001235, "Antidote", slot_id=SLOT_BACKPACK_BASE | 12, price=15)
        sort_pkts = dispatch_say_command(handler, session, cs, "!sort")
        self.assertIn("Backpack sorted alphabetically", _decode_utf16le_strings(b"".join(sort_pkts)))
        self.assertEqual(cs.backpack_slots[SLOT_BACKPACK_BASE | 5], i2)
        self.assertEqual(cs.backpack_slots[SLOT_BACKPACK_BASE | 6], pot_iid)


if __name__ == "__main__":
    unittest.main()

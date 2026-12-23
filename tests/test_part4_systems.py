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

from ddo_offline import areas, ddo_login_flow, npc_conversations
from ddo_offline.enhancements import Enhancement
from ddo_offline.npc_places import NpcPlace
from ddo_offline.quest_rewards import (
    IFACE_QUEST_REWARD,
    IFACE_QUEST_STATE,
    METHOD_OFFER_REWARD,
    METHOD_QUEST_STATE,
    QUEST_BY_BESTOWER,
    QUEST_STATUS_COMPLETED,
    QUEST_STATUS_UNDERWAY,
)
from ddo_offline.spells import SpellInfo
from ddo_offline.turbine_protocol import TurbineHandshakeHandler, TurbineSession
from ddo_offline.world_combat import SLOT_BACKPACK_BASE, LiveMonster, LiveZoneCombatState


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


def _make_session_and_state(zone_slug: str = "korthos_village") -> tuple[TurbineSession, LiveZoneCombatState]:
    session = TurbineSession(channel="WORLD", endpoint=("127.0.0.1", 50000), session_id=0x2222)
    session.seq_server = 20
    session.seq_client = 5
    session.zone_transfer = SimpleNamespace(
        char_iid=b"\xe2\x14\x08\x00\x00\x00\x2a\x02",
        char_name="Kaelen",
        zone_slug=zone_slug,
    )
    cs = LiveZoneCombatState(
        zone_slug=zone_slug,
        player_name="Kaelen",
        class_name="Wizard",
        level=4,
        hp=35,
        max_hp=40,
        sp=120,
        max_sp=150,
        player_ac=14,
        attack_bonus=2,
        gold=300,
        abilities={"STR": 10, "DEX": 14, "CON": 14, "INT": 18, "WIS": 12, "CHA": 10},
    )
    session.combat_state = cs
    return session, cs


class TestPart4OfflineSystems(unittest.TestCase):
    def test_failed_chat_bank_transfers_leave_both_saves_intact(self) -> None:
        handler = TurbineHandshakeHandler(quiet=True)
        session, cs = _make_session_and_state()
        char_iid = session.zone_transfer.char_iid
        item_iid = b"item-id!"
        cs.register_item(item_iid, 0x70002222, "Potion", slot_id=SLOT_BACKPACK_BASE | 6)

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "offline.db"
            with patch.object(ddo_login_flow, "DEFAULT_DB_PATH", db):
                handler._persist_inventory(session, cs)
                with closing(sqlite3.connect(db)) as conn:
                    with conn:
                        conn.execute(
                            "CREATE TRIGGER fail_deposit BEFORE INSERT ON character_bank "
                            "BEGIN SELECT RAISE(ABORT, 'save failed'); END"
                        )
                packets = handler._bank_command(session, cs, "!deposit Potion")
                self.assertIn("still in your backpack", _decode_utf16le_strings(b"".join(packets)))
                self.assertIn(item_iid, cs.registered_items)
                self.assertEqual(len(ddo_login_flow.load_character_inventory(char_iid)), 1)
                self.assertEqual(ddo_login_flow.load_bank_items(char_iid), [])

                with closing(sqlite3.connect(db)) as conn:
                    with conn:
                        conn.execute("DROP TRIGGER fail_deposit")
                handler._bank_command(session, cs, "!deposit Potion")
                bank_before = ddo_login_flow.load_bank_items(char_iid)
                self.assertEqual(len(bank_before), 1)
                with closing(sqlite3.connect(db)) as conn:
                    with conn:
                        conn.execute(
                            "CREATE TRIGGER fail_withdraw BEFORE INSERT ON character_inventory "
                            "BEGIN SELECT RAISE(ABORT, 'save failed'); END"
                        )
                packets = handler._bank_command(session, cs, "!withdraw 1")
                self.assertIn("still in your vault", _decode_utf16le_strings(b"".join(packets)))
                self.assertEqual(ddo_login_flow.load_bank_items(char_iid), bank_before)
                self.assertEqual(ddo_login_flow.load_character_inventory(char_iid), [])
                self.assertEqual(cs.registered_items, {})

    def test_sqlite_inventory_bank_enhancements_and_restore(self) -> None:
        handler = TurbineHandshakeHandler(quiet=True)
        session, cs = _make_session_and_state()
        assert session.zone_transfer is not None
        char_iid = session.zone_transfer.char_iid

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "offline.db"
            with patch("ddo_offline.ddo_login_flow.DEFAULT_DB_PATH", db):
                # Register an equipped weapon and a backpack potion
                sword_iid = b"\x01\x00\x00\x00\x04\x00\x2a\x03"
                pot_iid = b"\x02\x00\x00\x00\x04\x00\x2a\x03"
                cs.equipped_weapon_iid = sword_iid
                cs.register_item(sword_iid, 0x70001111, "Starter Staff", slot_id=SLOT_BACKPACK_BASE | 5, price=50)
                cs.register_item(pot_iid, 0x70002222, "Potion of Barkskin", slot_id=SLOT_BACKPACK_BASE | 6, price=60)
                handler._persist_inventory(session, cs)

                # Deposit potion into Kundarak bank vault
                dep_pkts = handler._bank_command(session, cs, "!deposit Barkskin")
                self.assertEqual(len(dep_pkts), 2)  # item removal + chat confirmation
                self.assertNotIn(pot_iid, cs.registered_items)
                self.assertIn("Deposited Potion of Barkskin", _decode_utf16le_strings(b"".join(dep_pkts)))

                # List bank contents
                bank_pkts = handler._bank_command(session, cs, "!bank")
                bank_txt = _decode_utf16le_strings(b"".join(bank_pkts))
                self.assertIn("Kundarak Vault (1 item(s))", bank_txt)
                self.assertIn("Potion of Barkskin", bank_txt)

                # Withdraw potion back into backpack
                w_pkts = handler._bank_command(session, cs, "!withdraw 1")
                self.assertIn("Withdrew Potion of Barkskin", _decode_utf16le_strings(b"".join(w_pkts)))
                self.assertEqual(len(ddo_login_flow.load_bank_items(char_iid, db)), 0)
                self.assertTrue(any(nm == "Potion of Barkskin" for _d, nm in cs.registered_items.values()))

                # Train an enhancement rank and persist it
                fake_enh = Enhancement(
                    did=0x7000EE01,
                    name="Arcane Fluidity",
                    counter="Enh_Wizard_ArcaneFluidity_1",
                    counter_id=0x10009999,
                    cost=2,
                    level_required=1,
                )
                with patch("ddo_offline.enhancements.enhancement_for", return_value=fake_enh), patch(
                    "ddo_offline.enhancements.property_id", return_value=0
                ):
                    tr_pkts = cs.build_train_enhancements(session, [fake_enh])
                    self.assertTrue(len(tr_pkts) >= 1)
                    self.assertEqual(cs.ap_spent, 2)
                    handler._persist_enhancements(session, cs)

                    # Fresh zone combat state restores persisted inventory + enhancements!
                    session2, cs2 = _make_session_and_state()
                    restore_pkts = handler._restore_persisted_character_state(session2, cs2)
                    self.assertTrue(len(restore_pkts) >= 1)
                    self.assertIn(fake_enh.did, cs2.enh_owned)
                    self.assertEqual(cs2.ap_spent, 2)
                    self.assertTrue(any(nm == "Potion of Barkskin" for _d, nm in cs2.registered_items.values()))

                    # Reset enhancements refunds AP
                    rst_pkts = cs2.build_reset_enhancements(session2)
                    self.assertEqual(cs2.ap_spent, 0)
                    self.assertEqual(len(cs2.enh_owned), 0)
                    self.assertIn("refunding 2 AP", _decode_utf16le_strings(b"".join(rst_pkts)))

    def test_korthos_quest_bestow_offer_select_and_claim_reward(self) -> None:
        handler = TurbineHandshakeHandler(quiet=True)
        session, cs = _make_session_and_state()
        assert session.zone_transfer is not None
        char_iid = session.zone_transfer.char_iid

        baldar_did = 0x7000B6B1
        baldar_iid = b"\x55\x00\x00\x00\x04\x00\x2a\x03"
        cs.spawn_names[baldar_iid] = (baldar_did, "Baldar the Bold")
        qspec = QUEST_BY_BESTOWER[baldar_did]

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "offline.db"
            with patch("ddo_offline.ddo_login_flow.DEFAULT_DB_PATH", db), patch(
                "ddo_offline.templates.template_properties", return_value={}
            ), patch("ddo_offline.vendors.vendor_for", return_value=None):
                self.assertEqual(npc_conversations.npc_service_kind(baldar_did, "Baldar the Bold"), "quest_giver")

                # 1) First talk -> bestows The Cannith Crystal with exact 0x83B5/0x73 [1, 0, quest_did, 1, bestower_did]
                b_pkts = handler._start_npc_conversation(session, cs, baldar_iid)
                raw_bestow = b"".join(b_pkts)
                expected_bestow_rpc = struct.pack(
                    "<BHHI5I",
                    0,
                    METHOD_QUEST_STATE,
                    IFACE_QUEST_STATE,
                    20,
                    1,
                    0,
                    qspec.quest_did,
                    1,
                    qspec.bestower_did,
                )
                self.assertIn(expected_bestow_rpc, raw_bestow)
                self.assertIn("Bestowed: The Cannith Crystal", _decode_utf16le_strings(raw_bestow))
                qrows = ddo_login_flow.load_character_quests(char_iid, db)
                self.assertEqual(qrows[qspec.quest_did]["status"], QUEST_STATUS_UNDERWAY)

                # 2) Mark quest completed (as dungeon runner does) and talk to Baldar -> opens 0x86F6/0x01 reward offer
                ddo_login_flow.save_character_quest(
                    char_iid, qspec.quest_did, QUEST_STATUS_COMPLETED, completions=0, reward_claimed=0, db_path=db
                )
                o_pkts = handler._start_npc_conversation(session, cs, baldar_iid)
                self.assertIsNotNone(session.pending_reward_offer)
                offer = session.pending_reward_offer
                assert offer is not None
                self.assertEqual(len(offer.offered_items), 3)
                expected_offer_rpc = (
                    struct.pack("<BHHI", 0, METHOD_OFFER_REWARD, IFACE_QUEST_REWARD, 12)
                    + b"\x00\x00\x00\x00"
                    + offer.container_iid[:8]
                )
                self.assertIn(expected_offer_rpc, b"".join(o_pkts))

                # 3) Select Bracers of Assistance (#2) via Container.select_item IID and claim reward
                bracers_iid, bracers_choice = offer.offered_items[1]
                self.assertEqual(bracers_choice.name, "Bracers of Assistance")
                offer.selected_item_iid = bracers_iid
                c_pkts = handler._claim_pending_reward(session, cs)
                raw_claim = b"".join(c_pkts)
                expected_complete_rpc = struct.pack(
                    "<BHHI5I",
                    0,
                    METHOD_QUEST_STATE,
                    IFACE_QUEST_STATE,
                    20,
                    1,
                    1,
                    qspec.quest_did,
                    0,
                    qspec.bestower_did,
                )
                self.assertIn(expected_complete_rpc, raw_claim)
                # Also closes the native quest reward window via 0x86F6/0x02 (container_iid)
                expected_close_rpc = (
                    struct.pack("<BHHI", 0, 0x02, IFACE_QUEST_REWARD, 8) + offer.container_iid[:8]
                )
                self.assertIn(expected_close_rpc, raw_claim)
                self.assertIn("Claimed Bracers of Assistance", _decode_utf16le_strings(raw_claim))
                self.assertIsNone(session.pending_reward_offer)
                self.assertTrue(any(nm == "Bracers of Assistance" for _d, nm in cs.registered_items.values()))
                qrows2 = ddo_login_flow.load_character_quests(char_iid, db)
                self.assertEqual(qrows2[qspec.quest_did]["completions"], 1)
                self.assertTrue(qrows2[qspec.quest_did]["reward_claimed"])

    def test_storehouse_dat_reward_persists_and_duplicate_claim_is_ignored(self):
        from ddo_offline.quest_script import QuestEvents, load_quest_script

        handler = TurbineHandshakeHandler(quiet=True)
        session, cs = _make_session_and_state()
        session.combat_state = cs
        char_iid = session.zone_transfer.char_iid
        quest = QUEST_BY_BESTOWER[0x7000B6B2]
        npc = bytes.fromhex("5500000004002a03")
        cs.spawn_names[npc] = (quest.bestower_did, quest.bestower_name)
        script = load_quest_script("the_storehouse_s_secret")
        self.assertIsNotNone(script)
        captured_xp = next(beat["xp"] for beat in script["beats"] if beat.get("xp"))
        reward_dids = (0x7000B7DA, 0x7000B7CC, 0x7000B7DD)
        properties = {
            quest.reward_override_did: {"Treasure_Array": [
                {"Treasure_Entity_Array": [{"Treasure_Quantity": "1", "Treasure_Entity": f"0x{did:08X}"}]}
                for did in reward_dids
            ]},
            0x7000B7DD: {"Name": "Rugged Belt"},
        }

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "offline.db"
            with patch("ddo_offline.ddo_login_flow.DEFAULT_DB_PATH", db), patch(
                "ddo_offline.templates.template_properties", side_effect=properties.get
            ), patch("ddo_offline.vendors.vendor_for", return_value=None):
                handler._start_npc_conversation(session, cs, npc)
                self.assertEqual(ddo_login_flow.load_character_quests(char_iid, db)[quest.quest_did]["status"],
                                 QUEST_STATUS_UNDERWAY)
                cs.zone_slug = script["zone"]
                handler._quest_emit(session, QuestEvents(xp=captured_xp))
                self.assertEqual(ddo_login_flow.load_character_quests(char_iid, db)[quest.quest_did]["status"],
                                 QUEST_STATUS_COMPLETED)
                cs.zone_slug = "korthos_village"
                handler._start_npc_conversation(session, cs, npc)
                offer = session.pending_reward_offer
                self.assertEqual(tuple(choice.item_did for _, choice in offer.offered_items), reward_dids)
                offer.selected_item_iid = offer.offered_items[-1][0]
                handler._claim_pending_reward(session, cs)
                handler._claim_pending_reward(session, cs)

                restored_session, restored = _make_session_and_state()
                handler._restore_persisted_character_state(restored_session, restored)
                items = [restored.registered_items[iid][0] for iid in restored.backpack_slots.values()
                         if iid in restored.registered_items]
                self.assertEqual(items.count(0x7000B7DD), 1)
                journal = ddo_login_flow.load_character_quests(char_iid, db)[quest.quest_did]
                self.assertEqual((journal["status"], journal["completions"], journal["reward_claimed"]),
                                 (QUEST_STATUS_COMPLETED, 1, 1))

    def test_saving_throws_aoe_spells_and_cc_debuffs(self) -> None:
        session, cs = _make_session_and_state()
        assert session.zone_transfer is not None
        player_iid = session.zone_transfer.char_iid

        # Player saving throws (authentic DDO Wizard Lv4: Poor base +1 + CON/DEX +2 = +3) & spell DC
        self.assertEqual(cs.saving_throw_bonus("fortitude", now=100.0), 3)
        self.assertEqual(cs.saving_throw_bonus("reflex", now=100.0), 3)
        self.assertEqual(cs.spell_dc(spell_level=3, now=100.0), 17)  # 10 + 3 + 4 (INT 18)

        # Spawn 3 monsters: 2 within Fireball radius (10m), 1 far away (50m)
        m1 = LiveMonster(
            iid=b"\xa1" * 8, entity_did=0x70001001, name="Kobold Shaman",
            max_hp=30, hp=30, ac=14, attack_bonus=2, damage_max=5, xp_reward=20, gold_reward=5,
            pos=[cs.pos_x + 2.0, cs.pos_y, cs.pos_z], home=(cs.pos_x + 2.0, cs.pos_y, cs.pos_z),
        )
        m2 = LiveMonster(
            iid=b"\xa2" * 8, entity_did=0x70001002, name="Kobold Warrior",
            max_hp=30, hp=30, ac=14, attack_bonus=2, damage_max=5, xp_reward=20, gold_reward=5,
            pos=[cs.pos_x + 4.0, cs.pos_y, cs.pos_z], home=(cs.pos_x + 4.0, cs.pos_y, cs.pos_z),
        )
        m_far = LiveMonster(
            iid=b"\xa3" * 8, entity_did=0x70001003, name="Distant Sahuagin",
            max_hp=30, hp=30, ac=14, attack_bonus=2, damage_max=5, xp_reward=20, gold_reward=5,
            pos=[cs.pos_x + 50.0, cs.pos_y, cs.pos_z], home=(cs.pos_x + 50.0, cs.pos_y, cs.pos_z),
        )
        for m in (m1, m2, m_far):
            cs.monsters[m.iid] = m

        fireball = SpellInfo(
            did=0x7000F100, name="Fireball", level=3, harmful=True, sp_cost=20,
            dice="4d6", base_bonus=0, level_bonus=0, level_interval=0, max_caster_level=10,
        )
        web = SpellInfo(
            did=0x7000F200, name="Web", level=2, harmful=True, sp_cost=15,
            dice="", base_bonus=0, level_bonus=0, level_interval=0, max_caster_level=10,
        )

        with patch("ddo_offline.spells.spell_info", side_effect=lambda d, _c=0: {fireball.did: fireball, web.did: web}.get(d)):
            # 1) Fireball hits m1 & m2, ignores m_far
            fb_pkts = cs.handle_spell_cast(session, player_iid, fireball.did, m1.iid, rng=random.Random(42), now=200.0)
            fb_txt = _decode_utf16le_strings(b"".join(fb_pkts))
            self.assertIn("[Spell AoE] Fireball hits 2 foe(s)", fb_txt)
            self.assertLess(m1.hp, 30)
            self.assertLess(m2.hp, 30)
            self.assertEqual(m_far.hp, 30)

            # 2) Web with forced roll=2 fails monster Reflex save -> incapacitates m1 & lowers its AC by 4
            class _LowRoll:
                def randint(self, a: int, b: int) -> int:
                    return 2

            web_pkts = cs.handle_spell_cast(session, player_iid, web.did, m1.iid, rng=_LowRoll(), now=205.0)  # type: ignore[arg-type]
            self.assertIn("Webbed", _decode_utf16le_strings(b"".join(web_pkts)))
            self.assertTrue(m1.is_incapacitated(206.0))
            self.assertEqual(m1.effective_ac(206.0), 10)  # 14 - 4 helpless penalty

            # 3) While webbed, m1 skips its swing during tick()
            hp_before = cs.hp
            m1.next_swing_ts = 205.0
            m1.last_player_hit_ts = 206.0
            m2.engaged = False
            cs.tick(session, now=206.0, rng=random.Random(1))
            self.assertEqual(cs.hp, hp_before)

            # After debuff expires (216.0 > 205 + 10), m1 is no longer incapacitated
            m1.prune_debuffs(216.0)
            self.assertFalse(m1.is_incapacitated(216.0))
            self.assertEqual(m1.effective_ac(216.0), 14)

    def test_banker_service_and_outdoor_area_places(self) -> None:
        handler = TurbineHandshakeHandler(quiet=True)
        session, cs = _make_session_and_state()
        banker_iid = b"\x66\x00\x00\x00\x04\x00\x2a\x03"
        cs.spawn_names[banker_iid] = (0x70091000, "Kundarak Vault Banker")

        with patch("ddo_offline.templates.template_properties", return_value={}), patch(
            "ddo_offline.vendors.vendor_for", return_value=None
        ):
            self.assertEqual(npc_conversations.npc_service_kind(0x70091000, "Kundarak Vault Banker"), "banker")
            pkts = handler._start_npc_conversation(session, cs, banker_iid)
            self.assertIn("[Bank] Kundarak Vault Banker", _decode_utf16le_strings(b"".join(pkts)))

        # Outdoor spawn point & area places summary from 0x0E000006 places catalog
        area = areas.Area(did=0x7000B568, name="Korthos Village", block_x=0x7B, block_y=0x35, public=True, max_players=50)
        sample_npc = NpcPlace(
            area=0x7000B568,
            template=0x70005FD0,
            name="Roderick the Merchant",
            region=1,
            block_x=0x7B,
            block_y=0x35,
            room=0,
            x=48.5,
            y=125.0,
            z=208.0,
            yaw=0.0,
        )
        with patch("ddo_offline.npc_places.catalog", return_value=[sample_npc]), patch(
            "ddo_offline.templates.template_properties", return_value={}
        ), patch("ddo_offline.vendors.vendor_for", return_value=None):
            spot = areas.outdoor_spawn_point(area)
            self.assertEqual(spot, (1, 0x7B, 0x35, 48.5, 125.0, 208.0))
            summary = areas.area_places_summary(area.did)
            self.assertEqual(len(summary), 1)
            self.assertIn("Roderick the Merchant", summary[0])

    def test_live_move_item_slot_and_item_lock_unlock(self) -> None:
        _, cs = _make_session_and_state()
        item_a = b"\xc5\xdf\xed\x2b\x04\x00\x29\x03"
        item_b = b"\xaa\xbb\xcc\xdd\x04\x00\x29\x03"
        cs.register_item(item_a, 0x7000B8F4, "Rusty Rapier", slot_id=SLOT_BACKPACK_BASE | 4, price=40)
        cs.register_item(item_b, 0x70002222, "Healing Potion", slot_id=SLOT_BACKPACK_BASE | 8, price=20)

        # Move item_a to empty slot 0x80000029 (Tab 3)
        mv_subs = cs.move_item_slot(item_a, 0x80000029)
        self.assertEqual(cs.backpack_slots[0x80000029], item_a)
        self.assertNotIn(SLOT_BACKPACK_BASE | 4, cs.backpack_slots)
        raw_mv = b"".join(mv_subs)
        self.assertIn(struct.pack("<I", 0x80000029), raw_mv)
        self.assertIn(struct.pack("<BHHI", 0, 0x04, 0x8B9C, 4), raw_mv)

        # Move item_a onto occupied slot 8 -> swaps item_b back to 0x80000029
        cs.move_item_slot(item_a, SLOT_BACKPACK_BASE | 8)
        self.assertEqual(cs.backpack_slots[SLOT_BACKPACK_BASE | 8], item_a)
        self.assertEqual(cs.backpack_slots[0x80000029], item_b)

        # Lock item_a -> sets padlock overlay 0x4100BE77 and blocks selling
        lock_subs = cs.set_item_locked(item_a, True)
        self.assertIn(item_a, cs.locked_items)
        self.assertIn(struct.pack("<I", 0x4100BE77), b"".join(lock_subs))
        self.assertIsNone(cs.sell_item("Rusty Rapier"))

        # Unlock item_a -> clears padlock and allows selling
        unlock_subs = cs.set_item_locked(item_a, False)
        self.assertNotIn(item_a, cs.locked_items)
        self.assertIn(struct.pack("<I", 0), b"".join(unlock_subs))
        sold = cs.sell_item("Rusty Rapier")
        self.assertIsNotNone(sold)
        assert sold is not None
        self.assertEqual(sold[2], 20)


if __name__ == "__main__":
    unittest.main()

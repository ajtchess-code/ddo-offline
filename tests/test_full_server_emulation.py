"""Comprehensive tests for the full DDO server-side emulation upgrade."""

from __future__ import annotations

import random
import struct
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ddo_offline import (
    areas,
    bank_rpc,
    chat_commands,
    ddo_login_flow,
    ddo_world_flow,
    dialogue_builder,
    live_rules,
    npc_dialogue_engine,
    protocol_ui_rpc,
    quest_engine,
    skills,
    wire_properties,
)
from ddo_offline.client_rpc import RpcCall
from ddo_offline.turbine_protocol import TurbineHandshakeHandler, TurbineSession
from ddo_offline.world_combat import (
    ACTION_BLOCK,
    COMBAT_STYLE_SHIELD,
    SLOT_BACKPACK_BASE,
    LiveMonster,
    LiveZoneCombatState,
)


def _utf16_text(blob: bytes) -> str:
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


def _make_session(zone: str = "the_grotto_dungeon", class_name: str = "Fighter", level: int = 1):
    sess = TurbineSession(channel="zone", endpoint=("127.0.0.1", 50001), session_id=0x7777)
    sess.seq_server = 10
    sess.zone_transfer = ddo_world_flow.PendingZoneTransfer(
        handoff_token=b"\x01" * 8,
        char_iid=b"\xe1\x14\x08\x00\x00\x00\x2a\x02",
        char_name="Aragorn",
        entity_did=0x70000212,
        gender_enum=0x1000,
        subscription="OFFLINE",
        class_did=0x7000006E,
        zone_slug=zone,
    )
    cs = LiveZoneCombatState(
        zone_slug=zone,
        player_name="Aragorn",
        class_name=class_name,
        level=level,
        hp=60,
        max_hp=60,
        sp=100,
        max_sp=100,
        player_ac=14,
        attack_bonus=6,
        gold=200,
        abilities={"STR": 16, "DEX": 14, "CON": 14, "INT": 12, "WIS": 12, "CHA": 14},
    )
    sess.combat_state = cs
    return sess, cs


class TestProtocolUiRpcs(unittest.TestCase):
    def test_xp_popup_matches_live_captures_byte_for_byte(self) -> None:
        cases = [
            (470, 0x00148BBD, "01bd8b1400000000107f00007e990c0e02000025010000000104deb5d4050181d6"),
            (545, 0x0014AF03, "0103af1400000000107f00007e990c0e02000025010000000104deb5d405018221"),
            (62,  0x001761C0, "01c0611700000000107f00007e990c0e02000025010000000104deb5d405013e"),
            (850, 0x001BD48B, "018bd41b00000000107f00007e990c0e02000025010000000104deb5d405018352"),
            (611, 0x0013F4FD, "01fdf41300000000107f00007e990c0e02000025010000000104deb5d405018263"),
        ]
        for xp, obj_id, expected_hex in cases:
            self.assertEqual(protocol_ui_rpc.build_xp_popup_payload(xp, obj_id).hex(), expected_hex)
            sub = protocol_ui_rpc.build_xp_popup_sub(1, xp, obj_id)
            self.assertIn(b"\x00\x44\x00\x9f\x83", sub)

    def test_npc_speech_description_tooltip_and_loot_rpcs(self) -> None:
        sp = protocol_ui_rpc.build_npc_speech_payload(0x036477F4, 0x25007F8F, 0x00094352)
        self.assertEqual(sp.hex(), "0152430900000000107f0000f47764038f7f00250100000000")
        self.assertIn(b"\x00\x46\x00\xa5\x83", protocol_ui_rpc.build_npc_speech_sub(2, 0x036477F4, 0x25007F8F))
        self.assertIn(b"\x00\x0d\x00\x26\x8b", protocol_ui_rpc.build_description_reply_sub(3, 0x7000B571))
        self.assertIn(b"\x00\x04\x00\xcb\x86", protocol_ui_rpc.build_tooltip_reply_sub(4, 0x70004749))
        self.assertIn(b"\x00\x07\x00\xa1\x83", protocol_ui_rpc.build_banner_did_sub(5, 0x700015C0))
        self.assertIn(b"\x00\x25\x00\x12\x84", protocol_ui_rpc.build_open_loot_sub(6, b"\x01" * 8))
        self.assertIn(b"\x00\x24\x00\x12\x84", protocol_ui_rpc.build_loot_item_removed_sub(7, b"\x02" * 8))

    def test_quest_entrance_parser_all_korthos_quests(self) -> None:
        expected = [
            (0x10002C92, 0x7000B56C, "solo", "the_grotto_dungeon"),
            (0x10001BC6, 0x70002CE5, "casual", "heyton_s_rest"),
            (0x10001BC4, 0x70002934, "normal", "the_cannith_crystal"),
            (0x10001BC7, 0x70002CE4, "hard", "the_storehouse_s_secret"),
            (0x10001BC7, 0x70002925, "hard", "the_collaborator"),
            (0x10001BC6, 0x7000B56E, "casual", "korthos_island"),
            (0x10001BC7, 0x70002CF4, "hard", "stopping_the_sahuagin"),
        ]
        for diff_pid, q_did, want_diff, want_slug in expected:
            payload = struct.pack("<6I", 0x1D, 0, 0, 0, diff_pid, q_did)
            parsed = protocol_ui_rpc.parse_quest_entrance_rpc(payload)
            self.assertIsNotNone(parsed)
            assert parsed is not None
            self.assertEqual(parsed["difficulty"], want_diff)
            self.assertEqual(parsed["zone_slug"], want_slug)


class TestBankAndSharedBank(unittest.TestCase):
    def test_bank_items_updated_encoding_and_cross_character_shared_bank(self) -> None:
        sess_a, cs_a = _make_session()
        sess_b, cs_b = _make_session()
        assert sess_b.zone_transfer is not None
        sess_b.zone_transfer.char_iid = b"\xee\x14\x08\x00\x00\x00\x2a\x02"

        # 0, 1, and multiple item encodings parse cleanly
        for count in (0, 1, 3):
            items = [
                {"id": i + 1, "item_did": 0x700006F7 + i, "item_level": i + 1, "quantity": 1 + i}
                for i in range(count)
            ]
            pl = bank_rpc.build_bank_items_updated_payload(items, tab_group=2, now_ts=1796416553)
            hdr = struct.unpack_from("<6I", pl, 0)
            self.assertEqual(hdr, (40, count, 1 if count else 0, 1 if count else 0, 2, count))
            self.assertEqual(pl.count(b"\x00\x00\x00\x10\x47\x09"), count)

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "offline.db"
            with patch.object(ddo_login_flow, "DEFAULT_DB_PATH", db):
                handler = TurbineHandshakeHandler(quiet=True)
                item_iid = b"\x11\x22\x33\x44\x04\x00\x2a\x03"
                cs_a.register_item(item_iid, 0x7000B7F1, "Ember Longsword", slot_id=SLOT_BACKPACK_BASE | 5, price=60)
                # Deposit into Shared Bank (tab_group=2) via native RPC
                dep_payload = struct.pack("<II", 0x80000000, 2) + item_iid + sess_a.zone_transfer.char_iid
                dep_pkts = bank_rpc.handle_bank_rpc(sess_a, cs_a, RpcCall(0x895A, 0x0B, dep_payload))
                self.assertIn("Shared Bank", _utf16_text(b"".join(dep_pkts)))
                self.assertEqual(len(ddo_login_flow.load_bank_items(sess_a.zone_transfer.char_iid, tab_group=1)), 0)
                # Character B queries Shared Bank and withdraws it!
                shared_b = ddo_login_flow.load_bank_items(sess_b.zone_transfer.char_iid, tab_group=2)
                self.assertEqual(len(shared_b), 1)
                self.assertEqual(shared_b[0]["name"], "Ember Longsword")
                w_pkts = handler._bank_command(sess_b, cs_b, "!swithdraw Ember")
                self.assertIn("Withdrew Ember Longsword", _utf16_text(b"".join(w_pkts)))
                self.assertEqual(len(ddo_login_flow.load_bank_items(sess_a.zone_transfer.char_iid, tab_group=2)), 0)

                # Character meta persistence round-trip
                cs_a.difficulty = "reaper3"
                cs_a.reaper_xp = 1500
                cs_a.reaper_points = 1
                cs_a.patron_favor["The Coin Lords"] = 18
                handler._persist_character_meta(sess_a, cs_a)
                meta = ddo_login_flow.load_character_meta(sess_a.zone_transfer.char_iid)
                self.assertEqual(meta["difficulty"], "reaper3")
                self.assertEqual(meta["reaper_points"], 1)
                self.assertEqual(meta["patron_favor"]["The Coin Lords"], 18)


class TestLiveRulesAndSkills(unittest.TestCase):
    def test_epic_legendary_xp_stacking_saves_and_reaper(self) -> None:
        self.assertEqual(live_rules.MAX_CHARACTER_LEVEL, 34)
        self.assertEqual(len(live_rules.EPIC_XP_TABLE), 34)
        self.assertEqual(live_rules.level_for_xp(0), 1)
        self.assertEqual(live_rules.level_for_xp(361_000), 20)
        self.assertEqual(live_rules.level_for_xp(4_611_000), 30)
        self.assertEqual(live_rules.level_for_xp(8_411_000), 34)

        # DDO bonus stacking: non-stacking typed takes max; dodge & untyped stack
        stacked = live_rules.stack_bonuses([
            ("morale", 2), ("morale", 4),
            ("enhancement", 4), ("enhancement", 2),
            ("dodge", 1), ("dodge", 3),
            ("untyped", 2), ("untyped", 1),
        ])
        self.assertEqual(stacked, 4 + 4 + 4 + 3)

        # Class saves, Evasion, Divine Grace, Sneak Attack dice
        self.assertGreater(live_rules.class_save_bonus("Paladin", "fortitude", 6), live_rules.class_save_bonus("Wizard", "fortitude", 6))
        self.assertTrue(live_rules.class_has_evasion("Rogue", 2))
        self.assertFalse(live_rules.class_has_evasion("Fighter", 10))
        self.assertTrue(live_rules.class_has_divine_grace("Paladin", 2))
        self.assertEqual(live_rules.divine_grace_bonus("Paladin", 2, 10), 8)  # capped at 2 + 3*2 = 8
        self.assertEqual(live_rules.sneak_attack_dice("Rogue", 7), 4)

        # Reaper difficulty scaling & self-heal penalty
        r5 = live_rules.parse_difficulty("r5")
        self.assertEqual(r5.reaper_skulls, 5)
        self.assertLess(r5.self_heal_mult, 1.0)
        self.assertGreater(r5.xp_mult, 2.0)

        # Real SQLite lookups (against repo DB)
        item = live_rules.lookup_item_rules("Ember Longsword")
        self.assertIsNotNone(item)
        quest = live_rules.lookup_quest_rules("The Cannith Crystal")
        self.assertIsNotNone(quest)

        # Monster traits
        skel = live_rules.classify_monster_traits("Skeleton Warrior", 2)
        self.assertEqual((skel.dr, skel.dr_bypass, skel.fortification), (5, "Bludgeon", 100))
        zomb = live_rules.classify_monster_traits("Zombie", 2)
        self.assertEqual((zomb.dr, zomb.dr_bypass), (5, "Slash"))

    def test_skills_tumble_and_haggle(self) -> None:
        self.assertEqual(skills.tumble_fall_damage(5.0, 0), (0, 0))
        dmg_no_tumble, dice_raw = skills.tumble_fall_damage(15.0, 0, rng=random.Random(1))
        dmg_high_tumble, dice_red = skills.tumble_fall_damage(15.0, 20, rng=random.Random(1))
        self.assertGreater(dmg_no_tumble, 0)
        self.assertLess(dice_red, dice_raw)
        self.assertLessEqual(dmg_high_tumble, dmg_no_tumble)

        self.assertLess(skills.haggle_buy_price(100, 40), 100)
        self.assertGreater(skills.haggle_sell_price(100, 40), skills.haggle_sell_price(100, 0))


class TestCombatChestsDialogueAndQuests(unittest.TestCase):
    def test_blocking_stances_tactical_twf_dr_and_xp_popup(self) -> None:
        sess, cs = _make_session(class_name="Fighter", level=4)
        piid = sess.zone_transfer.char_iid
        cs.toggle_blocking(sess, enabled=True)
        self.assertTrue(cs.blocking_active)
        self.assertEqual(cs.effective_ac(), 16)

        mob_iid = b"\xaa\x01\x00\x00\x00\x00\x2a\x03"
        mob = LiveMonster(
            iid=mob_iid, entity_did=0x70001001, name="Skeleton Warrior",
            max_hp=50, hp=50, ac=8, attack_bonus=20, damage_max=10,
            xp_reward=150, gold_reward=10, dr=5, dr_bypass="Bludgeon", fortification=100,
            pos=[cs.pos_x + 1.0, cs.pos_y, cs.pos_z], home=(cs.pos_x + 1.0, cs.pos_y, cs.pos_z),
        )
        cs.monsters[mob_iid] = mob
        # Blocking DR reduces incoming damage
        out = cs._monster_counter_attack(mob, random.Random(1))
        self.assertIn("DR", _utf16_text(b"".join(out)))

        # ACTION_BLOCK toggles blocking via handle_client_action
        cs.handle_client_action(sess, piid, ACTION_BLOCK, None, cancel=True)
        self.assertFalse(cs.blocking_active)

        # Power attack / precision / metamagic toggles
        cs.toggle_power_attack(sess, enabled=True)
        self.assertTrue(cs.power_attack)
        cs.toggle_precision(sess, enabled=True)
        self.assertTrue(cs.precision_active)
        self.assertFalse(cs.power_attack)
        cs.toggle_metamagic(sess, "maximize")
        self.assertIn("maximize", cs.metamagic)

        # Tactical Stun & Cleave
        stun_pkts = cs.perform_tactical_attack(sess, piid, "stun", mob_iid, rng=random.Random(2))
        self.assertIn("Stun", _utf16_text(b"".join(stun_pkts)))
        cleave_pkts = cs.perform_tactical_attack(sess, piid, "cleave", mob_iid, rng=random.Random(3))
        self.assertIn("Cleave", _utf16_text(b"".join(cleave_pkts)))

        # Killing emits native 0x839F/0x44 floating XP popup + Reaper XP on Reaper difficulty
        cs.difficulty = "reaper2"
        kill_subs = cs._finish_monster_kill(mob)
        self.assertTrue(any(b"\x00\x44\x00\x9f\x83" in s for s in kill_subs))
        self.assertGreater(cs.reaper_xp, 0)

    def test_dynamic_chest_consumables_and_traps(self) -> None:
        sess, cs = _make_session()
        piid = sess.zone_transfer.char_iid
        chest_iid = b"\xcc\x01\x00\x00\x00\x00\x2a\x03"
        open_pkts = cs.open_dynamic_chest(sess, piid, chest_iid, rng=random.Random(4))
        self.assertIn(b"\x00\x25\x00\x12\x84", open_pkts[0])
        self.assertEqual(len(cs.active_chest_loot[chest_iid]), 2)
        loot_pkts = cs.loot_all_dynamic_chest(sess, piid)
        self.assertTrue(len(loot_pkts) >= 2)
        self.assertEqual(len(cs.active_chest_loot[chest_iid]), 0)

        # Consumable potion stack decrement
        pot_iid = b"\xdd\x01\x00\x00\x00\x00\x2a\x03"
        cs.hp = 20
        cs.register_item(pot_iid, 0x700033FA, "Potion of Cure Light Wounds", price=25)
        cs.item_stacks[pot_iid] = 1
        cs.use_healing_potion(sess, pot_iid, rng=random.Random(1))
        self.assertGreater(cs.hp, 20)
        self.assertNotIn(pot_iid, cs.registered_items)

        # Passive Spot + Trap Reflex damage
        trap_iid = b"\xee\x01\x00\x00\x00\x00\x2a\x03"
        cs.spawn_names[trap_iid] = (0x70001234, "Blade Trap")
        cs.spawn_pos[trap_iid] = (cs.pos_x + 1.0, cs.pos_y, cs.pos_z)
        cs.trained_skills["Skill_Spot"] = 10
        trap_pkts = cs.check_traps_and_spot(sess, 100.0, rng=random.Random(2))
        self.assertTrue(trap_pkts)
        txt = _utf16_text(b"".join(trap_pkts))
        self.assertIn("Spot", txt)
        self.assertIn("Trap", txt)

    def test_npc_dialogue_engine_and_reconstructed_quests(self) -> None:
        npc_iid = b"\x33\x00\x00\x00\x04\x00\x2a\x03"
        for role, want_action in (
            ("banker", "open_bank"),
            ("vendor", "open_shop"),
            ("trainer", "levelup"),
            ("healer", "heal_and_bind"),
        ):
            conv = npc_dialogue_engine.build_service_conversation(npc_iid, f"Test {role}", role)
            body = conv.start()
            self.assertIsNotNone(body)
            assert body is not None
            parsed = dialogue_builder.parse_show_dialogue_body(body)
            self.assertEqual(parsed["npc_iid"], npc_iid)
            conv.choose(0)
            self.assertEqual(conv.last_action, want_action)

        # Quest giver branching dialogue ("Tell me more" -> "I accept")
        qconv = npc_dialogue_engine.build_service_conversation(npc_iid, "Aaron Tarren", "quest_giver", quest_key="miserys_peak")
        self.assertIsNotNone(qconv.start())
        next_body = qconv.choose(1)
        self.assertIsNotNone(next_body)
        qconv.choose(0)
        self.assertEqual(qconv.last_action, "bestow:miserys_peak")

        # Reconstructed quest engine (curated + SQLite 571-quest generic fallback)
        mp_spec = quest_engine.find_reconstructed_quest("Misery's Peak")
        self.assertIsNotNone(mp_spec)
        assert mp_spec is not None
        runner = quest_engine.ReconstructedQuestRunner(spec=mp_spec, difficulty="elite")
        ev0 = runner.start_event()
        self.assertIn("Elite", ev0.messages[0])
        for _ in range(6):
            runner.on_kill("Sahuagin Warrior")
        fin = runner.on_kill("Mindflayer of Misery's Peak")
        self.assertTrue(fin.completed)
        self.assertEqual(fin.favor_awarded, mp_spec.base_favor * 3)
        self.assertGreater(fin.xp_awarded, mp_spec.base_xp)

        # Generic quest lookup against real SQLite DB
        gen = quest_engine.find_reconstructed_quest("Land of Lamordia")
        self.assertIsNotNone(gen)
        assert gen is not None
        self.assertGreaterEqual(len(gen.objectives), 2)

        # Chat command integration check (`!char`, `!difficulty`, `!startquest`, `!spawn`, `!help`)
        sess, cs = _make_session()
        handler = TurbineHandshakeHandler(quiet=True)
        for cmd in ("!char", "!difficulty hard", "!spawn Skeleton Warrior", "!startquest Haverdasher", "!skills", "!favor", "!reaper", "!help"):
            out = chat_commands.dispatch_say_command(handler, sess, cs, cmd)
            self.assertTrue(out, f"Command {cmd!r} returned no packets")
        self.assertEqual(cs.difficulty, "hard")
        self.assertIsNotNone(sess.reconstructed_quest)


if __name__ == "__main__":
    unittest.main()

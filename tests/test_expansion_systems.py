"""Comprehensive tests for Jeets dialogue fix, auto-populated dungeons, dynamic quest rewards,
Enhancement/Epic Destiny/Reaper trees, gear stat & augment parsing, multiclassing, reincarnation,
patron favor milestones, hireling AI, wilderness slayers, and Co-Op multiplayer polish.
"""

from __future__ import annotations

import random
import struct
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ddo_offline import (
    coop_world,
    ddo_login_flow,
    ddo_world_flow,
    dungeon_populator,
    enhancement_engine,
    hireling,
    live_rules,
    npc_dialogue_engine,
    quest_engine,
    quest_rewards,
)
from ddo_offline.dialogue_builder import DIALOG_CLOSE, DIALOG_CONTINUE, parse_show_dialogue_body
from ddo_offline.turbine_protocol import TurbineHandshakeHandler, TurbineSession
from ddo_offline.world_combat import LiveMonster, LiveZoneCombatState


def _make_session_cs(
    char_name: str = "Hero",
    char_iid: bytes = b"\xe1\x14\x08\x00\x00\x00\x2a\x02",
    zone_slug: str = "korthos_village",
    class_name: str = "Fighter",
    level: int = 1,
    hp: int = 100,
    sp: int = 0,
):
    sess = TurbineSession(channel="zone", endpoint=("127.0.0.1", 9001), session_id=1)
    sess.seq_server = 10
    sess.zone_spawn_done = True
    sess.zone_transfer = ddo_world_flow.PendingZoneTransfer(
        subscription="sub",
        char_name=char_name,
        char_iid=char_iid,
        zone_slug=zone_slug,
        handoff_token=b"\x01" * 8,
        entity_did=0x70000001,
        gender_enum=1,
        class_did=0x7000002E,
    )
    cs = LiveZoneCombatState(
        zone_slug=zone_slug,
        player_name=char_name,
        player_ac=12,
        class_name=class_name,
        level=level,
        hp=hp,
        max_hp=hp,
        sp=sp,
        max_sp=sp,
        abilities={"STR": 16, "DEX": 14, "CON": 14, "INT": 12, "WIS": 12, "CHA": 12},
    )
    sess.combat_state = cs
    return sess, cs


def _extract_utf16_text(pkts: list[bytes]) -> str:
    blob = b"".join(pkts)
    out, cur, i = [], [], 0
    while i + 1 < len(blob):
        lo, hi = blob[i], blob[i + 1]
        if hi == 0 and 0x20 <= lo <= 0x7E:
            cur.append(chr(lo))
            i += 2
        else:
            if len(cur) >= 3:
                out.append("".join(cur))
            cur = []
            i += 1
    if len(cur) >= 3:
        out.append("".join(cur))
    return " | ".join(out)


class TestJeetsAndNpcDialogueFixes(unittest.TestCase):
    def test_jeets_step5_preserves_talktarget_before_showdialogue(self) -> None:
        sess, cs = _make_session_cs(zone_slug="shipwreck_shore")
        cs.sub_seq_0240 = 0x100
        pkts, _ = ddo_world_flow.build_jeets_dialogue_step_packets(
            sess, sess.zone_transfer, step=5, combat_state=cs
        )
        self.assertEqual(len(pkts), 4)
        # Extract (seq, is_frag, has_talktarget) in order from raw repacked packets
        talk_seq = None
        frag_seq = None
        for p in pkts:
            k = p.find(b"\x02\x40\x01\x00")
            if k != -1 and b"\x5e\x0b" in p[k : k + 12]:
                seq = struct.unpack_from("<H", p, k + 4)[0]
                if ddo_world_flow.JEETS_SHIMIS_IID in p:
                    talk_seq = seq
            kf = p.find(b"\x02\x50\x01\x00")
            if kf != -1:
                frag_seq = struct.unpack_from("<H", p, kf + 4)[0]
        self.assertIsNotNone(talk_seq)
        self.assertIsNotNone(frag_seq)
        self.assertLess(talk_seq, frag_seq, "Set TalkTarget=Jeets must execute BEFORE fragmented ShowDialogue!")

    def test_jeets_never_falls_through_to_generic_npc_conversation(self) -> None:
        handler = TurbineHandshakeHandler(quiet=True)
        sess, cs = _make_session_cs(zone_slug="shipwreck_shore")
        cs.spawn_names[ddo_world_flow.JEETS_SHIMIS_IID] = (0x7000B90A, "Jeets Shimis[mn]")
        self.assertEqual(handler._start_npc_conversation(sess, cs, ddo_world_flow.JEETS_SHIMIS_IID), [])

    def test_dynamic_npc_options_use_dialog_continue_for_action_buttons(self) -> None:
        for kind in ("banker", "vendor", "trainer", "healer", "quest_giver", "ambient"):
            conv = npc_dialogue_engine.build_service_conversation(
                b"\x01\x02\x03\x04\x05\x06\x07\x08", "Test NPC", kind, quest_key="redemption"
            )
            body = conv.start()
            self.assertIsNotNone(body)
            parsed = parse_show_dialogue_body(body)
            for opt, order in zip(parsed["options"], parsed["orders"]):
                if opt.value >= 0:
                    self.assertFalse(opt.closes, f"{kind} option value={opt.value} must use dialog=29")
                    self.assertEqual(opt.dialog, DIALOG_CONTINUE)
                    self.assertGreaterEqual(order, 1)
                else:
                    self.assertTrue(opt.closes)
                    self.assertEqual(opt.dialog, DIALOG_CLOSE)
                    self.assertEqual(order, -1)


class TestAutoDungeonAndDynamicRewards(unittest.TestCase):
    def test_build_dungeon_population_entries_places_mobs_shrine_boss_chest(self) -> None:
        area = SimpleNamespace(did=0x7000AABB, name="Crypt of Doom", block_x=10, block_y=20, public=False)
        rooms = [
            SimpleNamespace(cell=1, x=0.0, y=0.0, z=0.0),
            SimpleNamespace(cell=2, x=20.0, y=0.0, z=0.0),
            SimpleNamespace(cell=3, x=40.0, y=0.0, z=0.0),
            SimpleNamespace(cell=4, x=60.0, y=0.0, z=0.0),
        ]
        entries = dungeon_populator.build_dungeon_population_entries(
            area, rooms, region=1, start_xyz=(0.0, 0.0, 0.0)
        )
        self.assertGreaterEqual(len(entries), 6)
        self.assertEqual(dungeon_populator.pick_dungeon_theme("Crypt of Doom"), "undead")
        # Public hubs must never auto-populate monsters
        hub = SimpleNamespace(did=0x7000AA00, name="Market", block_x=10, block_y=20, public=True)
        self.assertEqual(dungeon_populator.build_dungeon_population_entries(hub, rooms, region=1, start_xyz=(0, 0, 0)), [])

    def test_zero_command_quest_start_auto_populates_and_opens_reward_picker(self) -> None:
        handler = TurbineHandshakeHandler(quiet=True)
        sess, cs = _make_session_cs(zone_slug="area_haverdasher_123456")
        spec = quest_engine.quest_for_zone("area_haverdasher_123456")
        self.assertIsNotNone(spec)
        self.assertEqual(spec.name, "Haverdasher")
        # Hubs must never auto-match a quest
        self.assertIsNone(quest_engine.quest_for_zone("korthos_village"))
        self.assertIsNone(quest_engine.quest_for_zone("the_harbor"))

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "offline.db"
            with patch("ddo_offline.ddo_login_flow.DEFAULT_DB_PATH", db):
                pkts = handler._start_reconstructed_quest(sess, cs, spec, auto_populate=True)
                self.assertTrue(any(b"\x00\x73\x00\xb5\x83" in p for p in pkts))  # native 0x83B5/0x73 bestow
                self.assertGreaterEqual(len(cs.monsters), 5)
                self.assertTrue(any("chest" in v[1].lower() for v in cs.spawn_names.values()))
                self.assertTrue(any("shrine" in v[1].lower() for v in cs.spawn_names.values()))
                # Complete quest -> opens native 0x86F6/0x01 end-reward picker
                rq = sess.reconstructed_quest
                for _ in range(3):
                    rq.on_kill("Giant Scorpion")
                rev = rq.on_kill("Giant Scorpion")
                self.assertTrue(rev.completed)
                r_pkts = handler._finish_reconstructed_quest_rewards(sess, cs, rq, rev)
                self.assertIsNotNone(sess.pending_reward_offer)
                self.assertTrue(any(b"\x00\x01\x00\xf6\x86" in p for p in r_pkts))
                # Claim reward #1
                c_pkts = handler._claim_pending_reward(sess, cs, index_1based=1)
                self.assertIsNone(sess.pending_reward_offer)
                self.assertIn("Claimed", _extract_utf16_text(c_pkts))


class TestEnhancementsDestiniesReaper(unittest.TestCase):
    def test_loads_sqlite_trees_and_enforces_prereqs(self) -> None:
        trees = enhancement_engine.load_enhancement_trees()
        self.assertGreaterEqual(len(trees), 80)
        destinies = enhancement_engine.list_epic_destinies()
        self.assertGreaterEqual(len(destinies), 10)
        self.assertEqual(enhancement_engine.epic_destiny_points(19), 0)
        self.assertEqual(enhancement_engine.epic_destiny_points(20), 4)
        self.assertEqual(enhancement_engine.epic_destiny_points(30), 44)

        sess, cs = _make_session_cs(class_name="Fighter", level=20, hp=200)
        cs.reaper_points = 5
        ok, _msg, _pkts = cs.train_reaper_node(sess, "reapers_constitution")
        self.assertFalse(ok)  # needs 5 spent in grim_barricade first
        base_prr = cs.effective_prr()
        base_hp = cs.max_hp
        ok, _msg, _pkts = cs.train_reaper_node(sess, "reapers_defense")
        self.assertTrue(ok)
        self.assertEqual(cs.effective_prr(), base_prr + 3)
        self.assertEqual(cs.effective_mrr(), 3)
        ok, _msg, _pkts = cs.train_reaper_node(sess, "reapers_resilience")
        self.assertTrue(ok)
        self.assertEqual(cs.max_hp, base_hp + 20)


class TestGearAugmentsFavorMulticlassTR(unittest.TestCase):
    def test_gear_buffs_augments_and_procs(self) -> None:
        ir = live_rules.lookup_item_rules("Acolyte's Lenses")
        self.assertIsNotNone(ir)
        self.assertTrue(any(st == "int" for st, _bt, _v in ir.buffs))
        aug = live_rules.lookup_augment_rules("Adamantine")
        self.assertIsNotNone(aug)
        self.assertIn("Adamantine", aug.dr_bypass)

        sess, cs = _make_session_cs(level=10, hp=150)
        base_int = cs.effective_ability("INT")
        cs.equipped_slots["goggles"] = (b"\x01" * 8, 0x70001111, "Acolyte's Lenses")
        self.assertGreater(cs.effective_ability("INT"), base_int)

        ok, _msg, _pkts = cs.slot_augment(sess, "weapon1", "Adamantine")
        self.assertTrue(ok)
        self.assertIn("adamantine", cs.effective_dr_bypasses())

    def test_multiclassing_three_class_cap_and_reincarnation(self) -> None:
        sess, cs = _make_session_cs(class_name="Fighter", level=1, hp=30, sp=0)
        cs.xp = live_rules.EPIC_XP_TABLE[4]  # enough for Lv5
        self.assertTrue(cs.check_level_ups(target_class="Rogue"))
        self.assertEqual(cs.level, 5)
        self.assertIn("Rogue", cs.class_split_display())
        self.assertTrue(live_rules.multiclass_has_evasion(cs.class_levels))
        self.assertGreater(live_rules.multiclass_bab(cs.class_levels, cs.level), 0)
        # Adding a 3rd class works, 4th class blocked
        cs.xp = live_rules.EPIC_XP_TABLE[5]
        self.assertTrue(cs.check_level_ups(target_class="Wizard"))
        ok_4th, msg_4th = cs._gain_level(target_class="Cleric")
        self.assertFalse(ok_4th)
        self.assertIn("3 heroic classes", msg_4th)

        # True Reincarnation at Lv20+
        cs.level = 20
        cs.xp = live_rules.EPIC_XP_TABLE[19]
        ok_tr, _msg, _pkts = cs.perform_reincarnation(sess, kind="heroic")
        self.assertTrue(ok_tr)
        self.assertEqual(cs.level, 1)
        self.assertEqual(sum(cs.past_lives.values()), 1)

    def test_patron_favor_tiers_grant_bonuses(self) -> None:
        patrons = live_rules.load_patrons()
        self.assertIn("The Coin Lords", patrons)
        unlocked = live_rules.patron_unlocked_tiers({"The Coin Lords": 160, "House Jorasco": 80})
        self.assertEqual(len(unlocked), 3)  # CL T1+T2, Jorasco T1
        bon = live_rules.patron_favor_bonuses({"The Coin Lords": 160, "House Jorasco": 80})
        self.assertIn("hp", bon)
        self.assertIn("skill_haggle", bon)


class TestHirelingSlayersAndCoopPolish(unittest.TestCase):
    def test_hireling_heals_and_fights(self) -> None:
        sess, cs = _make_session_cs(hp=100)
        cs.hp = 40  # below 65%
        h = hireling.summon_hireling("healer")
        subs = hireling.tick_hireling(cs, h, now=10.0, rng=random.Random(1))
        self.assertTrue(subs)
        self.assertGreater(cs.hp, 40)

        mob = LiveMonster(
            iid=b"\x99" * 8, entity_did=0x7000B82C, name="Kobold",
            max_hp=50, hp=50, ac=5, attack_bonus=20, damage_max=10,
            xp_reward=50, gold_reward=5, engaged=True,
        )
        cs.monsters[mob.iid] = mob
        cs.hp = 100
        h.next_action_ts = 0.0
        hireling.tick_hireling(cs, h, now=15.0, rng=random.Random(2))
        self.assertLess(mob.hp, 50)

    def test_wilderness_slayer_milestone_awards_bonus_xp(self) -> None:
        _sess, cs = _make_session_cs(zone_slug="korthos_island")
        cs.cell_id = 0x010101DF
        cs.wilderness_slayers["korthos_island"] = 9
        mob = LiveMonster(
            iid=b"\x88" * 8, entity_did=0x7000B82C, name="Sahuagin",
            max_hp=10, hp=0, ac=10, attack_bonus=1, damage_max=2,
            xp_reward=100, gold_reward=5,
        )
        out = cs._finish_monster_kill(mob)
        self.assertEqual(cs.wilderness_slayers["korthos_island"], 10)
        self.assertIn("Slayer Milestone: 10 kills!", _extract_utf16_text(out))

    def test_coop_hp_sync_kill_share_and_party_heal(self) -> None:
        s1, cs1 = _make_session_cs("Alice", b"\x01" * 8 + b"", zone_slug="the_harbor", hp=100)
        s2, cs2 = _make_session_cs("Bob", b"\x02" * 8 + b"", zone_slug="the_harbor", hp=100)
        s2.endpoint = ("127.0.0.1", 9002)
        s2.session_id = 2
        cs2.hp = 50
        rq = quest_engine.ReconstructedQuestRunner(
            spec=quest_engine.RECONSTRUCTED_QUESTS["haverdasher"], difficulty="normal"
        )
        s2.reconstructed_quest = rq

        # Party status
        lines = coop_world.party_status_lines([s1, s2], s1)
        self.assertTrue(any("Alice" in ln for ln in lines))
        self.assertTrue(any("Bob" in ln for ln in lines))

        # Shared kill XP, gold & reconstructed quest advance
        kill_pkts = coop_world.share_party_kill([s1, s2], s1, "Giant Scorpion", 120, 20)
        self.assertEqual(len(kill_pkts), 1)
        self.assertGreaterEqual(cs2.xp, 120)
        self.assertEqual(rq.progress.get("slay_scorpions"), 1)

        # Party heal
        heal_pkts, summary = coop_world.cast_party_heal([s1, s2], s1, 30, spell_label="Mass Cure")
        self.assertEqual(len(heal_pkts), 1)
        self.assertEqual(cs2.hp, 80)
        self.assertIn("Bob (+30 HP)", summary)

        # Live HP sync in coop_tick
        tick_pkts = coop_world.coop_tick([s1, s2], now=100.0)
        self.assertTrue(tick_pkts)


if __name__ == "__main__":
    unittest.main()

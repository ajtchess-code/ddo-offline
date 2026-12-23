"""Tests for auto-matched 0x0C NPC graphs, 370 feats & 30 stances, 445 Sentient filigrees,
Named Item Sets, Cannith Crafting, walk-up world doors, and Build & Live Sheet Web Panel UI.
"""

from __future__ import annotations

import json
import random
import unittest
from http import HTTPStatus

from ddo_offline import (
    ddo_world_flow,
    dungeon_populator,
    feat_stance_engine,
    gear_sets_engine,
    npc_conversations,
    quest_engine,
    spellbook_engine,
    web_ui,
    world_portals,
)
from ddo_offline.turbine_protocol import TurbineHandshakeHandler, TurbineSession
from ddo_offline.world_combat import LiveMonster, LiveZoneCombatState


def _make_live_handler_session(level: int = 10, hp: int = 150, sp: int = 100):
    handler = TurbineHandshakeHandler(quiet=True)
    sess = TurbineSession(channel="zone", endpoint=("127.0.0.1", 9001), session_id=7)
    sess.seq_server = 20
    sess.zone_spawn_done = True
    sess.zone_transfer = ddo_world_flow.PendingZoneTransfer(
        subscription="sub",
        char_name="Aragorn",
        char_iid=b"\x11\x22\x33\x44\x00\x00\x2a\x02",
        zone_slug="the_harbor",
        handoff_token=b"\x01" * 8,
        entity_did=0x70000001,
        gender_enum=1,
        class_did=0x7000002E,
    )
    cs = LiveZoneCombatState(
        zone_slug="the_harbor",
        player_name="Aragorn",
        player_ac=12,
        class_name="Fighter",
        level=level,
        hp=hp,
        max_hp=hp,
        sp=sp,
        max_sp=sp,
        abilities={"STR": 16, "DEX": 14, "CON": 14, "INT": 14, "WIS": 12, "CHA": 12},
    )
    sess.combat_state = cs
    handler.sessions_by_id[sess.session_id] = sess
    return handler, sess, cs


class TestAutoNpcGraphs(unittest.TestCase):
    def test_explicit_and_auto_matched_graph_lookup(self) -> None:
        self.assertEqual(npc_conversations.find_graph_for_npc(0x70002903, "Brother Augustus"), 0x0C00215E)
        npc_conversations._AUTO_GRAPHS["harbormaster"] = 0x0C009999
        try:
            self.assertEqual(npc_conversations.find_graph_for_npc(0x7000FFFF, "Harbormaster Zin"), 0x0C009999)
        finally:
            npc_conversations._AUTO_GRAPHS.pop("harbormaster", None)


class TestFeatsAndStances(unittest.TestCase):
    def test_loads_feats_and_enforces_prereqs_and_stats(self) -> None:
        feats = feat_stance_engine.load_feats()
        self.assertGreaterEqual(len(feats), 300)
        stances = feat_stance_engine.load_stances()
        self.assertGreaterEqual(len(stances), 25)

        _h, sess, cs = _make_live_handler_session(level=10, hp=150)
        base_hp = cs.max_hp
        ok, _msg, _ = cs.train_feat_validated(sess, "Toughness")
        self.assertTrue(ok)
        self.assertEqual(cs.max_hp, base_hp + 12)  # 3 + (10 - 1)

        base_ac = cs.effective_ac()
        ok_d, _msg, _ = cs.train_feat_validated(sess, "Dodge")
        self.assertTrue(ok_d)
        self.assertEqual(cs.effective_ac(), base_ac + 3)

        # Dodge prereq failure when DEX < 13
        cs2 = LiveZoneCombatState(
            zone_slug="the_harbor", player_name="LowDex", player_ac=10,
            abilities={"STR": 16, "DEX": 10, "CON": 14, "INT": 10, "WIS": 10, "CHA": 10},
        )
        ok_fail, reason = feat_stance_engine.validate_feat_prereqs(
            feat_stance_engine.find_feat("Dodge"), level=1, bab=1, abilities=cs2.abilities, owned_feats=[]
        )
        self.assertFalse(ok_fail)
        self.assertIn("DEX", reason)

        # Improved Critical doubles threat range in feat_combat_modifiers
        mods = feat_stance_engine.feat_combat_modifiers(["Improved Critical: Slashing", "Two Handed Fighting"])
        self.assertTrue(mods["crit_double"])
        self.assertEqual(mods["thf_glancing_mult"], 0.40)

        # Active combat stances apply real stats
        base_prr = cs.effective_prr()
        ok_s, _msg, _ = cs.toggle_stance(sess, "Defensive Stance")
        self.assertTrue(ok_s)
        self.assertEqual(cs.effective_prr(), base_prr + 6)
        ok_off, _msg, _ = cs.toggle_stance(sess, "Defensive Stance")
        self.assertTrue(ok_off)
        self.assertEqual(cs.effective_prr(), base_prr)


class TestFiligreesNamedSetsAndCrafting(unittest.TestCase):
    def test_filigree_rare_and_set_bonuses(self) -> None:
        fils = gear_sets_engine.load_filigrees()
        self.assertGreaterEqual(len(fils), 400)
        _h, sess, cs = _make_live_handler_session(level=20, hp=250)
        base_mrr = cs.effective_mrr()
        ok1, _m, _ = cs.slot_filigree(sess, "Angelic Wings: +1 Charisma", rare=True)
        self.assertTrue(ok1)
        ok2, _m, _ = cs.slot_filigree(sess, "Angelic Wings: +3 MRR", rare=False)
        self.assertTrue(ok2)
        # Base (+3 MRR) + Rare (+2 MRR) + 2pc SetBonus (+5 artifact MRR) = +10 MRR
        self.assertGreaterEqual(cs.effective_mrr(), base_mrr + 10)

    def test_named_item_sets_and_cannith_crafting(self) -> None:
        buffs, sets = gear_sets_engine.compute_named_set_bonuses(["Anger's Step", "Anger's Gift"])
        self.assertIn("Anger's Wrath", sets)
        self.assertTrue(any(st == "attack" and v == 2 for st, _bt, v in buffs))

        _h, sess, cs = _make_live_handler_session(level=12, hp=180)
        base_str = cs.effective_ability("STR")
        base_prr = cs.effective_prr()
        ok, _msg, _ = cs.craft_cannith_gear(sess, "ring1", 12, "strength", "sheltering")
        self.assertTrue(ok)
        self.assertEqual(cs.effective_ability("STR"), base_str + 5)  # 1 + 12 // 3
        self.assertEqual(cs.effective_prr(), base_prr + 17)          # 5 + 12

        # Crafted weapon elemental proc fires in handle_attack
        ok_w, _msg, _ = cs.craft_cannith_gear(sess, "weapon1", 12, "flaming", "deadly")
        self.assertTrue(ok_w)
        mob = LiveMonster(
            iid=b"\x77" * 8, entity_did=0x7000B82C, name="Target Dummy",
            max_hp=200, hp=200, ac=5, attack_bonus=1, damage_max=1, xp_reward=10, gold_reward=1,
        )
        cs.monsters[mob.iid] = mob
        pkts = cs.handle_attack(sess, sess.zone_transfer.char_iid, mob.iid, rng=random.Random(10))
        blob = b"".join(pkts)
        self.assertLess(mob.hp, 200)
        self.assertTrue(blob)


class TestWalkUpWorldDoors(unittest.TestCase):
    def test_resolves_stormreach_and_dungeon_doors(self) -> None:
        res1 = world_portals.resolve_world_door_destination("korthos_village", b"\x01" * 8, "Door to Heyton's Rest")
        self.assertIsNotNone(res1)
        self.assertEqual(res1[0], "heyton_s_rest")
        res2 = world_portals.resolve_world_door_destination("the_harbor", b"\x02" * 8, "Gate to The Marketplace")
        self.assertIsNotNone(res2)
        self.assertEqual(res2[0], "the_marketplace")
        doors = world_portals.list_zone_doors({b"\x01" * 8: (0x70001111, "Door to The Harbor")}, "the_marketplace")
        self.assertEqual(len(doors), 1)
        self.assertEqual(doors[0]["dest_slug"], "the_harbor")


class TestWebPanelBuildUi(unittest.TestCase):
    def test_live_overview_trees_and_actions_api(self) -> None:
        handler, _sess, cs = _make_live_handler_session(level=20, hp=200)
        cs.reaper_points = 5
        from ddo_offline.config import default_db_path

        router = web_ui.OfflineWebRouter(db_path=default_db_path(), world_name="OfflineTest", udp_handler=handler)

        st, _ct, html = router.handle_get("/ui")
        self.assertEqual(st, HTTPStatus.OK)
        self.assertIn("Build &amp; Live Sheet", html)

        st, _ct, ov_json = router.handle_get("/api/live/overview")
        self.assertEqual(st, HTTPStatus.OK)
        ov = json.loads(ov_json)
        self.assertEqual(ov["count"], 1)
        self.assertEqual(ov["characters"][0]["name"], "Aragorn")

        st, _ct, tr_json = router.handle_get("/api/trees")
        self.assertEqual(st, HTTPStatus.OK)
        tr = json.loads(tr_json)
        self.assertGreaterEqual(len(tr["epic_destinies"]), 10)
        self.assertIn("grim_barricade", tr["reaper_trees"])

        st, _ct, act_json = router.handle_post(
            "/api/live/action",
            json.dumps({"action": "train_reaper", "node": "reapers_defense"}).encode("utf-8"),
        )
        self.assertEqual(st, HTTPStatus.OK)
        act = json.loads(act_json)
        self.assertTrue(act["ok"])
        self.assertEqual(act["sheet"]["prr"], 3)

        # Spellbook API lookup
        st, _ct, sb_json = router.handle_get("/api/spellbook?class=Wizard&level=1")
        self.assertEqual(st, HTTPStatus.OK)
        sb = json.loads(sb_json)
        self.assertEqual(sb["class_name"], "Wizard")
        self.assertTrue(any(sp["name"] == "Magic Missile" for sp in sb["spells"]))

        # Spellbook live actions via Web Panel
        cs.class_name = "Wizard"
        cs.class_levels = {"Wizard": 5}
        cs.abilities["INT"] = 18
        cs.gold = 500
        cs.zone_slug = "korthos_village"
        st, _ct, sc_json = router.handle_post(
            "/api/live/action",
            json.dumps({"action": "scribe_scroll", "spell": "Fireball"}).encode("utf-8"),
        )
        self.assertEqual(st, HTTPStatus.OK)
        self.assertTrue(json.loads(sc_json)["ok"])
        st, _ct, pr_json = router.handle_post(
            "/api/live/action",
            json.dumps({"action": "prepare_spell", "spell": "Fireball"}).encode("utf-8"),
        )
        self.assertEqual(st, HTTPStatus.OK)
        pr = json.loads(pr_json)
        self.assertTrue(pr["ok"])
        self.assertIn("Fireball", pr["sheet"]["spellbook"]["classes"]["Wizard"]["prepared_spells"])


class TestSpellbookEngineAndShrineSwapping(unittest.TestCase):
    def test_sqlite_spellbooks_slots_and_auto_granted(self) -> None:
        wiz = spellbook_engine.load_class_spellbook("Wizard")
        clr = spellbook_engine.load_class_spellbook("Cleric")
        self.assertIsNotNone(wiz)
        self.assertIsNotNone(clr)
        self.assertGreaterEqual(len(wiz.spells), 180)
        self.assertGreaterEqual(len(clr.spells), 120)
        self.assertEqual(wiz.casting_stat, "INT")
        self.assertEqual(clr.casting_stat, "WIS")
        self.assertTrue(any(s.auto_granted and s.name == "Cure Light Wounds" for s in clr.spells))

        # Casting-stat minimum: INT 12 unlocks Lv1 & Lv2, NOT Lv3
        slots = spellbook_engine.spell_slots_for_class_level("Wizard", 5, casting_stat_score=12)
        self.assertIn(1, slots)
        self.assertIn(2, slots)
        self.assertNotIn(3, slots)

    def test_shrine_swapping_enforcement_and_scroll_scribing(self) -> None:
        _h, sess, cs = _make_live_handler_session(level=5, hp=80, sp=250)
        cs.class_name = "Wizard"
        cs.class_levels = {"Wizard": 5}
        cs.abilities["INT"] = 18
        cs.gold = 200
        cs.zone_slug = "heyton_s_rest"  # dungeon, not safe hub

        # Mid-dungeon before resting -> blocked
        ok, msg, _ = cs.prepare_spell(sess, "Magic Missile")
        self.assertFalse(ok)
        self.assertIn("Shrine", msg)

        # Resting at a Shrine unlocks spellbook swapping until combat
        cs.build_rest_packets(sess)
        self.assertTrue(cs.can_swap_spells())

        # Scribing Fireball deducts 75 gp (3 * 25) and lets Wizard prepare it
        ok_sc, _msg, _ = cs.scribe_scroll(sess, "Fireball")
        self.assertTrue(ok_sc)
        self.assertEqual(cs.gold, 125)
        ok_p, _msg, _ = cs.prepare_spell(sess, "Fireball")
        self.assertTrue(ok_p)
        ok_u, _msg, _ = cs.unprepare_spell(sess, "Fireball")
        self.assertTrue(ok_u)

        # Engaging a monster locks swapping again
        mob = LiveMonster(
            iid=b"\x88" * 8, entity_did=0x7000B82C, name="Skeleton",
            max_hp=50, hp=50, ac=10, attack_bonus=1, damage_max=1, xp_reward=10, gold_reward=1,
        )
        cs._engage(mob, 10.0)
        self.assertFalse(cs.can_swap_spells())


class TestExpandedCuratedQuestChains(unittest.TestCase):
    def test_all_new_iconic_quests_themes_and_doors(self) -> None:
        expected = {
            "shan_to_kor": "hobgoblin",
            "catacombs": "undead",
            "deleras_tomb": "undead",
            "tangleroot": "hobgoblin",
            "three_barrel_cove": "pirate",
            "vault_of_night": "dragon",
            "gianthold": "dragon",
            "ravenloft": "vampire",
            "sharn": "construct",
        }
        self.assertGreaterEqual(len(quest_engine.RECONSTRUCTED_QUESTS), 19)
        for qkey, want_theme in expected.items():
            spec = quest_engine.find_reconstructed_quest(qkey)
            self.assertIsNotNone(spec, f"Missing curated quest {qkey}")
            self.assertEqual(spec.quest_key, qkey)
            self.assertTrue(spec.objectives)
            self.assertTrue(spec.reward_pool)
            self.assertEqual(dungeon_populator.pick_dungeon_theme(qkey, spec.name), want_theme)
            door = world_portals.resolve_world_door_destination(
                "the_marketplace", b"\x05" * 8, f"Entrance to {qkey.replace('_', ' ').title()}"
            )
            self.assertIsNotNone(door, f"Missing door alias for {qkey}")


if __name__ == "__main__":
    unittest.main()

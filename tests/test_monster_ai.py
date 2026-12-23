"""Monster behaviour: noticing you, steering, ranged/caster roles, hit frames, resistances."""

from __future__ import annotations

import math
import random
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from ddo_offline import monster_ai, rules, server_settings
from ddo_offline.spells import SpellInfo
from ddo_offline.turbine_protocol import TurbineSession
from ddo_offline.world_combat import (
    LIFE_ALIVE,
    MONSTER_LEASH_SEC,
    MONSTER_MELEE_RANGE,
    LiveMonster,
    LiveZoneCombatState,
)

PLAYER_IID = b"\xe1\x14\x08\x00\x00\x00\x2a\x02"


def _chat(pkts) -> str:
    blob = b"".join(pkts)
    out, cur, i = [], [], 0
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


class _Fixed:
    """randint always returns `value` (clamped into the asked range)."""

    def __init__(self, value: int) -> None:
        self.value = value

    def randint(self, a: int, b: int) -> int:
        return max(a, min(b, self.value))


class _WallX:
    """A dungeon with one wall along x = `x` from y = -half to +half (and no floor data)."""

    def __init__(self, x: float = 5.0, half: float = 3.0) -> None:
        self.x, self.half = x, half
        self.floor = self

    def _crosses(self, x0, y0, x1, y1) -> bool:
        if (x0 - self.x) * (x1 - self.x) > 0 or x0 == x1:
            return False
        t = (self.x - x0) / (x1 - x0)
        return abs(y0 + (y1 - y0) * t) <= self.half

    def wall_between(self, x0, y0, x1, y1, z, reach=0.45) -> bool:
        return self._crosses(x0, y0, x1, y1)

    def clip_move(self, x, y, z, dx, dy, airborne=False):
        if not self._crosses(x, y, x + dx, y + dy):
            return dx, dy
        if dy and not self._crosses(x, y, x, y + dy):
            return 0.0, dy
        return 0.0, 0.0

    def height(self, x, y, z_ref):
        return None


def _state(**kw) -> tuple[TurbineSession, LiveZoneCombatState]:
    sess = TurbineSession(channel="zone", endpoint=("127.0.0.1", 1), session_id=1)
    sess.seq_server = 2
    sess.zone_transfer = SimpleNamespace(char_iid=PLAYER_IID, char_name="X", zone_slug="korthos_village")
    st = LiveZoneCombatState(zone_slug="korthos_village", player_name="X", player_ac=10, hp=200, max_hp=200, **kw)
    st.pos_x, st.pos_y, st.pos_z = 0.0, 0.0, 0.0
    return sess, st


def _mob(iid: int, x: float, y: float, **kw) -> LiveMonster:
    base = dict(
        iid=bytes([iid] * 8), entity_did=0x70001234, name=f"Kobold{iid}", max_hp=30, hp=30, ac=10,
        attack_bonus=5, damage_max=4, xp_reward=10, gold_reward=1, home=(x, y, 0.0),
    )
    base.update(kw)
    return LiveMonster(**base)


def _run(st, sess, start: float, seconds: float, step: float = 0.1, rng=None):
    out, t = [], start
    while t < start + seconds:
        t += step
        out.extend(st.tick(sess, now=t, rng=rng or random.Random(7)))
    return out, t


class RulesTests(unittest.TestCase):
    def test_modern_hit_chance_matches_formula_and_clamps(self) -> None:
        self.assertAlmostEqual(monster_ai.modern_hit_chance(10, 20), 0.5)  # 20.5/40 = .5125 -> .5
        self.assertEqual(monster_ai.modern_hit_chance(0, 100), 0.05)
        self.assertEqual(monster_ai.modern_hit_chance(100, 10), 0.95)

    def test_attack_roll_modes(self) -> None:
        hit, d20, text = monster_ai.attack_roll(5, 15, _Fixed(10))
        self.assertTrue(hit)
        self.assertEqual(text, "Roll 10+5=15 vs AC 15")
        self.assertFalse(monster_ai.attack_roll(50, 10, _Fixed(1))[0])  # natural 1
        hit, _d20, text = monster_ai.attack_roll(10, 20, _Fixed(50), modern=True)
        self.assertTrue(hit)  # 50% chance, rolled 50
        self.assertIn("50% to hit", text)
        self.assertFalse(monster_ai.attack_roll(10, 20, _Fixed(51), modern=True)[0])

    def test_resistance_rating(self) -> None:
        self.assertAlmostEqual(rules.resistance_multiplier(100), 0.5)
        self.assertAlmostEqual(rules.resistance_multiplier(-20), 1.2)
        self.assertEqual(rules.mitigate(10, 100), 5)
        self.assertEqual(rules.mitigate(1, 1000), 1)  # a hit always does something
        self.assertEqual(rules.mitigate(9, 0), 9)

    def test_spell_resistance_and_energy(self) -> None:
        self.assertEqual(monster_ai.spell_resistance_check(5, 0, _Fixed(1)), (False, 0))
        self.assertEqual(monster_ai.spell_resistance_check(5, 20, _Fixed(10)), (True, 10))
        self.assertEqual(monster_ai.spell_resistance_check(5, 15, _Fixed(10)), (False, 10))
        self.assertEqual(monster_ai.energy_of("Burning Hands"), "fire")
        self.assertEqual(monster_ai.energy_of("Ray of Frost"), "cold")
        self.assertEqual(monster_ai.energy_of("Magic Missile"), None)

    def test_kit_from_template(self) -> None:
        caster = monster_ai.kit_from_template({
            "AI_SpellSelection_SpellList": ["0x7000069B", 0x7000069B, {"Spell": 0x70000652}],
            "Combat_InnateAttack_Array": [{"DamageValue": "1d4"}, {"DamageValue": "1d6+1"}, {"Other": 1}],
            "Spell_Resistance": 14,
            "Fire_DamageResistance": 10,
        })
        self.assertEqual(caster.role, "caster")
        self.assertEqual(caster.spells, (0x7000069B, 0x70000652))
        self.assertEqual(caster.attacks, ("1d4", "1d6+1"))
        self.assertEqual(caster.spell_resistance, 14)
        self.assertEqual(caster.energy_resist, {"fire": 10})
        self.assertEqual(monster_ai.kit_from_template({"AI_Combat_NPC_m_PrimaryMissileDID": 0x70001111}).role, "ranged")
        self.assertEqual(monster_ai.kit_from_template({}).role, "melee")

    def test_settings_accept_combat_options(self) -> None:
        cleaned = server_settings._clean({"monster_aggro": 0, "modern_hit_chance": 1}, server_settings.DEFAULT_SETTINGS)
        self.assertIs(cleaned["monster_aggro"], False)
        self.assertIs(cleaned["modern_hit_chance"], True)
        self.assertIs(server_settings.DEFAULT_SETTINGS["monster_aggro"], True)


class SteeringTests(unittest.TestCase):
    never = staticmethod(lambda *a: False)

    def test_straight_line_when_clear(self) -> None:
        x, y, turn = monster_ai.steer(0, 0, 10, 0, 2.0, self.never)
        self.assertAlmostEqual(x, 2.0)
        self.assertAlmostEqual(y, 0.0)
        self.assertEqual(turn, 0)

    def test_turns_round_a_wall_and_remembers_the_side(self) -> None:
        wall = _WallX(x=1.0, half=0.5)
        x, y, turn = monster_ai.steer(0, 0, 10, 0, 2.0, lambda a, b, c, d: wall._crosses(a, b, c, d), side=-1)
        self.assertFalse(wall._crosses(0, 0, x, y))
        self.assertEqual(turn, -1)  # tried the remembered side first
        self.assertLess(y, 0)

    def test_crowding_pushes_aside(self) -> None:
        x, y, _ = monster_ai.steer(0, 0, 10, 0, 1.0, self.never, others=[(1.0, 0.0)])
        self.assertGreater(math.hypot(x - 1.0, y), monster_ai.SEPARATION_HARD)

    def test_boxed_in(self) -> None:
        self.assertIsNone(monster_ai.steer(0, 0, 10, 0, 1.0, lambda *a: True))

    def test_keepaway_goal(self) -> None:
        self.assertIsNone(monster_ai.keepaway_goal(9.0, 0, 0, 0))
        gx, gy = monster_ai.keepaway_goal(3.0, 0, 0, 0)
        self.assertAlmostEqual(gx, monster_ai.RANGED_PREFERRED)
        gx, _ = monster_ai.keepaway_goal(20.0, 0, 0, 0)
        self.assertAlmostEqual(gx, monster_ai.RANGED_PREFERRED)


class AggroTests(unittest.TestCase):
    def test_monster_notices_you_close_by(self) -> None:
        sess, st = _state()
        near, far = _mob(1, 6.0, 0.0), _mob(2, 30.0, 0.0)
        st.monsters = {near.iid: near, far.iid: far}
        pkts = st.tick(sess, now=100.0)
        self.assertTrue(near.engaged)
        self.assertFalse(far.engaged)
        self.assertIn("notices you", _chat(pkts))
        self.assertIn(PLAYER_IID, b"".join(pkts))  # NPC_Enemy: you are its target

    def test_stealth_halves_the_radius_and_setting_turns_it_off(self) -> None:
        sess, st = _state()
        st.stealth_active = True
        mob = _mob(1, 7.0, 0.0)
        st.monsters = {mob.iid: mob}
        st.tick(sess, now=100.0)
        self.assertFalse(mob.engaged)
        st.stealth_active = False
        st.monster_aggro = False
        st.tick(sess, now=101.0)
        self.assertFalse(mob.engaged)

    def test_walls_block_sight(self) -> None:
        sess, st = _state()
        st.dungeon = _WallX(x=3.0)
        st.cell_id = 0x01E3A45F
        hidden, seen = _mob(1, 6.0, 0.0), _mob(2, -6.0, 0.0)
        st.monsters = {hidden.iid: hidden, seen.iid: seen}
        st.tick(sess, now=100.0)
        self.assertFalse(hidden.engaged)
        self.assertTrue(seen.engaged)

    def test_friends_join_in(self) -> None:
        sess, st = _state()
        first, friend = _mob(1, 9.0, 0.0), _mob(2, 13.0, 0.0)
        st.monsters = {first.iid: first, friend.iid: friend}
        pkts = st.tick(sess, now=100.0)
        self.assertTrue(first.engaged and friend.engaged)
        self.assertIn("and 1 other(s) notice you", _chat(pkts))


class MovementTests(unittest.TestCase):
    def test_chasing_monster_goes_round_a_wall_on_the_floor(self) -> None:
        sess, st = _state()
        st.dungeon = _WallX(x=5.0, half=2.0)
        st.cell_id = 0x01E3A45F
        mob = _mob(1, 10.0, 0.0)
        st.monsters = {mob.iid: mob}
        st.monster_aggro = False
        st._engage(mob, 100.0)
        path = []
        t = 100.0
        for _ in range(60):
            t += 0.35
            st.tick(sess, now=t, rng=random.Random(1))
            path.append(tuple(mob.pos))
        for a, b in zip([(10.0, 0.0, 0.0)] + path, path):
            self.assertFalse(st.dungeon._crosses(a[0], a[1], b[0], b[1]), f"walked through the wall {a}->{b}")
        self.assertLessEqual(math.hypot(mob.pos[0], mob.pos[1]), MONSTER_MELEE_RANGE + 1e-6)

    def test_pack_spreads_out(self) -> None:
        sess, st = _state()
        st.monster_aggro = False
        mobs = [_mob(i, 12.0, 0.05 * i) for i in range(1, 5)]
        st.monsters = {m.iid: m for m in mobs}
        for m in mobs:
            st._engage(m, 100.0)
        t = 100.0
        for _ in range(40):
            t += 0.35
            st.tick(sess, now=t, rng=random.Random(1))
            st.hp = st.max_hp
        gaps = [math.hypot(a.pos[0] - b.pos[0], a.pos[1] - b.pos[1]) for a in mobs for b in mobs if a is not b]
        self.assertGreater(min(gaps), monster_ai.SEPARATION_HARD)

    def test_gives_up_then_walks_home(self) -> None:
        sess, st = _state()
        st.monster_aggro = False
        mob = _mob(1, 20.0, 0.0)
        st.monsters = {mob.iid: mob}
        st._engage(mob, 100.0)
        _run(st, sess, 100.0, 5.0)
        self.assertLess(mob.pos[0], 10.0)  # came after you
        mob.last_player_hit_ts = 0.0
        mob.next_swing_ts = 1e9
        st.tick(sess, now=106.0)
        self.assertFalse(mob.engaged)
        self.assertTrue(mob.returning)
        self.assertLess(mob.pos[0], 10.0)  # didn't teleport
        _run(st, sess, 106.0, 5.0)
        self.assertFalse(mob.returning)
        self.assertEqual(tuple(mob.pos), mob.home)

    def test_ranged_monster_backs_off_and_shoots(self) -> None:
        sess, st = _state()
        st.monster_aggro = False
        archer = _mob(1, 3.0, 0.0, role="ranged", attack_bonus=50)
        st.monsters = {archer.iid: archer}
        st._engage(archer, 100.0)
        pkts, _ = _run(st, sess, 100.0, 4.0)
        dist = math.hypot(archer.pos[0], archer.pos[1])
        self.assertGreaterEqual(dist, monster_ai.RANGED_MIN - 0.5)
        self.assertIn("shoots you", _chat(pkts))


class StrikeTests(unittest.TestCase):
    def _swinging(self):
        sess, st = _state()
        st.monster_aggro = False
        mob = _mob(1, 2.0, 0.0, attack_bonus=50)
        st.monsters = {mob.iid: mob}
        st._engage(mob, 100.0)
        st.tick(sess, now=100.0 + 1.01, rng=random.Random(3))  # first swing starts
        self.assertTrue(mob.strike_due)
        return sess, st, mob

    def test_blow_lands_at_the_hit_frame(self) -> None:
        sess, st, mob = self._swinging()
        hp = st.hp
        pkts = st.tick(sess, now=mob.strike_due + 0.01, rng=random.Random(3))
        self.assertLess(st.hp, hp)
        self.assertIn("hits you", _chat(pkts))

    def test_stepping_away_dodges(self) -> None:
        sess, st, mob = self._swinging()
        hp = st.hp
        st.pos_x = -6.0
        pkts = st.tick(sess, now=mob.strike_due + 0.01, rng=random.Random(3))
        self.assertEqual(st.hp, hp)
        self.assertIn("step out of reach", _chat(pkts))

    def test_innate_attacks_and_prr(self) -> None:
        sess, st = _state()
        mob = _mob(1, 0.0, 0.0, attack_bonus=50, attacks=("2d1",), damage_bonus=8)
        st.prr = 100
        hp = st.hp
        st._monster_counter_attack(mob, _Fixed(10))
        self.assertEqual(hp - st.hp, 5)  # (2 + 8) halved by 100 PRR

    def test_modern_hit_chance_setting(self) -> None:
        sess, st = _state()
        st.modern_hit_chance = True
        mob = _mob(1, 0.0, 0.0, attack_bonus=0)
        text = _chat(st._monster_counter_attack(mob, _Fixed(99)))
        self.assertIn("% to hit vs AC", text)


class CasterAndResistanceTests(unittest.TestCase):
    heal = SpellInfo(did=0x70000652, name="Cure Light Wounds", level=1, harmful=False, sp_cost=0,
                     dice="1d8", base_bonus=5, level_bonus=0, level_interval=0, max_caster_level=5)
    bolt = SpellInfo(did=0x7000069B, name="Acid Splash", level=1, harmful=True, sp_cost=0,
                     dice="2d1", base_bonus=8, level_bonus=0, level_interval=0, max_caster_level=5)

    def test_caster_heals_a_hurt_friend(self) -> None:
        sess, st = _state()
        st.monster_aggro = False
        priest = _mob(1, 9.0, 0.0, role="caster", spells=(self.heal, self.bolt))
        brute = _mob(2, 2.0, 0.0, hp=5)
        st.monsters = {priest.iid: priest, brute.iid: brute}
        for m in (priest, brute):
            st._engage(m, 100.0)
            m.next_swing_ts = 0.0
        brute.next_swing_ts = 1e9
        pkts = st.tick(sess, now=100.1, rng=_Fixed(4))
        self.assertGreater(brute.hp, 5)
        self.assertIn("casts Cure Light Wounds on Kobold2", _chat(pkts))

    def test_caster_casts_at_you_with_a_save(self) -> None:
        sess, st = _state()
        st.monster_aggro = False
        mage = _mob(1, 9.0, 0.0, role="caster", spells=(self.bolt,))
        st.monsters = {mage.iid: mage}
        st._engage(mage, 100.0)
        mage.next_swing_ts = 0.0
        hp = st.hp
        pkts = st.tick(sess, now=100.1, rng=_Fixed(1))  # save roll 1: fails
        self.assertEqual(hp - st.hp, 10)
        self.assertIn("casts Acid Splash at you for 10 damage (Reflex fail", _chat(pkts))
        self.assertGreater(mage.spell_ready_ts, 100.1)

    def test_spell_resistance_and_fire_resistance_on_your_spells(self) -> None:
        sess, st = _state(class_name="Wizard", level=3, max_sp=100, sp=100)
        fire = SpellInfo(did=0x70009999, name="Scorching Ray", level=1, harmful=True, sp_cost=5,
                         dice="2d1", base_bonus=18, level_bonus=0, level_interval=0, max_caster_level=5)
        mob = _mob(1, 2.0, 0.0, max_hp=100, hp=100, spell_resistance=30)
        st.monsters = {mob.iid: mob}
        with patch("ddo_offline.spells.spell_info", side_effect=lambda d, _c=0: fire if d == fire.did else None):
            pkts = st.handle_spell_cast(sess, PLAYER_IID, fire.did, mob.iid, rng=_Fixed(5), now=100.0)
            self.assertIn("shrugs off Scorching Ray", _chat(pkts))
            self.assertEqual(mob.hp, 100)
            mob.spell_resistance = 0
            mob.energy_resist = {"fire": 15}
            st.handle_spell_cast(sess, PLAYER_IID, fire.did, mob.iid, rng=_Fixed(5), now=200.0)
            self.assertEqual(mob.hp, 95)  # 20 fire damage, 15 resisted


class PopulateTests(unittest.TestCase):
    def test_creates_only_streamed_hostile_creatures(self) -> None:
        from ddo_offline.templates import MonsterStats

        sess, st = _state()
        foe, npc, unseen = b"\x01" * 8, b"\x02" * 8, b"\x03" * 8
        for iid, did in ((foe, 0x70000001), (npc, 0x70000002), (unseen, 0x70000001)):
            st.spawn_names[iid] = (did, "")
            st.spawn_pos[iid] = (50.0, 0.0, 0.0)
        st.streamed_iids = {foe, npc}

        def fake(did, name=""):
            kit = monster_ai.MonsterKit(role="ranged", attacks=("1d6",), spell_resistance=12)
            return MonsterStats(name="Archer" if did == 0x70000001 else "Jeets", hostile=did == 0x70000001,
                                challenge=1, level=2, max_hp=12, ac=12, attack_bonus=3, damage="1d6",
                                damage_max=8, fort=0, reflex=0, will=0, xp=50, damage_bonus=1, kit=kit,
                                weenie_type=65615)

        with patch("ddo_offline.templates.monster_for", side_effect=fake):
            self.assertEqual(st.populate_monsters(), 1)
        mob = st.monsters[foe]
        self.assertEqual((mob.role, mob.attacks, mob.spell_resistance, mob.level), ("ranged", ("1d6",), 12, 2))
        self.assertNotIn(npc, st.monsters)
        self.assertNotIn(unseen, st.monsters)
        self.assertEqual(st.life_state, LIFE_ALIVE)
        self.assertLess(MONSTER_LEASH_SEC, 1e9)


if __name__ == "__main__":
    unittest.main()


class StoryNpcTests(unittest.TestCase):
    """Jeets and Talbron's templates say they attack players; they must never become monsters."""

    def _stats(self, name: str, weenie_type: int, hostile: bool = True):
        from ddo_offline.templates import MonsterStats

        return MonsterStats(name=name, hostile=hostile, challenge=1, level=2, max_hp=12, ac=12, attack_bonus=3,
                            damage="1d6", damage_max=8, fort=0, reflex=0, will=0, xp=50, weenie_type=weenie_type)

    def test_jeets_is_never_populated_or_attackable(self) -> None:
        from ddo_offline.ddo_world_flow import JEETS_SHIMIS_IID

        sess, st = _state()
        st.zone_slug = "shipwreck_shore"
        sahuagin = b"\x05" * 8
        for iid, did in ((JEETS_SHIMIS_IID, 0x7000B90A), (sahuagin, 0x70000005)):
            st.spawn_names[iid] = (did, "")  # streamed objects carry no name
            st.spawn_pos[iid] = (1.0, 0.0, 0.0)
        st.streamed_iids = {JEETS_SHIMIS_IID, sahuagin}

        def fake(did, name=""):
            if did == 0x7000B90A:
                return self._stats("Jeets Shimis", 79)  # an NPC whose template says it attacks players
            return self._stats("Sahuagin Scout", 65615)

        with patch("ddo_offline.templates.monster_for", side_effect=fake):
            self.assertEqual(st.populate_monsters(), 1)
            self.assertNotIn(JEETS_SHIMIS_IID, st.monsters)
            self.assertIsNone(st._get_or_create_monster(JEETS_SHIMIS_IID))
        # The tutorial beach is scripted: its monsters don't come for you on their own.
        st.tick(sess, now=100.0)
        self.assertFalse(st.monsters[sahuagin].engaged)

    def test_friendly_template_name_blocks_a_blank_spawn_name(self) -> None:
        sess, st = _state()
        iid = b"\x06" * 8
        st.spawn_names[iid] = (0x70001234, "")
        st.spawn_pos[iid] = (1.0, 0.0, 0.0)
        st.streamed_iids = {iid}
        with patch("ddo_offline.templates.monster_for", return_value=self._stats("Talbron", 65615)):
            self.assertEqual(st.populate_monsters(), 0)
            self.assertIsNone(st._get_or_create_monster(iid))

    def test_npc_weenie_type_is_not_populated(self) -> None:
        sess, st = _state()
        iid = b"\x07" * 8
        st.spawn_names[iid] = (0x70001234, "")
        st.spawn_pos[iid] = (1.0, 0.0, 0.0)
        st.streamed_iids = {iid}
        with patch("ddo_offline.templates.monster_for", return_value=self._stats("Dock Worker", 79)):
            self.assertEqual(st.populate_monsters(), 0)

"""Spells read from the game's templates: cost, damage equation, missiles, healing."""

from __future__ import annotations

import random
import unittest
from unittest import mock

from ddo_offline import spells, templates

PROPS = {
    0x7000000B: {"ClassDesc_SpellCostTable": "0x70002203"},
    0x70002203: {"SpellSlotTable_List": [[5, 10, 15, 20, 25, 30, 35, 40, 45, 50]]},
    0x70000666: {  # Magic Missile (master)
        "Action@Action.m_bIsHarmful": True,
        "Spell_MaxCasterLevel": 25,
        "Spell_Array": ["0x7000001A"],
        "Spell_MaxMissiles_Equation": {"Equation_Progression": "0x700006DE"},
        "Effect_OnSpellEffects": [{"Effect": "0x7000003A"}],
    },
    0x7000001A: {"Spell_Master": "0x70000666", "Spell_Class": "0x7000000B", "Spell_Level": 1},
    0x700006DE: {"Progression_Array": [{"Progression_Level_Value": str(v)} for v in (1, 1, 2, 2, 3, 3, 4, 4, 5, 5)]},
    0x7000003A: {"DamageEquation": {"Equation_LevelBonus": 1, "Equation_LevelInterval": 2, "Equation_BaseValue": "1d2+3"}},
    0x70000652: {  # Cure Light Wounds
        "Spell_MaxCasterLevel": 5,
        "Effect_OnSpellEffects": [{"Effect": "0x700000C4"}],
    },
    0x700000C4: {"DamageEquation": {"Equation_BaseBonus": 2, "Equation_LevelBonus": 1, "Equation_LevelInterval": 1, "Equation_BaseValue": "1d6"}},
}


class SpellTests(unittest.TestCase):
    def setUp(self) -> None:
        spells.spell_info.cache_clear()
        spells.spell_costs.cache_clear()
        self.p = mock.patch.object(templates, "template_properties", lambda did: PROPS.get(did))
        self.p.start()

    def tearDown(self) -> None:
        self.p.stop()
        spells.spell_info.cache_clear()
        spells.spell_costs.cache_clear()

    def test_magic_missile(self) -> None:
        s = spells.spell_info(0x7000001A, 0x7000000B)
        assert s is not None
        self.assertEqual((s.level, s.sp_cost, s.harmful), (1, 5, True))
        rng = random.Random(1)
        for _ in range(50):
            self.assertTrue(4 <= s.roll(1, rng) <= 5)  # one missile, 1d2+3
        self.assertTrue(5 * (4 + 4) <= s.roll(9, rng) <= 5 * (5 + 4))  # five missiles, +4 each

    def test_cure_light_wounds_heals_and_caps_caster_level(self) -> None:
        s = spells.spell_info(0x70000652, 0x7000000B)
        assert s is not None
        self.assertFalse(s.harmful)
        rng = random.Random(2)
        for _ in range(50):
            self.assertTrue(1 + 2 + 5 <= s.roll(20, rng) <= 6 + 2 + 5)

    def test_not_a_spell(self) -> None:
        self.assertIsNone(spells.spell_info(0x7000000B))
        self.assertEqual(spells.roll_dice("2d1-1", random.Random(0)), 1)

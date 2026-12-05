"""Skill checks on objects, read from the game templates (Disable Device on a trap's control panel)."""

from __future__ import annotations

import random
import unittest
from unittest import mock

from ddo_offline import skills, templates

PROPS = {
    0x70000840: {"Usage@Usable.m_didAction": "0x7000019D", "Spell_SaveDC": 18},  # Control Panel
    0x7000019D: {
        "Skill_Total_Name": "Skill_DisableDevice",
        "Skill_KeyAbility": 4,
        "Skill_CanUseUntrained": False,
        "Skill@Skill.m_nCriticalFailure": -5,
        "Action@Action.m_fHoldDuration": 2.0,
    },
    0x70000001: {"Usage@Usable.m_didAction": "0x70002530"},  # an item: its action is no skill
    0x70002530: {},
}


class SkillTests(unittest.TestCase):
    def setUp(self) -> None:
        self.p = mock.patch.object(templates, "template_properties", lambda did: PROPS.get(did))
        self.p.start()

    def tearDown(self) -> None:
        self.p.stop()

    def test_control_panel_is_disable_device_dc18(self) -> None:
        use = skills.skill_use_for(0x70000840)
        assert use is not None
        self.assertEqual((use.skill, use.ability, use.dc, use.hold, use.untrained_ok), ("Skill_DisableDevice", "INT", 18, 2.0, False))
        self.assertIsNone(skills.skill_use_for(0x70000001))

    def test_training_and_rolls(self) -> None:
        use = skills.skill_use_for(0x70000840)
        assert use is not None
        self.assertIsNone(skills.skill_bonus("Skill_DisableDevice", "Fighter", 5, 14))
        self.assertEqual(skills.roll_check(use, None)[0], "untrained")
        bonus = skills.skill_bonus("Skill_DisableDevice", "Rogue", 5, 14)
        self.assertEqual(bonus, 8 + 2)
        results = {skills.roll_check(use, bonus, random.Random(i))[0] for i in range(200)}
        self.assertTrue({"success", "failure", "critical"} <= results)

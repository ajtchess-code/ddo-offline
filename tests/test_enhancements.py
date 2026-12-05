"""Enhancement ranks read from feat templates, and training them from a client request."""

from __future__ import annotations

import struct
import unittest
from types import SimpleNamespace
from unittest import mock

from ddo_offline import enhancements, templates

DEFS = {
    0x10007EF3: SimpleNamespace(name="Enh_Dwarf_StalwartDefender_1"),
    0x10002CD1: SimpleNamespace(name="Advancement_TotalActionPoints"),
    0x100033B3: SimpleNamespace(name="Advancement_ActionPointsSpent"),
}
PROPS = {
    0x70019453: {"Feat_Category": "0x00000008", "Feat_AcquisitionCounter": "Enh_Dwarf_StalwartDefender_1", "Benefit_Cost": 4},
    0x7002FECE: {"Item_Something": 1},  # a tome: not an enhancement
}


class EnhancementTests(unittest.TestCase):
    def setUp(self) -> None:
        enhancements.enhancement_for.cache_clear()
        enhancements.property_id.cache_clear()
        self.patches = [
            mock.patch.object(templates, "property_definitions", lambda: DEFS),
            mock.patch.object(templates, "template_properties", lambda did: PROPS.get(did)),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self) -> None:
        for p in self.patches:
            p.stop()
        enhancements.enhancement_for.cache_clear()
        enhancements.property_id.cache_clear()

    def test_reads_rank_from_template(self) -> None:
        enh = enhancements.enhancement_for(0x70019453)
        assert enh is not None
        self.assertEqual((enh.counter_id, enh.cost, enh.rank), (0x10007EF3, 4, 1))
        self.assertIsNone(enhancements.enhancement_for(0x7002FECE))

    def test_finds_ranks_in_a_request_and_trains_once(self) -> None:
        from ddo_offline.world_combat import LiveZoneCombatState

        payload = struct.pack("<IIQ", 5, 0x70019453, 0)
        ranks = enhancements.enhancements_in(payload)
        self.assertEqual([e.did for e in ranks], [0x70019453])
        cs = LiveZoneCombatState.create_for_zone("the_grotto", "Texas", class_did=0x7000000B)
        cs.level = 2
        session = SimpleNamespace(next_send_seq=lambda: 1)
        with mock.patch("ddo_offline.world_combat.pack_combat_sub_objects", lambda s, subs: b"".join(subs)):
            out = cs.build_train_enhancements(session, ranks)
            self.assertTrue(out)
            self.assertEqual(cs.ap_spent, 4)
            self.assertIn(struct.pack("<H", 0x7EF3), out[0])
            cs.build_train_enhancements(session, ranks)
        self.assertEqual(cs.ap_spent, 4)  # already owned

    def test_action_points_per_level(self) -> None:
        self.assertEqual(enhancements.total_action_points(1), 4)
        self.assertEqual(enhancements.total_action_points(25), 80)

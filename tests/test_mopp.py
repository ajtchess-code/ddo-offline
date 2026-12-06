import unittest

from ddo_offline.mopp import RootCut, read_root_cuts, terminal_pair_splits, verified_triangle_terminals


class MoppRootTests(unittest.TestCase):
    def test_root_coordinates_use_the_axis_origin_and_fixed_point_scale(self):
        self.assertEqual(RootCut("Y", 2, 8).mesh_interval((10, -5, 20), 131072), (-4, -1))
        with self.assertRaises(ValueError):
            RootCut("Y", 2, 8).mesh_interval((10, -5, 20), 0)

    def test_root_cuts_stop_at_next_opcode(self):
        code = bytes.fromhex("2800ff2700012600ff16807f013031")
        self.assertEqual(read_root_cuts(code), (
            (RootCut("Z", 0, 255), RootCut("Y", 0, 1), RootCut("X", 0, 255)), 9,
        ))

    def test_truncated_cut(self):
        with self.assertRaisesRegex(ValueError, "Truncated"):
            read_root_cuts(bytes.fromhex("2800"))

    def test_split_targets_match_the_two_face_fixture(self):
        code = bytes.fromhex("2800042700ff2600ff18817e013031")
        self.assertEqual(verified_triangle_terminals(code, 2), (0, 1))
        self.assertIsNone(verified_triangle_terminals(code[:-1], 2))
        self.assertIsNone(verified_triangle_terminals(code, 3))

    def test_terminal_pair_traces_the_divergent_split(self):
        even_first = bytes.fromhex("18817e013031")
        odd_first = bytes.fromhex("17817e013130")
        self.assertEqual(terminal_pair_splits(even_first, 2), ((0x18, 0),))
        self.assertEqual(terminal_pair_splits(odd_first, 2), ((0x17, 1),))
        self.assertIsNone(terminal_pair_splits(even_first[:-1], 2))

    def test_grouped_shape_keys_require_matching_render_group_counts(self):
        code = bytes.fromhex("18817e01305300100000")
        self.assertEqual(verified_triangle_terminals(code, 2, group_face_counts=(1, 1)), (0, 1 << 20))
        self.assertIsNone(verified_triangle_terminals(code, 2, group_face_counts=(2,)))
        self.assertIsNone(verified_triangle_terminals(code, 2))
        self.assertEqual(verified_triangle_terminals(
            code, 1, group_face_counts=(1, 1), require_complete=False,
        ), (0, 1 << 20))

    def test_reachable_leaf_validation_can_report_a_sparse_face_table(self):
        code = bytes.fromhex("18817e013031")
        self.assertIsNone(verified_triangle_terminals(code, 3))
        self.assertEqual(verified_triangle_terminals(code, 3, require_complete=False), (0, 1))
        self.assertIsNone(verified_triangle_terminals(code, 1, require_complete=False))

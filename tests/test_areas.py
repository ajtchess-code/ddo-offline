"""Entering an unrecorded area: positions moved into its block, other objects dropped, area id swapped."""

from __future__ import annotations

import struct
import unittest

from ddo_offline.areas import Area, _patch_positions, build_area_stream, find_area, landblock_word


class AreaTests(unittest.TestCase):
    def test_landblock_word_and_find(self) -> None:
        self.assertEqual(landblock_word(0xA4, 0xE3), 0x01E3A45F)
        areas = [Area(0x70024CFB, "Reincarnation Grove", 59, 7, True, 1), Area(0x70039677, "Plains of Shavarath", 1, 2, False, 0)]
        self.assertEqual(find_area(areas, "reincarnation grove").did, 0x70024CFB)
        self.assertEqual(find_area(areas, "shavarath").name, "Plains of Shavarath")
        self.assertIsNone(find_area(areas, "nowhere"))

    def test_positions_and_stream(self) -> None:
        old, new = 0x0108025F, landblock_word(59, 7)
        pos = struct.pack("<I", old) + b"\x08" + struct.pack("<H", 6) + struct.pack("<fff", 16.0, 21.0, -100.0)
        out = _patch_positions(b"\x00\x00" + pos + b"\xff", old, new, 2, (95.5, 22.5, -116.0))
        self.assertEqual(out[2:6], struct.pack("<I", new))
        self.assertEqual(struct.unpack_from("<H", out, 7)[0], 2)
        self.assertEqual(struct.unpack_from("<fff", out, 9), (95.5, 22.5, -116.0))
        template = [
            {"pieces": [["0340056917752f00", (b"\x00\x00" + pos).hex()]]},  # player physics: kept, moved
            {"pieces": [["0300020000efeeb3b104002a03532000", pos.hex()]]},  # an NPC: dropped
            {"pieces": [["02400100862080bd0f00", "000600aa8606000000000068b50070"]]},  # area id
        ]
        area = Area(0x70024CFB, "Reincarnation Grove", 59, 7, True, 1)
        stream = build_area_stream(template, old, {0x7000B568}, area, new, 2, (95.5, 22.5, -116.0))
        self.assertEqual(len(stream), 2)
        self.assertIn(struct.pack("<I", new).hex(), stream[0]["pieces"][0][1])
        self.assertTrue(stream[1]["pieces"][0][1].endswith(struct.pack("<I", 0x70024CFB).hex()))

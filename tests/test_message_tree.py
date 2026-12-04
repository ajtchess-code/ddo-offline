"""Message tree (research tree), AC2 packet flag names and optional header lengths."""

from __future__ import annotations

import gzip
import json
import struct
import tempfile
import unittest
from pathlib import Path

from ddo_offline.ddo_world_flow import optional_header_length, packet_flag_names, split_world_packet
from ddo_offline.message_tree import build_tree, classify_piece


class TestPacketFlags(unittest.TestCase):
    def test_flag_names_follow_ac2(self) -> None:
        self.assertEqual(packet_flag_names(bytes.fromhex("00000004")), ["FRAGMENTS"])
        self.assertEqual(packet_flag_names(bytes.fromhex("00004006")), ["ENCRYPTED_CHECKSUM", "FRAGMENTS", "PAK"])
        self.assertEqual(packet_flag_names(bytes.fromhex("00080000")), ["CONNECT_ACK"])
        self.assertEqual(packet_flag_names(bytes.fromhex("00000802")), ["ENCRYPTED_CHECKSUM", "REFERRAL"])
        self.assertIn("FLOW", packet_flag_names(bytes.fromhex("08000000")))

    def test_header_length_matches_the_splitter(self) -> None:
        # Client packet with FLOW + TIME_SYNC + ECHO_REQUEST + PAK (seen ~2,400 times in the live capture).
        action = bytes.fromhex("0b004004")
        body = bytes.fromhex("00000003" "40fb312a5c5a3e52" "00000fe3" "18000000e0ff") + bytes.fromhex("0340020100272e00") + bytes(46)
        self.assertEqual(optional_header_length(action), 4 + 8 + 4 + 6)
        pieces, _ = split_world_packet(action, body)
        self.assertEqual(sum(len(h) + len(d) for h, d in pieces[:4]), optional_header_length(action))
        self.assertEqual(optional_header_length(bytes.fromhex("0c000004")), 8 + 6)  # ECHO_RESPONSE + FLOW
        self.assertEqual(optional_header_length(bytes.fromhex("08000004")), 6)  # FLOW alone (~7,800 client packets)


class TestMessageTree(unittest.TestCase):
    def test_pieces_are_named_and_decoded(self) -> None:
        body = bytearray(11 + 14)
        struct.pack_into("<II", body, 2, 77, 0x01E3A45F)
        body[10] = 0x08
        body = bytes(body[:11]) + b"\x03\x00" + struct.pack("<fff", 1.0, 2.0, 3.0) + b"\x10\x01" + bytes.fromhex("10010000000800000001040c04000000ffff7fff")
        node = classify_piece(bytes.fromhex("0340050100752f00"), body, "S->C")
        self.assertTrue(node["name"].startswith("physics reply"))
        self.assertEqual(node["fields"]["landblock"], "0x01e3a45f")
        self.assertEqual(node["fields"]["room"], 3)
        create = classify_piece(bytes.fromhex("0400010000000102030405060708" "8083"), bytes(9) + struct.pack("<I", 0x70000212), "S->C")
        self.assertIn("create", create["name"])
        self.assertEqual(create["fields"]["did"], "0x70000212")

    def test_tree_filters_and_limits(self) -> None:
        rows = [
            {"i": 1, "t": 1.0, "dir": "S->C", "port": 9001, "act": "00000004", "seq": 5,
             "pieces": [["0400010000000102030405060708" "8083", "00" * 13]]},
            {"i": 2, "t": 2.0, "dir": "C->S", "port": 9001, "act": "00004004", "seq": 6,
             "pieces": [["00000005", ""], ["0340020100272e00", "00" * 46]]},
            {"i": 3, "t": 9.0, "dir": "S->C", "port": 9001, "act": "00000004", "seq": 7, "pieces": []},
        ]
        tree = build_tree(rows, end=5.0)
        self.assertEqual(len(tree["packets"]), 2)
        self.assertEqual(tree["packets"][1]["flags"], ["FRAGMENTS", "PAK"])
        self.assertEqual(tree["packets"][1]["children"][1]["name"], "movement frame (03 40 02 .. 27)")
        self.assertEqual(len(build_tree(rows, grep="movement")["packets"]), 1)
        self.assertTrue(build_tree(rows, limit=1)["truncated"])

    def test_research_tree_command_writes_a_report(self) -> None:
        from ddo_offline.cli import main as cli_main

        with tempfile.TemporaryDirectory() as td:
            sess = Path(td) / "s"
            sess.mkdir()
            with gzip.open(sess / "packets.part01.jsonl.gz", "wt") as fh:
                fh.write(json.dumps({"i": 1, "t": 0.5, "dir": "S->C", "port": 9001, "act": "00000004", "seq": 1,
                                     "pieces": [["0400010000000102030405060708" "8083", "00" * 13]]}) + "\n")
            out = Path(td) / "tree.json"
            self.assertEqual(cli_main(["research", "tree", str(sess), "--output", str(out)]), 0)
            report = json.loads(out.read_text())
        self.assertEqual(report["kind"], "message_tree")
        self.assertEqual(report["schema_version"], 1)
        self.assertEqual(len(report["packets"]), 1)


if __name__ == "__main__":
    unittest.main()


class TestTerrainIds(unittest.TestCase):
    def test_landblock_ids_and_records(self) -> None:
        from ddo_offline.terrain import is_outdoor, landblock_xy, parse_terrain_record, terrain_did

        self.assertEqual(landblock_xy(0x7C8B67DF), (0x67, 0x8B))
        self.assertTrue(is_outdoor(0x7C8B67DF))
        self.assertFalse(is_outdoor(0x01E3A45F))
        self.assertEqual(terrain_did(2, 0x67, 0x8B), 0x8002678B)
        values = [i * 10 for i in range(9)]
        grid = parse_terrain_record(struct.pack("<IIII", 0x8002678B, 0, 0, 9) + struct.pack("<9H", *values), 2, 0x67, 0x8B)
        self.assertEqual(grid.side, 3)
        self.assertAlmostEqual(grid.raw_at(0.0, 0.0), 0.0)
        self.assertAlmostEqual(grid.raw_at(80.0, 80.0), 40.0)  # centre of a 3 x 3 grid
        self.assertAlmostEqual(grid.raw_at(120.0, 40.0), 50.0)  # triangle south-west to north-east
        self.assertIsNone(parse_terrain_record(b"short", 2, 0, 0))

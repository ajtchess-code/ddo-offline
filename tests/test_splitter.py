"""Packet splitting: every sub-object form seen in live captures, fragment reassembly, token scrubbing.

The examples are live layouts with made-up instance ids / contents.
"""

from __future__ import annotations

import struct
import unittest

from ddo_offline.capture_decode import Scrubber, fragment_info, reassemble_fragments, resplit_records
from ddo_offline.ddo_world_flow import split_world_packet

DATA = bytes.fromhex("00000004")
IID = bytes.fromhex("e014080000002a02")


def _split(body: bytes, action: bytes = DATA) -> list[tuple[bytes, bytes]]:
    pieces, _ = split_world_packet(action, body)
    assert sum(len(h) + len(d) for h, d in pieces) == len(body), "pieces must cover the whole body"
    return pieces


class TestSubObjectForms(unittest.TestCase):
    def test_04_04_is_laid_out_like_04_00(self):
        body = b"\x04\x04\x01\x00\x07\x00" + IID + b"\x6c\x01\x00" + b"\x04\x00\x01\x00\x01\x00" + IID + b"\x5f\x02\xaa\xbb"
        (h1, d1), (h2, d2) = _split(body)
        self.assertEqual((h1[14], d1), (0x6C, b"\x00"))
        self.assertEqual(d2, b"\xaa\xbb")

    def test_entity_fragments_put_index_and_count_before_the_iid(self):
        frag0 = b"\x04\x10\x02\x00\x00\x00\x00\x03" + IID + b"\x80\x83\x05\x00" + b"ABCDE"
        frag1 = b"\x04\x10\x02\x00\x00\x00\x01\x03" + IID + b"\x04\x00" + b"FGHI"
        frag2 = b"\x04\x10\x02\x00\x00\x00\x02\x03" + IID + b"\x81\x00" + b"J" * 0x100
        pieces = _split(frag0 + frag1) + _split(frag2)
        self.assertEqual([d for _, d in pieces], [b"ABCDE", b"FGHI", b"J" * 0x100])
        key, fidx, fcnt, op = fragment_info(pieces[0][0])
        self.assertEqual((fidx, fcnt, op, key[2]), (0, 3, b"\x80\x83", IID))

    def test_f000_word_after_the_op_is_a_subtype(self):
        # The server's own `f0 00` (subtype 0x19, one byte) followed by another object.
        f000 = bytes.fromhex("01020204000000000006f000") + bytes.fromhex("1900010000")
        nxt = bytes.fromhex("014080bd0300") + b"\x00\x01\x02"
        (h1, d1), (h2, d2) = _split(f000 + nxt)
        self.assertEqual(d1, b"\x00")
        self.assertEqual(d2, b"\x00\x01\x02")

    def test_chat_server_objects_and_their_fragments(self):
        ping = bytes.fromhex("020001000300" "1604000000000006" "813e" "0900") + bytes(9)
        (h, d), = _split(ping)
        self.assertEqual(h[14:16], b"\x81\x3e")
        f0 = bytes.fromhex("0210000008000002" "1704000000000006" "8141" "0500") + b"hello"
        f1 = bytes.fromhex("0210000008000102" "1704000000000006" "0300") + b"abc"
        a, = _split(f0)
        b, = _split(f1)
        self.assertEqual((a[1], b[1]), (b"hello", b"abc"))

    def test_short_ui_fragments_and_big_movement_fragments(self):
        ui0 = bytes.fromhex("015001000002" "80bd" "0400") + b"\x00\x1b\x00\x01"
        ui1 = bytes.fromhex("015001000102" "0300") + b"xyz"
        self.assertEqual([d for _, d in _split(ui0 + ui1)], [b"\x00\x1b\x00\x01", b"xyz"])
        mv0 = bytes.fromhex("03500261080002" "27" "0600") + bytes(6)
        mv1 = bytes.fromhex("03500261080102" "0400") + bytes(4)
        self.assertEqual([len(d) for _, d in _split(mv0 + mv1)], [6, 4])

    def test_flag_0x10_carries_an_eight_byte_field(self):
        action = bytes.fromhex("0c001006")  # latency + telemetry + the 0x10 field, data
        body = bytes(8) + bytes(8) + bytes(6) + b"\x04\x00\x01\x00\x01\x00" + IID + b"\x5f\x01\x07"
        pieces = _split(body, action)
        self.assertEqual(pieces[-1][1], b"\x07")


class TestReassemblyAndResplit(unittest.TestCase):
    def test_out_of_order_fragments_rebuild_a_creation(self):
        body = struct.pack("<I", 0) + b"\x04\x80\x81\x0d" + bytes(1) + struct.pack("<I", 0x70000212) + b"rest"
        h0 = b"\x04\x10\x02\x00\x00\x00\x00\x02" + IID + b"\x80\x83\x08\x00"
        h1 = b"\x04\x10\x02\x00\x00\x00\x01\x02" + IID + b"\x09\x00"
        records = [
            {"dir": "S->C", "port": 9001, "pieces": [[h1.hex(), body[8:].hex()]]},
            {"dir": "S->C", "port": 9001, "pieces": [[h0.hex(), body[:8].hex()]]},
        ]
        self.assertEqual(reassemble_fragments(records), 1)
        msg = records[1]["messages"][0]
        self.assertEqual((msg["op"], msg["iid"], bytes.fromhex(msg["data"])), ("8083", IID.hex(), body))
        self.assertEqual(records[1]["spawn"][0]["did"], "0x70000212")

    def test_resplit_recovers_packets_and_scrubs_tokens(self):
        token = b"eyJhbGciOiJIUzI1NiJ9.eyJhdWQiOiJkZG8ifQ.c2lnbmF0dXJl"
        f000 = bytes.fromhex("01020204000000000006f000") + b"\x16\x00" + bytes([len(token), 0]) + token
        frag0 = b"\x04\x10\x02\x00\x00\x00\x00\x01" + IID + b"\x80\x83\x02\x00" + b"ok"
        body = f000 + frag0
        header = bytes.fromhex("003e") + struct.pack(">H", len(body)) + DATA + bytes(12)
        records = [{"dir": "S->C", "port": 9001, "hex": (header + body).hex()}]
        stats = resplit_records(records)
        self.assertEqual((stats["split"], stats["split_errors"], stats["reassembled"]), (1, 0, 1))
        self.assertNotIn(token.hex(), records[0]["hex"])
        self.assertEqual(len(records[0]["hex"]), len((header + body).hex()), "scrubbing keeps lengths")

    def test_scrubber_removes_tokens_in_text_too(self):
        s = Scrubber()
        self.assertNotIn("eyJ", s.scrub_text("token eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOjF9.sig_part"))


if __name__ == "__main__":
    unittest.main()


class TestShippedStreams(unittest.TestCase):
    def test_orphan_and_other_player_fragments_are_dropped(self):
        from ddo_offline.ddo_world_flow import drop_incomplete_fragments

        npc = bytes.fromhex("0102030405060708")
        player = bytes.fromhex("7716080000002a02")
        orphan = (b"\x04\x10\x01\x00\x00\x00\x01\x02" + npc + b"\x02\x00").hex()  # fragment 1 of 2, no 0
        whole0 = (b"\x04\x10\x01\x00\x01\x00\x00\x01" + npc + b"\x80\x83\x01\x00").hex()
        theirs = (b"\x04\x10\x01\x00\x02\x00\x00\x01" + player + b"\x80\x83\x01\x00").hex()
        stream = [{"kind": "data", "pieces": [[orphan, "aabb"], [whole0, "cc"], [theirs, "dd"]]}]
        cleaned, removed = drop_incomplete_fragments(stream)
        self.assertEqual(removed, 2)
        self.assertEqual(cleaned[0]["pieces"], [[whole0, "cc"]])

    def test_shipped_data_has_only_complete_fragmented_messages(self):
        import gzip
        import json
        from pathlib import Path

        from ddo_offline.ddo_world_flow import _fragment_group, _is_player_iid

        root = Path(__file__).resolve().parents[1] / "data"
        for path in sorted(root.rglob("*.json.gz")):
            with gzip.open(path, "rt", encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, list) or not data or not isinstance(data[0], dict):
                continue
            seen: dict = {}
            counts: dict = {}
            for entry in data:
                for h, _d in entry.get("pieces", []):
                    info = _fragment_group(bytes.fromhex(h))
                    if info:
                        seen.setdefault(info[0], set()).add(info[1])
                        counts[info[0]] = info[2]
                        if len(info[0]) == 3:
                            self.assertFalse(_is_player_iid(info[0][2]), f"{path.name}: another player's object")
            for group, idx in seen.items():
                self.assertTrue(all(i in idx for i in range(counts[group])), f"{path.name}: incomplete {group}")

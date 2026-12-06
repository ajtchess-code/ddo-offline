"""Capture tool: decoding, scrubbing, part splitting, summaries and the GitHub upload flow."""

from __future__ import annotations

import base64
import datetime
import gzip
import io
import json
import struct
import tempfile
import unittest
import urllib.error
from pathlib import Path

from ddo_offline.capture_decode import Scrubber, annotate, decode_capture, decode_ui_message, write_records
from ddo_offline.capture_tool import GitHubUploader, summarize
from ddo_offline.turbine_protocol import ACTION_DATA, TurbineHeader


class QuestCaptureTests(unittest.TestCase):
    def test_cannith_crystal_objective_counter_in_recorded_responses(self):
        from ddo_offline.quest_script import load_quest_script

        script = load_quest_script("the_cannith_crystal")
        remaining = []
        for beat in script["beats"]:
            for entry in beat.get("response", []):
                for h, d in entry["pieces"]:
                    message = decode_ui_message(bytes.fromhex(h), bytes.fromhex(d))
                    if message and "cultists_remaining" in message:
                        remaining.append(message["cultists_remaining"])
        self.assertEqual(remaining, list(range(14, 0, -1)))

    def test_quest_update_reports_the_same_quest_on_bestow_and_turn_in(self):
        bestow = bytes.fromhex("007300b5831400000001000000000000003529007001000000b1b60070")
        complete = bytes.fromhex("007300b5831400000001000000010000003529007000000000b1b60070")
        header = bytes.fromhex("024001005b1680bd1d00")
        records = annotate([(header, bestow), (header, complete)], "S->C")["quest_state"]
        self.assertEqual(records, [
            {"quest_did": "0x70002935", "npc_did": "0x7000b6b1", "state_words": [1, 0, 1]},
            {"quest_did": "0x70002935", "npc_did": "0x7000b6b1", "state_words": [1, 1, 0]},
        ])

    def test_reward_offer_and_submit_report_the_same_container(self):
        offer = bytes.fromhex("000100f6860c000000000000004200aeb104002a03")
        submit = bytes.fromhex("000500f686080000004200aeb104002a03")
        close = bytes.fromhex("000500f686080000000000000000000000")
        header = bytes.fromhex("02400100601980bd1500")
        self.assertEqual(annotate([(header, offer)], "S->C")["quest_rewards"], [
            {"kind": "offer", "container_iid": "4200aeb104002a03"},
        ])
        self.assertEqual(annotate([(header, submit), (header, close)], "C->S")["quest_rewards"], [
            {"kind": "submit", "container_iid": "4200aeb104002a03"},
            {"kind": "submit", "container_iid": "0000000000000000"},
        ])

    def test_area_and_partial_dialogue_do_not_report_a_speaker(self):
        header = bytes.fromhex("024001000f1680bd814d")
        self.assertIsNone(decode_ui_message(header, bytes.fromhex("000600aa86060000000000000068b50070")))
        partial = bytes.fromhex("00060073851c020000000002000000ffff")
        fragment = bytes.fromhex("025001001416000280bd81b4")
        self.assertEqual(decode_ui_message(fragment, partial), {
            "type": 6, "kind": "dialogue", "length": 540,
        })


def _raw20(payload: bytes, seq: int = 2) -> bytes:
    return TurbineHeader(0x00F1, len(payload), ACTION_DATA, seq, 0, 0).pack_raw20(payload)


def _physics_piece(room: int) -> bytes:
    body = (
        b"\x00\x00" + struct.pack("<II", 7, 0x01E3A45F) + b"\x08" + struct.pack("<H", room)
        + struct.pack("<fff", 0.3, -30.6, -198.4) + b"\x00\x02" + bytes.fromhex("10010000000800000001040504000000ffff7fff")
    )
    return b"\x03\x40\x05\x01\x00\x75" + struct.pack("<H", len(body)) + body


def _jsonl(path: Path, rows: list[dict]) -> None:
    t0 = datetime.datetime(2026, 12, 2, 12, 0, 0, tzinfo=datetime.timezone.utc)
    with path.open("w", encoding="utf-8") as fh:
        for i, r in enumerate(rows):
            r.setdefault("timestamp", (t0 + datetime.timedelta(seconds=i)).isoformat())
            fh.write(json.dumps(r) + "\n")


class TestCaptureDecode(unittest.TestCase):
    def test_offline_log_is_decoded_annotated_and_scrubbed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            log = Path(td) / "ddo_udp_x.jsonl"
            secret_name = "MyAccountName"
            chat = _raw20(b"\x01\x00\x03\x04" + secret_name.encode("utf-16-le") + b"\x00\x00")
            _jsonl(log, [
                {"channel": "zone", "direction": "S->C", "remote_port": 50000, "raw_hex": _raw20(_physics_piece(4)).hex()},
                {"channel": "marker", "direction": "--", "marker": f"fell through floor ({secret_name})", "raw_hex": ""},
                {"channel": "world", "direction": "S->C", "remote_port": 50000, "raw_hex": chat.hex()},
            ])
            sc = Scrubber()
            sc.add(secret_name)
            recs, stats = decode_capture(log, None, None, sc)
            self.assertEqual(stats.datagrams, 2)
            phys = [r for r in recs if r.get("physics")]
            self.assertEqual(phys[0]["physics"][0]["room"], 4)
            self.assertEqual(phys[0]["port"], 9001)
            self.assertEqual(stats.markers[0]["marker"], "fell through floor (" + "X" * len(secret_name) + ")")
            dump = json.dumps(recs)
            self.assertNotIn(secret_name.encode("utf-16-le").hex(), dump)
            self.assertNotIn(secret_name, dump)

    def test_parts_are_split_and_readable(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            import os

            recs = [{"i": i, "t": i, "hex": os.urandom(400).hex()} for i in range(3000)]
            parts = write_records(recs, Path(td), max_part_bytes=200_000)
            self.assertGreater(len(parts), 1)
            back = [json.loads(line) for p in parts for line in gzip.open(p, "rt")]
            self.assertEqual([r["i"] for r in back], list(range(3000)))

    def test_summary_lists_notes_and_rooms(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            log = Path(td) / "ddo_udp_x.jsonl"
            _jsonl(log, [{"channel": "zone", "direction": "S->C", "remote_port": 1, "raw_hex": _raw20(_physics_piece(6)).hex()}])
            recs, stats = decode_capture(log, None, None, Scrubber(), extra_markers=[(12.5, "about to jump")])
            md = summarize("grotto jump", log, stats, recs, "jumping in the grotto")
            self.assertIn("about to jump", md)
            self.assertIn("| 9001 |", md)
            self.assertIn("6", md.split("| 9001 |")[1].splitlines()[0])


class TestProcessSession(unittest.TestCase):
    def test_offline_session_saved_with_quality_zones_log_and_checklist(self) -> None:
        from unittest import mock

        from ddo_offline.capture_tool import NoteTaker, process_and_upload
        from ddo_offline.config import OfflineConfig

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            inst = root / "ddo"
            inst.mkdir()
            (inst / "dndclient64.log").write_text("1.0: error: The animation has 3 bones\n", encoding="utf-8")
            log = root / "ddo_udp_x.jsonl"
            _jsonl(log, [
                {"channel": "zone", "direction": "S->C", "remote_port": 1, "raw_hex": _raw20(_physics_piece(4)).hex()},
            ])
            cfg = OfflineConfig()
            cfg.capture_dir = str(root / "captures")
            notes = NoteTaker()
            notes.notes.append((3.0, "testing"))
            with mock.patch.object(OfflineConfig, "find_ddo_install", return_value=inst), \
                    mock.patch("ddo_offline.capture_tool.load_codebooks", return_value=(None, None)), \
                    mock.patch("ddo_offline.capture_tool.load_string_tokens", return_value={}):
                out = process_and_upload(log, cfg, "grotto run", "first offline test", notes, upload=False)
            assert out is not None
            readme = (out / "README.md").read_text(encoding="utf-8")
            self.assertIn("Capture loss", readme)
            self.assertIn("Game client log", readme)
            self.assertTrue((out / "client_log.txt").is_file())
            self.assertTrue(list(out.glob("packets.part*.jsonl.gz")))


class _FakeResp(io.BytesIO):
    def __init__(self, status: int, payload) -> None:
        super().__init__(json.dumps(payload).encode() if payload is not None else b"")
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class TestGitHubUpload(unittest.TestCase):
    def test_creates_private_repo_and_uploads_session(self) -> None:
        calls: list[tuple[str, str, dict]] = []
        files: dict[str, str] = {}
        blobs: dict[str, str] = {}
        created = False
        head = "parent"

        def opener(req, timeout=0):
            nonlocal created, head
            body = json.loads(req.data) if req.data else {}
            url = req.full_url.replace("https://api.github.com", "")
            calls.append((req.get_method(), url, body))
            if url == "/user":
                return _FakeResp(200, {"login": "ajtchess-code"})
            if url == "/repos/ajtchess-code/ddo-captures" and req.get_method() == "GET":
                if created:
                    return _FakeResp(200, {"private": True, "default_branch": "main"})
                raise urllib.error.HTTPError(url, 404, "nf", {}, io.BytesIO(b"{}"))
            if url == "/user/repos":
                self.assertTrue(body["private"])
                created = True
                return _FakeResp(201, {"html_url": "https://github.com/ajtchess-code/ddo-captures", "private": True})
            if "/contents/" in url:
                path = url.split("/contents/", 1)[1]
                if req.get_method() == "GET":
                    if path in files:
                        return _FakeResp(200, {"sha": "abc"})
                    raise urllib.error.HTTPError(url, 404, "nf", {}, io.BytesIO(b"{}"))
                files[path] = base64.b64decode(body["content"]).decode("utf-8", "ignore")
                return _FakeResp(201, {})
            if url.endswith("/git/blobs"):
                sha = str(len(blobs) + 1)
                blobs[sha] = base64.b64decode(body["content"]).decode("utf-8", "ignore")
                return _FakeResp(201, {"sha": sha})
            if "/git/ref/heads/" in url:
                return _FakeResp(200, {"object": {"sha": head}})
            if url.endswith("/git/commits/" + head):
                return _FakeResp(200, {"tree": {"sha": "parent-tree"}})
            if url.endswith("/git/trees"):
                self.assertEqual(body["base_tree"], "parent-tree")
                self.assertEqual({item["path"].rsplit("/", 1)[-1] for item in body["tree"]},
                                 {"README.md", "packets.part01.jsonl.gz"})
                return _FakeResp(201, {"sha": "capture-tree"})
            if url.endswith("/git/commits"):
                self.assertEqual(body["parents"], [head])
                return _FakeResp(201, {"sha": "capture-commit"})
            if "/git/refs/heads/" in url:
                self.assertFalse(body["force"])
                head = body["sha"]
                return _FakeResp(200, {})
            raise AssertionError(url)

        with tempfile.TemporaryDirectory() as td:
            sess = Path(td) / "2026-12-02_1200_grotto-jump"
            sess.mkdir()
            (sess / "README.md").write_text("# test", encoding="utf-8")
            (sess / "packets.part01.jsonl.gz").write_bytes(b"x")
            (sess / "unrelated.txt").write_bytes(b"must stay local")
            up = GitHubUploader("tok", opener=opener)
            owner = up.whoami()
            up.ensure_private_repo(owner, "ddo-captures")
            url = up.upload_session(owner, "ddo-captures", sess, progress=lambda m: None)
        self.assertIn("README.md", files)
        self.assertEqual(len(blobs), 2)
        self.assertEqual(head, "capture-commit")
        self.assertTrue(url.endswith("sessions/2026-12-02_1200_grotto-jump"))

    def test_refuses_public_repo(self) -> None:
        def opener(req, timeout=0):
            return _FakeResp(200, {"private": False, "html_url": "x"})

        with self.assertRaises(RuntimeError):
            GitHubUploader("tok", opener=opener).ensure_private_repo("me", "ddo-captures")


if __name__ == "__main__":
    unittest.main()


class TestWifiCaptures(unittest.TestCase):
    def test_pktmon_wifi_frames_labelled_ethernet_are_read(self) -> None:
        """pktmon on a Wi-Fi adapter writes raw 802.11 frames with an Ethernet link type."""
        from ddo_offline.pcap_analyzer import iter_pcap_udp

        payload = b"\x00\x00\x00\x00" + b"DDO!" * 4
        udp = struct.pack(">HHHH", 9036, 54000, 8 + len(payload), 0) + payload
        ip = bytearray(struct.pack(">BBHHHBBH4s4s", 0x45, 0, 20 + len(udp), 1, 0, 64, 17, 0,
                                   bytes([104, 29, 153, 76]), bytes([192, 168, 12, 111])))
        wifi_qos = bytes.fromhex("88027800d0577e5ebc6cbcaf6e292d82bcaf6e292d7f90b80000") + bytes.fromhex("aaaa030000000800")
        frame = wifi_qos + bytes(ip) + udp
        pcap = struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1)  # classic pcap, linktype 1 (Ethernet)
        pcap += struct.pack("<IIII", 1, 0, len(frame), len(frame)) + frame
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "live.pcap"
            f.write_bytes(pcap)
            got = list(iter_pcap_udp(f))
        self.assertEqual(len(got), 1)
        self.assertEqual((got[0].src_port, got[0].dst_port, got[0].payload), (9036, 54000, payload))


class TestLiveSessionScrub(unittest.TestCase):
    def test_account_name_and_ip_from_session_info_are_scrubbed(self) -> None:
        """Live servers send the account name and public IP in `06 81 0e` messages (seen 2026-12-02)."""
        acct = bytes.fromhex("0006810e24000006f3010d") + "someaccount12".encode("utf-16-le") + b"\x01\x00\x00\x00\x00"
        ip = bytes.fromhex("0006810e22000009 19010c".replace(" ", "")) + "203.0.113.45".encode("utf-16-le") + b"\x01\x00"
        later_chat = b"\x00\x00hello " + "someaccount12".encode("utf-16-le")
        sc = Scrubber()
        sc.learn_from_session_info(acct)
        sc.learn_from_session_info(ip)
        self.assertIn("someaccount12", sc.secrets)
        for blob in (acct, ip, later_chat):
            out = sc.scrub(blob)
            self.assertNotIn("someaccount12".encode("utf-16-le"), out)
            self.assertNotIn("203.0.113.45".encode("utf-16-le"), out)
            self.assertEqual(len(out), len(blob))
        self.assertEqual(sc.scrub(b"ver 10.0.19045.1 ok"), b"ver 10.0.19045.1 ok")  # 5-part versions untouched
        self.assertEqual(sc.scrub(b"ip=8.8.4.4;"), b"ip=XXXXXXX;")
        self.assertEqual(sc.scrub_text("from 192.168.1.20 now"), "from XXXXXXXXXXXX now")


class UiMessageDecodeTests(unittest.TestCase):
    def test_dialogue_window_classified_with_npc_and_strings(self) -> None:
        from ddo_offline.capture_decode import annotate

        npc = bytes.fromhex("934891b104002a03")
        token = 0x0A1B2C3D
        body = b"\x00\x06\x00\x73\x85" + struct.pack("<I", 20) + b"\x00" * 4 + struct.pack("<II", token, 0x25007E16) + npc
        tokens = {(0x25007E16, token): "Hoy, that's a nasty trap.", (0x25000010, token): "wrong table"}
        notes = annotate([(bytes.fromhex("02400100e70480bd"), body)], "S->C", tokens)
        self.assertEqual(notes["ui"][0]["kind"], "dialogue")
        self.assertEqual(notes["ui"][0]["npc_iid"], npc.hex())
        self.assertEqual(notes["strings"], ["Hoy, that's a nasty trap."])

    def test_banner_and_unknown_types(self) -> None:
        from ddo_offline.capture_decode import decode_ui_message

        hdr = bytes.fromhex("02400100fa0480bd")
        banner = b"\x00\x09\x00\xa1\x83" + struct.pack("<I", 0x41) + b"\x00" * 8
        self.assertEqual(decode_ui_message(hdr, banner)["kind"], "banner")
        self.assertIsNone(decode_ui_message(hdr, b"\x00\x99\x00\xa1\x83" + b"\x00" * 8))
        self.assertIsNone(decode_ui_message(bytes.fromhex("04400100"), banner))

    def test_entity_spawn_did(self) -> None:
        from ddo_offline.capture_decode import annotate

        hdr = b"\x04\x00\x01\x00\x00\x00" + bytes.fromhex("0d000001384e1a04") + b"\x80\x83\x00\x00"
        data = b"\x00" * 9 + struct.pack("<I", 0x7000078A) + b"\x00" * 8
        notes = annotate([(hdr, data)], "S->C")
        self.assertEqual(notes["spawn"], [{"iid": "0d000001384e1a04", "did": "0x7000078a"}])

    def test_tokens_need_matching_table(self) -> None:
        from ddo_offline.capture_decode import resolve_string_tokens

        tokens = {(0x25000010, 0x0FF5E454): "Quest Completed"}
        self.assertEqual(resolve_string_tokens(struct.pack("<II", 0x0FF5E454, 0x25000010), tokens), ["Quest Completed"])
        self.assertEqual(resolve_string_tokens(struct.pack("<II", 0x0FF5E454, 0x25000011), tokens), [])

    def test_spawn_name_from_namer(self) -> None:
        from ddo_offline.capture_decode import annotate

        hdr = b"\x04\x00\x01\x00\x00\x00" + bytes.fromhex("934891b104002a03") + b"\x80\x83\x00\x00"
        data = b"\x00" * 9 + struct.pack("<I", 0x7000B5A8) + b"\x00" * 8
        notes = annotate([(hdr, data)], "S->C", namer=lambda did: "Jeets Shimis" if did == 0x7000B5A8 else "")
        self.assertEqual(notes["spawn"][0]["name"], "Jeets Shimis")


class StringTableParserTests(unittest.TestCase):
    def test_table_with_zero_byte_at_offset_8_is_parsed(self) -> None:
        # Real layout of NPC name table 0x25007E48 (byte 8 == 0, three entries).
        from ddo_offline.string_table import parse_string_table_bytes

        raw = bytes.fromhex(
            "487e0025010000000003f50f4b0a00000000010000000643006c00650072006900630000000000"
            "007548a40d000000000100000015430065006c006c0069006d00610073002000560069006c006c00"
            "750068006e0065005b006e0066005d000000000000b535e5050000000001000000000000000000"
        )
        rows = parse_string_table_bytes(raw)
        self.assertIn((0x0A4B0FF5, "Cleric"), rows)
        self.assertIn((0x0DA44875, "Cellimas Villuhne[nf]"), rows)

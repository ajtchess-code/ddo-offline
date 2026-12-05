"""Capture loss check, zone recognition, recording checklist, markers and the client log bundle."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path

from ddo_offline.capture_quality import (
    LIVE_LOGIN_PORTS,
    Coverage,
    StatusTitle,
    client_log_highlights,
    copy_client_log,
    identify_zones,
    loss_advice,
    measure_loss,
)
from ddo_offline.capture_tool import NoteTaker


def _rec(port: int, seq: int, t: float = 0.0, act: str = "00000006", ch: str = "zone") -> dict:
    return {"dir": "S->C", "port": port, "seq": seq, "act": act, "t": t, "ch": ch}


class LossTests(unittest.TestCase):
    def test_gaps_count_retransmits_and_unreliable_repeats_do_not(self) -> None:
        recs = [_rec(9062, s) for s in (1, 2, 3, 3, 5, 6, 9, 10)]  # 4, 7, 8 lost; 3 repeated
        loss = measure_loss(recs)
        self.assertEqual((loss["expected"], loss["missing"]), (10 - 1 + 1, 3))

    def test_sequence_restart_starts_a_new_session(self) -> None:
        recs = [_rec(9062, s) for s in range(100, 400)] + [_rec(9062, s) for s in range(1, 50)]
        self.assertEqual(measure_loss(recs)["missing"], 0)

    def test_login_ports_and_chat_can_be_excluded(self) -> None:
        recs = [_rec(9006, s) for s in (1, 50)] + [_rec(2900, s, ch="chat") for s in (1, 90)] + [_rec(9062, s) for s in (1, 2)]
        self.assertEqual(measure_loss(recs, LIVE_LOGIN_PORTS)["missing"], 0)
        self.assertEqual(measure_loss(recs)["missing"], 48)

    def test_advice(self) -> None:
        self.assertIn("Excellent", loss_advice({"expected": 1000, "missing": 2, "pct": 0.2, "worst_ports": []}, True))
        bad = loss_advice({"expected": 1000, "missing": 60, "pct": 6.0, "worst_ports": [(34.0, 9062)]}, True)
        self.assertIn("Ethernet", bad)
        self.assertIn("9062", bad)


class ZoneTests(unittest.TestCase):
    def test_zones_in_order_and_quest_hint_wins(self) -> None:
        recs = [
            {"dir": "S->C", "port": 9062, "t": 10.0, "strings": ["Shipwreck Shore"]},
            {"dir": "S->C", "port": 9062, "t": 300.0, "strings": ["The Grotto"]},
            {"dir": "S->C", "port": 9031, "t": 900.0, "strings": ["The Wavecrest Tavern"]},
            {"dir": "S->C", "port": 9031, "t": 920.0, "strings": ["Protect the Wavecrest Tavern"]},
        ]
        keys = [z["key"] for z in identify_zones(recs)]
        self.assertEqual(keys[:2], ["shipwreck_shore", "the_grotto"])
        self.assertIn("the_collaborator", keys)

    def test_checklist_tracks_offline_runs_for_scripted_quests(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cov = Coverage(Path(td) / "coverage.json")
            self.assertEqual(cov.next_up()[0], "the_grotto")
            cov.record(["the_grotto"], live=True, session="a")  # a live run doesn't test the offline script
            self.assertEqual(cov.next_up()[0], "the_grotto")
            cov.record(["the_grotto"], live=False, session="b")
            self.assertEqual(Coverage(Path(td) / "coverage.json").next_up()[0], "korthos_village")
            self.assertTrue(any(line.startswith("  [x] The Grotto") for line in cov.checklist_lines()))


class MarkerAndLogTests(unittest.TestCase):
    def test_hotkey_marks_are_described_after_recording(self) -> None:
        nt = NoteTaker()
        nt.marks += [65.0, 130.0]
        answers = iter(["lever did nothing", ""])
        nt.describe_marks(ask=lambda _p: next(answers))
        self.assertEqual(nt.notes[0], (65.0, "lever did nothing"))
        self.assertIn("marker 2", nt.notes[1][1])
        self.assertEqual(nt.marks, [])

    def test_status_title(self) -> None:
        st = StatusTitle(time.time() - 754, lambda: 18532, lambda: 3)
        self.assertEqual(st.text(), "REC 12:34 | 18,532 packets | 3 markers (Ctrl+Alt+N to mark)")

    def test_client_log_copied_scrubbed_and_only_if_fresh(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            inst, out = Path(td) / "ddo", Path(td) / "out"
            inst.mkdir()
            out.mkdir()
            log = inst / "dndclient64.log"
            log.write_text(
                "1.0: Initializing client\n2.0: Attempting to set a NetSharedVisually property 12 on 34\n"
                "3.0: Attempting to set a NetSharedVisually property 56 on 78\nC:\\Users\\alice\\x\n",
                encoding="utf-8",
            )
            old = time.time() - 3600
            os.utime(log, (old, old))
            self.assertIsNone(copy_client_log(inst, time.time() - 60, out, str))  # stale: previous run
            path = copy_client_log(inst, old - 10, out, lambda s: s.replace("alice", "XXXXX"))
            assert path is not None
            self.assertNotIn("alice", path.read_text(encoding="utf-8"))
            hl = client_log_highlights(path)
            self.assertEqual(len(hl), 1)
            self.assertTrue(hl[0].startswith("2x "))


class LineCounterTests(unittest.TestCase):
    def test_counts_only_appended_lines(self) -> None:
        from ddo_offline.capture_quality import LineCounter

        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "cap.jsonl"
            f.write_text("a\nb\n", encoding="utf-8")
            c = LineCounter()
            self.assertEqual(c(f), 2)
            with open(f, "a", encoding="utf-8") as fh:
                fh.write("c\n")
            self.assertEqual(c(f), 3)
            self.assertEqual(c(None), 3)


def test_zones_named_from_chat_joins():
    from ddo_offline.capture_quality import identify_zones

    join = ("00" * 6 + "8141" + "00" * 4 + "(Eveningstar)+General".encode("utf-16-le").hex())
    recs = [
        {"t": 10.0, "dir": "S->C", "port": 2900, "ch": "chat", "hex": join},
        {"t": 9.9, "dir": "S->C", "port": 9022, "ch": "zone", "hex": "", "strings": []},
        {"t": 50.0, "dir": "S->C", "port": 9022, "ch": "zone", "hex": "", "strings": []},
        {"t": 60.0, "dir": "S->C", "port": 9072, "ch": "zone", "hex": "", "strings": []},
    ]
    recs.sort(key=lambda r: r["t"])
    zones = identify_zones(recs)
    assert [(z["key"], z["port"], z["t1"]) for z in zones] == [
        ("eveningstar", 9022, 50.0), ("instance_9072", 9072, 60.0)]

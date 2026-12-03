import gzip
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from ddo_offline.quest_lab import minimize_scenario, pairwise_plan, run_scenario, save_checkpoint, validate_quest
from ddo_offline.research import (
    compare, compare_zone_coverage, coverage, draft, export_files, session_manifest, write_json,
)
from ddo_offline.web_ui import OfflineWebRouter


class ResearchTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def session(self, name, events):
        folder = self.root / name
        folder.mkdir()
        rows = [
            {"dir": "S->C", "port": 9001, "ch": "zone", "t": i + 5, "act": "00000004",
             "seq": i + 1, **record}
            for i, record in enumerate(events)
        ]
        with gzip.open(folder / "packets.part01.jsonl.gz", "wt", encoding="utf-8") as handle:
            handle.writelines(json.dumps(row) + "\n" for row in rows)
        manifest = session_manifest(
            folder, rows, [{"t": 5, "marker": "start"}],
            [{"name": "The Harbor", "key": "the_harbor", "port": 9001, "t0": 5, "t1": rows[-1]["t"]}],
            {}, mode="offline", install=None, stats={}, log_highlights=[],
        )
        write_json(folder / "manifest.json", manifest)
        return folder

    def test_compare_draft_and_integrity(self):
        a = self.session("reference", [{"ui": [{"kind": "dialogue"}]}, {"ui": [{"kind": "objectives"}]}])
        b = self.session("candidate", [{"ui": [{"kind": "dialogue"}]}, {"ui": [{"kind": "banner"}]}])
        result = compare(a, b, marker="start")
        self.assertEqual(result["first_difference"]["reference_index"], 1)
        self.assertEqual(result["differences"][0]["candidate"][0]["event"], "banner")
        self.assertEqual(draft(a)["event_counts"], {"dialogue": 1, "marker": 1, "objectives": 1})
        path = b / "packets.part01.jsonl.gz"
        path.write_bytes(b"x")
        with self.assertRaisesRegex(ValueError, "differ from the manifest"):
            export_files(b)

    def test_entry_and_walkthrough(self):
        records = [{"spawn": [{"iid": "a", "did": "A", "name": "Vendor"}]}]
        extra = {"spawn": [{"iid": "b", "did": "B"}],
                 "entity_moves": [{"iid": "b", "x": 1, "y": 2, "z": 3}]}
        entry = self.session("entry", records)
        walkthrough = self.session("walkthrough", [*records, extra])
        reference = self.root / "reference.csv"
        reference.write_text("name,source,did\nVendor,map,\nDoor,walkthrough,B\nExit,map,C\n", encoding="utf-8")
        a = coverage(entry, zone="the_harbor", entry_seconds=0)
        b = coverage(walkthrough, start=5, entry_seconds=0, reference=reference)
        self.assertEqual(b["counts"]["later_entities"], 1)
        self.assertEqual(b["entities"][1]["first_position"]["xyz"], [1, 2, 3])
        self.assertEqual([item["name"] for item in b["reference_unobserved"]], ["Exit"])
        self.assertEqual(compare_zone_coverage(a, b)["new_templates"][0]["did"], "B")

    def test_legacy_capture_and_dashboard_route(self):
        folder = self.session("legacy", [{"ui": [{"kind": "banner"}]}])
        (folder / "manifest.json").unlink()
        self.assertEqual(draft(folder)["mode"], "legacy")
        router = OfflineWebRouter(self.root / "unused.db", "Local")
        status, _, payload = router.handle_get("/ui/research")
        self.assertEqual(status, 200)
        self.assertIn("Research Workbench", payload)
        self.assertIn("DDO Nexus", payload)

    def test_headless_quest_gate_and_distinct_kill_threshold(self):
        script = {"beats": [
            {"id": "lever", "kind": "use", "iid": "a", "unordered": True},
            {"id": "wave", "kind": "kills", "iids": ["b", "c", "d"], "min_kills": 2, "requires": ["lever"], "xp": 8},
        ]}
        scenario = {"actions": [
            {"action": "kill", "id": "b", "expect": {"completed": []}},
            {"action": "use", "id": "a", "expect": {"completed": ["lever"]}},
            {"action": "kill", "id": "b", "expect": {"completed": []}},
            {"action": "kill", "id": "c", "expect": {"completed": ["wave"], "xp": 8}},
            {"action": "kill", "id": "d", "expect": {"completed": [], "xp": 0}},
        ]}
        self.assertTrue(run_scenario(script, scenario)["passed"])
        scenario["actions"][0]["expect"] = {"xp": 1}
        self.assertEqual(run_scenario(script, scenario)["first_failed_step"], 1)
        script["beats"][0]["requires"] = ["wave"]
        self.assertIn("Cyclic", validate_quest(script)[0])

    def test_minimize_and_plan(self):
        quest = {"beats": [{"id": "lever", "kind": "use", "iid": "a"}]}
        scenario = {"actions": [
            {"action": "poll", "at": 2},
            {"action": "use", "id": "a", "at": 4, "expect": {"xp": 10}},
        ]}
        smaller = minimize_scenario(quest, scenario)
        self.assertEqual(smaller["actions"], scenario["actions"][1:])
        plan = pairwise_plan({"dimensions": {"a": ["0", "1"], "b": ["0", "1"], "c": ["0", "1"]}})
        self.assertEqual(plan["covered_pairs"], 12)
        self.assertLess(len(plan["scenarios"]), 8)

    def test_checkpoint_copies_current_data_and_refuses_replace(self):
        source, target = self.root / "save.db", self.root / "test.db"
        connection = sqlite3.connect(source)
        try:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("CREATE TABLE saved (step TEXT)")
            connection.execute("INSERT INTO saved VALUES ('harbor')")
            connection.commit()
            save_checkpoint(source, target)
            with self.assertRaises(FileExistsError):
                save_checkpoint(source, target)
        finally:
            connection.close()
        connection = sqlite3.connect(target)
        try:
            self.assertEqual(connection.execute("SELECT step FROM saved").fetchone(), ("harbor",))
        finally:
            connection.close()


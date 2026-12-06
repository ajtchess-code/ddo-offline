from __future__ import annotations

import base64
import io
import json
import tempfile
import unittest
from pathlib import Path

from ddo_offline import capture_tasks, capture_tool


class _FakeHttpResp:
    def __init__(self, status: int, body: dict) -> None:
        self.status = status
        self._raw = json.dumps(body).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestCaptureTasksAndHelper(unittest.TestCase):
    def test_bundled_catalog_valid_and_complete(self) -> None:
        tasks = capture_tasks.load_tasks_file()
        self.assertGreaterEqual(len(tasks), 150)

        ids = [t.id for t in tasks]
        self.assertEqual(len(ids), len(set(ids)), "Capture task IDs must be unique")

        cats = capture_tasks.summarize_categories(tasks)
        cat_names = {c["category"] for c in cats}
        for required in (
            "Spells - Cast & Buffs",
            "Spells - Damage & CC NPCs",
            "Weapons - Attacks & Damage NPCs",
            "Quests - Walkthroughs",
            "Quests - Puzzles, Traps & Objects",
            "Quest Difficulties - Elite & Reaper",
            "NPC Dialogue & Area Options",
            "Classes & Leveling Up",
            "Enhancements & Feats",
            "Skills & Special Actions",
            "Inventory, Vendors & Bank",
            "Public Areas & Movement",
        ):
            self.assertIn(required, cat_names)

        for t in tasks:
            self.assertTrue(t.title.strip())
            self.assertTrue(t.instructions.strip())
            self.assertIn(t.priority, ("high", "medium", "low"))
            self.assertIn(t.status, ("missing", "done"))

    def test_save_load_and_mark_done(self) -> None:
        tasks = capture_tasks.default_capture_tasks()
        updated = capture_tasks.mark_task_done(tasks, "spell_dmg_fireball", "2026-12-06_fireball_abc12345")
        self.assertIsNotNone(updated)
        assert updated is not None
        self.assertEqual(updated.status, "done")
        self.assertEqual(updated.session, "2026-12-06_fireball_abc12345")
        self.assertTrue(updated.completed_at)

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "capture_tasks.json"
            capture_tasks.save_tasks_file(tasks, p)
            reloaded = capture_tasks.load_tasks_file(p)
            fb = next(t for t in reloaded if t.id == "spell_dmg_fireball")
            self.assertEqual(fb.status, "done")
            self.assertEqual(fb.session, "2026-12-06_fireball_abc12345")

    def test_fetch_remote_tasks_from_github_api(self) -> None:
        sample = {
            "schema_version": 1,
            "tasks": [
                {
                    "id": "diff_heytons_r1",
                    "category": "Quest Difficulties - Elite & Reaper",
                    "title": "Do Heyton's Rest on Reaper 1",
                    "instructions": "Run Heyton's Rest on R1.",
                    "priority": "high",
                    "tags": ["reaper"],
                    "status": "missing",
                    "session": "",
                    "completed_at": "",
                }
            ],
        }
        b64 = base64.b64encode(json.dumps(sample).encode("utf-8")).decode("ascii")

        def fake_open(req, timeout=20):
            self.assertIn("repos/ajtchess-code/ddo-captures/contents/tasks/capture_tasks.json", req.full_url)
            self.assertEqual(req.get_header("Authorization"), "Bearer test_tok")
            return _FakeHttpResp(200, {"content": b64})

        loaded = capture_tasks.fetch_remote_tasks("ajtchess-code/ddo-captures", token="test_tok", opener=fake_open)
        self.assertIsNotNone(loaded)
        assert loaded is not None
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0].id, "diff_heytons_r1")

    def test_upload_session_includes_atomic_tasks_update(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sdir = Path(tmp) / "2026-12-06_140000_diff_heytons_r1_deadbeef"
            sdir.mkdir()
            (sdir / "README.md").write_text("# Test\n", encoding="utf-8")
            (sdir / "packets.part01.jsonl.gz").write_bytes(b"\x1f\x8b\x08\x00")

            seen_tree_paths: list[str] = []

            def fake_open(req, timeout=300):
                url = req.full_url
                method = req.get_method()
                body = json.loads(req.data.decode("utf-8")) if req.data else None
                if method == "GET" and url.endswith("/repos/ajtchess-code/ddo-captures"):
                    return _FakeHttpResp(200, {"private": True, "default_branch": "main"})
                if method == "GET" and url.endswith("/contents/tasks/capture_tasks.json"):
                    raw = capture_tasks.DEFAULT_DATA_FILE.read_bytes()
                    return _FakeHttpResp(200, {"content": base64.b64encode(raw).decode("ascii")})
                if method == "POST" and url.endswith("/git/blobs"):
                    return _FakeHttpResp(201, {"sha": "blobsha123"})
                if method == "GET" and url.endswith("/git/ref/heads/main"):
                    return _FakeHttpResp(200, {"object": {"sha": "tipsha"}})
                if method == "GET" and url.endswith("/git/commits/tipsha"):
                    return _FakeHttpResp(200, {"tree": {"sha": "treesha"}})
                if method == "POST" and url.endswith("/git/trees"):
                    seen_tree_paths.extend(e["path"] for e in body["tree"])
                    return _FakeHttpResp(201, {"sha": "newtreesha"})
                if method == "POST" and url.endswith("/git/commits"):
                    return _FakeHttpResp(201, {"sha": "newcommitsha"})
                if method == "PATCH" and url.endswith("/git/refs/heads/main"):
                    return _FakeHttpResp(200, {"object": {"sha": "newcommitsha"}})
                raise AssertionError(f"Unexpected call {method} {url}")

            up = capture_tool.GitHubUploader("tok", opener=fake_open)
            blob = capture_tool._build_updated_tasks_blob(up, "ajtchess-code", "ddo-captures", "diff_heytons_r1", sdir.name)
            self.assertIsNotNone(blob)
            assert blob is not None
            parsed = json.loads(blob.decode("utf-8"))
            r1 = next(t for t in parsed["tasks"] if t["id"] == "diff_heytons_r1")
            self.assertEqual(r1["status"], "done")
            self.assertEqual(r1["session"], sdir.name)

            url = up.upload_session(
                "ajtchess-code",
                "ddo-captures",
                sdir,
                progress=lambda _m: None,
                extra_files={"tasks/capture_tasks.json": blob},
            )
            self.assertIn("ajtchess-code/ddo-captures/tree/newcommitsha/sessions/", url)
            self.assertIn("tasks/capture_tasks.json", seen_tree_paths)


if __name__ == "__main__":
    unittest.main()

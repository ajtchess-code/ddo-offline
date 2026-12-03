"""`play --hidden` (used by the launcher): no console, output to logs/play.log, errors as message boxes."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import ddo_offline.cli as cli


class HiddenPlayTests(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory()
        self.dir = Path(self.td.name)
        self.boxes: list[str] = []
        self.patches = [
            mock.patch.object(cli, "PLAY_LOG_DIR", self.dir),
            mock.patch.object(cli, "_message_box", lambda m, title="": self.boxes.append(m)),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self) -> None:
        for p in self.patches:
            p.stop()
        sys.stdout, sys.stderr = sys.__stdout__, sys.__stderr__
        cli._HIDDEN = False
        self.td.cleanup()

    def test_output_goes_to_the_log_and_previous_log_is_kept(self) -> None:
        (self.dir / "play.log").write_text("last time\n", encoding="utf-8")
        rc = cli._run_hidden(lambda: (print("[Server] running"), 0)[1])
        sys.stdout, sys.stderr = sys.__stdout__, sys.__stderr__
        self.assertEqual(rc, 0)
        self.assertIn("[Server] running", (self.dir / "play.log").read_text(encoding="utf-8"))
        self.assertEqual((self.dir / "play.prev.log").read_text(encoding="utf-8"), "last time\n")
        self.assertEqual(self.boxes, [])

    def test_crash_is_logged_and_shown(self) -> None:
        def boom() -> int:
            raise RuntimeError("ports busy")

        rc = cli._run_hidden(boom)
        sys.stdout, sys.stderr = sys.__stdout__, sys.__stderr__
        self.assertEqual(rc, 1)
        self.assertIn("Traceback", (self.dir / "play.log").read_text(encoding="utf-8"))
        self.assertIn("ports busy", self.boxes[0])

    def test_fatal_errors_show_a_message_instead_of_waiting_for_enter(self) -> None:
        cli._HIDDEN = True
        with mock.patch("builtins.input", side_effect=AssertionError("must not wait for input")):
            cli._pause_or_notify("Could not open the local server ports")
        self.assertIn("play.log", self.boxes[0])

    def test_launcher_starts_play_hidden(self) -> None:
        src = (Path(__file__).resolve().parents[1] / "installer" / "LauncherApp.cs").read_text(encoding="utf-8")
        self.assertIn("play --no-update --hidden", src)
        self.assertIn("CreateNoWindow = true", src[src.index("private void LaunchGame"):])

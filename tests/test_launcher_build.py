"""The updater rebuilds the launcher exe when (and only when) its source changes."""

from __future__ import annotations

import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ddo_offline import launcher_build as lb


def _fake_csc(dirpath: Path, fail: bool = False) -> Path:
    """A stand-in compiler: writes the /out: file (or fails)."""
    script = dirpath / "csc.py"
    script.write_text(
        "import sys\n"
        + ("sys.exit(1)\n" if fail else "")
        + "out=[a[5:] for a in sys.argv if a.startswith('/out:')][0]\n"
        "open(out,'wb').write(b'MZ new launcher')\n",
        encoding="utf-8",
    )
    if os.name == "nt":
        return script
    wrapper = dirpath / "csc"
    wrapper.write_text(f"#!/bin/sh\nexec '{sys.executable}' '{script}' \"$@\"\n", encoding="utf-8")
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IEXEC)
    return wrapper


@unittest.skipIf(os.name == "nt", "uses a POSIX shell stand-in for csc")
class LauncherBuildTests(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        (self.root / "installer").mkdir()
        (self.root / "data").mkdir()
        (self.root / lb.LAUNCHER_SRC).write_text("class A {}", encoding="utf-8")
        (self.root / lb.LAUNCHER_EXE).write_bytes(b"MZ old launcher")

    def tearDown(self) -> None:
        self.td.cleanup()

    def test_rebuilds_on_source_change_then_stays_up_to_date(self) -> None:
        with mock.patch.object(lb, "find_csc", return_value=_fake_csc(self.root)):
            self.assertTrue(lb.needs_rebuild(self.root))
            self.assertIn("rebuilt", lb.rebuild_launcher(self.root, force=True))
            self.assertEqual((self.root / lb.LAUNCHER_EXE).read_bytes(), b"MZ new launcher")
            self.assertEqual((self.root / (lb.LAUNCHER_EXE + ".old")).read_bytes(), b"MZ old launcher")
            self.assertFalse(lb.needs_rebuild(self.root))
            (self.root / lb.LAUNCHER_SRC).write_text("class B {}", encoding="utf-8")
            self.assertTrue(lb.needs_rebuild(self.root))

    def test_failed_compile_keeps_the_current_launcher(self) -> None:
        with mock.patch.object(lb, "find_csc", return_value=_fake_csc(self.root, fail=True)):
            self.assertIn("failed", lb.rebuild_launcher(self.root, force=True))
        self.assertEqual((self.root / lb.LAUNCHER_EXE).read_bytes(), b"MZ old launcher")
        self.assertTrue(lb.needs_rebuild(self.root))

    def test_missing_compiler_is_reported_not_raised(self) -> None:
        with mock.patch.object(lb, "find_csc", return_value=None):
            self.assertIn("not found", lb.rebuild_launcher(self.root, force=True))

    def test_compile_command_matches_the_installer(self) -> None:
        cmd = lb.compile_command(Path("csc.exe"), Path("L.cs"), Path("o.exe"), None)
        self.assertIn("/target:winexe", cmd)
        self.assertIn("/reference:System.Windows.Forms.dll", cmd)
        self.assertIn("/reference:System.Drawing.dll", cmd)

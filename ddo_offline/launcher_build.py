"""Rebuild the Windows launcher (`DDO-Offline-Launcher.exe`) from `installer/LauncherApp.cs`.

The launcher used to rebuild itself when its source changed, but a launcher built before that code
existed can never do it (the bootstrap problem). The Python updater runs this after every update
instead, so a new launcher always arrives with the update that ships its source.

Uses the C# compiler that ships with Windows (.NET Framework 4: `csc.exe`). The running launcher exe
can't be overwritten but can be renamed, so the new build goes to `.new`, the current exe moves to
`.old` (deleted by the launcher on its next start) and `.new` takes its place.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Optional

APP_ROOT_DEFAULT = Path(__file__).resolve().parent.parent
LAUNCHER_EXE = "DDO-Offline-Launcher.exe"
LAUNCHER_SRC = Path("installer") / "LauncherApp.cs"
LAUNCHER_ICON = Path("installer") / "ddo_offline.ico"
BUILD_META = Path("data") / "launcher_build.json"
COMPILE_TIMEOUT_SEC = 120


def find_csc() -> Optional[Path]:
    win = Path(os.environ.get("WINDIR", r"C:\Windows"))
    for sub in (r"Microsoft.NET\Framework64\v4.0.30319\csc.exe", r"Microsoft.NET\Framework\v4.0.30319\csc.exe"):
        p = win / sub
        if p.is_file():
            return p
    return None


def _source_hash(src: Path) -> str:
    return hashlib.sha256(src.read_bytes()).hexdigest()


def needs_rebuild(app_root: Path) -> bool:
    src = app_root / LAUNCHER_SRC
    if not src.is_file():
        return False
    exe = app_root / LAUNCHER_EXE
    if not exe.is_file():
        return True
    try:
        recorded = json.loads((app_root / BUILD_META).read_text(encoding="utf-8")).get("source_sha256", "")
    except (OSError, ValueError):
        recorded = ""
    return recorded != _source_hash(src)


def compile_command(csc: Path, src: Path, out: Path, icon: Optional[Path]) -> list[str]:
    cmd = [str(csc), "/nologo", "/target:winexe", "/optimize+", f"/out:{out}"]
    if icon is not None and icon.is_file():
        cmd.append(f"/win32icon:{icon}")
    cmd += ["/reference:System.Windows.Forms.dll", "/reference:System.Drawing.dll", str(src)]
    return cmd


def rebuild_launcher(app_root: Path, force: bool = False) -> str:
    """Rebuild if the source changed. Returns a one-line status (never raises)."""
    try:
        if os.name != "nt" and not force:
            return "launcher: not on Windows, skipped"
        if not force and not needs_rebuild(app_root):
            return "launcher: up to date"
        csc = find_csc()
        if csc is None:
            return "launcher: C# compiler (.NET Framework 4) not found, kept the current launcher"
        src = app_root / LAUNCHER_SRC
        exe = app_root / LAUNCHER_EXE
        new, old = exe.with_name(exe.name + ".new"), exe.with_name(exe.name + ".old")
        new.unlink(missing_ok=True)
        res = subprocess.run(
            compile_command(csc, src, new, app_root / LAUNCHER_ICON),
            capture_output=True, text=True, timeout=COMPILE_TIMEOUT_SEC,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if res.returncode != 0 or not new.is_file():
            err = (res.stdout or res.stderr or "").strip().splitlines()
            return "launcher: rebuild failed, kept the current launcher" + (f" ({err[-1][:160]})" if err else "")
        if exe.is_file():
            old.unlink(missing_ok=True)
            exe.replace(old)  # renaming a running exe is allowed on Windows
        new.replace(exe)
        (app_root / BUILD_META).write_text(json.dumps({"source_sha256": _source_hash(src)}), encoding="utf-8")
        return "launcher: rebuilt from the updated source (restart the launcher to use it)"
    except Exception as exc:  # an update must never fail because of the launcher
        return f"launcher: rebuild skipped ({type(exc).__name__}: {exc})"

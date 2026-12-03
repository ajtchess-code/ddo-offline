"""Self-updating GitHub updater for DDO Offline (pure Python 3 stdlib).

Checks `https://api.github.com/repos/ajtchess-code/ddo-offline` for newer commits on
`main` (or newer GitHub Releases when `channel="release"`), downloads the zipball, and
safely updates application code + static zone data while strictly preserving player
saves (`data/ddo_offline.db`), `config.json`, `captures/`, and bundled `runtime/`.
"""

from __future__ import annotations

import datetime
import io
import json
import shutil
import tempfile
import urllib.error
import urllib.request
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from . import GITHUB_BRANCH, GITHUB_REPO, __version__
from .zone_importer import seed_zone_catalog_if_empty

DEFAULT_APP_ROOT = Path(__file__).resolve().parent.parent
META_REL_PATH = Path("data") / "install_meta.json"
USER_AGENT = f"ddo-offline/{__version__}"

# Files/directories that are NEVER overwritten or deleted by an update.
PROTECTED_REL_PATHS = {
    "config.json",
    "data/ddo_offline.db",
    "data/ddo_offline.db-wal",
    "data/ddo_offline.db-shm",
    "data/ddo_offline.db-journal",
    "data/install_meta.json",
    "data/launcher_build.json",  # local launcher build record (launcher_build.py)
}
PROTECTED_TOP_DIRS = {"captures", "logs", "runtime", "refs", ".git", ".venv", "venv", "dist", "build"}

# Top-level directories and files that ARE managed by updates.
MANAGED_DIRS = ("ddo_offline", "installer", "tests")
MANAGED_ROOT_FILES = ("README.md", "LICENSE", "pyproject.toml", ".gitignore")
MANAGED_DATA_EXTS = (".json", ".gz", ".bin")


@dataclass
class UpdateCheckResult:
    ok: bool
    update_available: bool
    repo: str
    channel: str
    local_version: str
    local_commit: str
    remote_version: str
    remote_commit: str
    remote_message: str = ""
    remote_date: str = ""
    download_url: str = ""
    html_url: str = ""
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def load_install_meta(app_root: Path = DEFAULT_APP_ROOT) -> dict[str, Any]:
    meta_path = app_root / META_REL_PATH
    if meta_path.exists():
        try:
            data = json.loads(meta_path.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            pass
    return {
        "repo": GITHUB_REPO,
        "branch": GITHUB_BRANCH,
        "channel": "main",
        "version": __version__,
        "commit_sha": "",
        "updated_at": "",
    }


def save_install_meta(meta: dict[str, Any], app_root: Path = DEFAULT_APP_ROOT) -> Path:
    meta_path = app_root / META_REL_PATH
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    return meta_path


def _http_get_json(url: str, timeout: float = 10.0) -> Any:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": USER_AGENT,
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _http_download_bytes(url: str, timeout: float = 30.0) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": USER_AGENT,
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def check_for_updates(
    app_root: Path = DEFAULT_APP_ROOT,
    repo: Optional[str] = None,
    channel: Optional[str] = None,
    timeout: float = 8.0,
) -> UpdateCheckResult:
    """Query GitHub for the latest commit on `main` (or latest Release if `channel='release'`)."""
    meta = load_install_meta(app_root)
    target_repo = (repo or meta.get("repo") or GITHUB_REPO).strip()
    target_channel = (channel or meta.get("channel") or "main").strip().lower()
    branch = str(meta.get("branch") or GITHUB_BRANCH)
    local_ver = str(meta.get("version") or __version__)
    local_sha = str(meta.get("commit_sha") or "")

    try:
        if target_channel == "release":
            rel = _http_get_json(f"https://api.github.com/repos/{target_repo}/releases/latest", timeout=timeout)
            tag = str(rel.get("tag_name") or "").lstrip("vV")
            dl_url = str(rel.get("zipball_url") or "")
            html_url = str(rel.get("html_url") or f"https://github.com/{target_repo}/releases")
            msg = str(rel.get("name") or rel.get("tag_name") or "")
            pub = str(rel.get("published_at") or "")
            avail = bool(tag) and (tag != local_ver)
            return UpdateCheckResult(
                ok=True,
                update_available=avail,
                repo=target_repo,
                channel=target_channel,
                local_version=local_ver,
                local_commit=local_sha,
                remote_version=tag or local_ver,
                remote_commit=tag,
                remote_message=msg,
                remote_date=pub,
                download_url=dl_url,
                html_url=html_url,
            )

        # Default `main` channel: picks up EVERY commit pushed to GitHub immediately!
        commit_info = _http_get_json(
            f"https://api.github.com/repos/{target_repo}/commits/{branch}",
            timeout=timeout,
        )
        sha = str(commit_info.get("sha") or "")
        c_obj = commit_info.get("commit") or {}
        msg = str(c_obj.get("message") or "").splitlines()[0].strip()
        c_date = str((c_obj.get("committer") or {}).get("date") or "")
        html_url = str(commit_info.get("html_url") or f"https://github.com/{target_repo}")
        dl_url = (
            f"https://github.com/{target_repo}/archive/{sha}.zip"
            if sha
            else f"https://github.com/{target_repo}/archive/refs/heads/{branch}.zip"
        )

        # Also check latest release tag if available (non-fatal)
        remote_ver = local_ver
        try:
            rel = _http_get_json(f"https://api.github.com/repos/{target_repo}/releases/latest", timeout=4.0)
            tag = str(rel.get("tag_name") or "").lstrip("vV")
            if tag:
                remote_ver = tag
        except Exception:
            pass

        avail = bool(sha) and (sha != local_sha)
        return UpdateCheckResult(
            ok=True,
            update_available=avail,
            repo=target_repo,
            channel=target_channel,
            local_version=local_ver,
            local_commit=local_sha,
            remote_version=remote_ver,
            remote_commit=sha,
            remote_message=msg,
            remote_date=c_date,
            download_url=dl_url,
            html_url=html_url,
        )
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError) as exc:
        return UpdateCheckResult(
            ok=False,
            update_available=False,
            repo=target_repo,
            channel=target_channel,
            local_version=local_ver,
            local_commit=local_sha,
            remote_version=local_ver,
            remote_commit=local_sha,
            error=str(exc),
        )


def _is_protected(rel_posix: str) -> bool:
    norm = rel_posix.strip("/").lower()
    if norm in PROTECTED_REL_PATHS:
        return True
    first = norm.split("/", 1)[0]
    return first in PROTECTED_TOP_DIRS


class _UpdateTransaction:
    """Back up every file an update overwrites or deletes so a failed update can be rolled back.

    Windows often locks a file mid-update (antivirus, an open editor, a running exe). Without this,
    the install was left half old / half new and the exception crashed the launcher.
    """

    def __init__(self, app_root: Path, backup_dir: Path) -> None:
        self.app_root = app_root
        self.backup_dir = backup_dir
        self.backed_up: list[Path] = []   # rel paths whose original was saved
        self.created: list[Path] = []     # rel paths that did not exist before

    def _backup(self, target: Path) -> None:
        rel = target.relative_to(self.app_root)
        if rel in self.backed_up or rel in self.created:
            return
        if target.exists():
            dst = self.backup_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, dst)
            self.backed_up.append(rel)
        else:
            self.created.append(rel)

    def copy(self, src: Path, target: Path) -> None:
        self._backup(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)

    def unlink(self, target: Path) -> None:
        self._backup(target)
        target.unlink()

    def rollback(self) -> list[str]:
        problems: list[str] = []
        for rel in self.created:
            try:
                (self.app_root / rel).unlink(missing_ok=True)
            except OSError as exc:
                problems.append(f"{rel}: {exc}")
        for rel in self.backed_up:
            try:
                shutil.copy2(self.backup_dir / rel, self.app_root / rel)
            except OSError as exc:
                problems.append(f"{rel}: {exc}")
        return problems


def _copy_update_files(src_root: Path, app_root: Path, txn: _UpdateTransaction) -> tuple[int, int]:
    """Copy managed files from the extracted archive onto `app_root` through `txn` (rollback-able)."""
    files_updated = 0
    files_removed = 0
    # 1. Replace managed code/installer/test directories cleanly
    for dname in MANAGED_DIRS:
        src_dir = src_root / dname
        if not src_dir.is_dir():
            continue
        dst_dir = app_root / dname
        dst_dir.mkdir(parents=True, exist_ok=True)

        # Collect relative files in upstream dir so deleted files are pruned cleanly
        upstream_files: set[Path] = set()
        for f in src_dir.rglob("*"):
            if f.is_file() and "__pycache__" not in f.parts:
                rel = f.relative_to(src_dir)
                upstream_files.add(rel)
                rel_posix = (Path(dname) / rel).as_posix()
                if _is_protected(rel_posix):
                    continue
                txn.copy(f, dst_dir / rel)
                files_updated += 1

        for existing in list(dst_dir.rglob("*")):
            if existing.is_file() and "__pycache__" not in existing.parts:
                rel = existing.relative_to(dst_dir)
                if rel not in upstream_files and existing.suffix in (".py", ".ps1", ".cmd", ".bat"):
                    try:
                        txn.unlink(existing)
                        files_removed += 1
                    except OSError:
                        pass

    # 2. Update root documentation/project metadata files
    for fname in MANAGED_ROOT_FILES:
        src_f = src_root / fname
        if src_f.is_file():
            txn.copy(src_f, app_root / fname)
            files_updated += 1

    # 3. Update static game data assets inside `data/` while NEVER touching `ddo_offline.db` or `install_meta.json`
    src_data = src_root / "data"
    if src_data.is_dir():
        dst_data = app_root / "data"
        dst_data.mkdir(parents=True, exist_ok=True)
        for f in src_data.rglob("*"):
            if not f.is_file():
                continue
            rel = f.relative_to(src_data)
            rel_posix = (Path("data") / rel).as_posix()
            if _is_protected(rel_posix):
                continue
            if f.suffix.lower() not in MANAGED_DATA_EXTS:
                continue
            txn.copy(f, dst_data / rel)
            files_updated += 1
    return files_updated, files_removed


def apply_zip_update(
    zip_bytes: bytes,
    app_root: Path = DEFAULT_APP_ROOT,
    remote_version: str = "",
    remote_commit: str = "",
    repo: str = GITHUB_REPO,
    channel: str = "main",
    progress: Optional[Callable[[str], None]] = None,
) -> dict[str, Any]:
    """Safely apply a downloaded GitHub zipball onto `app_root` without touching player saves."""
    say = progress or (lambda _m: None)
    app_root = Path(app_root).resolve()
    staging_parent = app_root / ".update_staging"
    staging_parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix="stage_", dir=str(staging_parent)))
    backup_dir = Path(tempfile.mkdtemp(prefix="backup_", dir=str(staging_parent)))
    txn = _UpdateTransaction(app_root, backup_dir)
    files_updated = 0
    files_removed = 0

    try:
        say("Extracting update archive ...")
        try:
            with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
                zf.extractall(tmp_dir)
        except (zipfile.BadZipFile, OSError) as exc:
            return {"ok": False, "error": f"Invalid or incomplete update archive: {exc}"}

        # GitHub zipballs wrap everything in a single `<owner>-<repo>-<sha>/` top directory.
        entries = [p for p in tmp_dir.iterdir() if p.is_dir()]
        src_root = entries[0] if (len(entries) == 1 and (entries[0] / "ddo_offline").is_dir()) else tmp_dir
        if not (src_root / "ddo_offline" / "__init__.py").is_file():
            return {"ok": False, "error": "Invalid update archive: missing ddo_offline/__init__.py"}

        try:
            files_updated, files_removed = _copy_update_files(src_root, app_root, txn)
        except Exception as exc:
            problems = txn.rollback()
            msg = f"Update could not be applied ({type(exc).__name__}: {exc}); previous version restored."
            if problems:
                msg += f" Some files could not be restored: {'; '.join(problems[:5])}"
            say(msg)
            return {"ok": False, "error": msg}

        # 4. Re-seed static zone catalog (`imported_zones`, `zone_portals`, `zone_spawns`) in SQLite
        #    without touching `offline_roster`, `characters`, or `offline_store_purchases`!
        db_path = app_root / "data" / "ddo_offline.db"
        seed_path = app_root / "data" / "zone_catalog.json.gz"
        seeded = {"zones": 0, "portals": 0, "spawns": 0}
        if seed_path.is_file():
            seeded = seed_zone_catalog_if_empty(db_path=db_path, seed_path=seed_path, force=True)

        # 4b. Rebuild the launcher exe if its source changed (the old launcher can't do this itself)
        from .launcher_build import rebuild_launcher

        launcher_status = rebuild_launcher(app_root)
        say(launcher_status)

        # 5. Read newly installed version from updated `__init__.py` if not provided
        new_ver = remote_version or __version__
        init_py = app_root / "ddo_offline" / "__init__.py"
        if init_py.is_file():
            for line in init_py.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.strip().startswith("__version__"):
                    parts = line.split("=", 1)[1].strip().strip("\"'")
                    if parts:
                        new_ver = parts
                    break

        meta = load_install_meta(app_root)
        meta.update(
            {
                "repo": repo,
                "branch": GITHUB_BRANCH,
                "channel": channel,
                "version": new_ver,
                "commit_sha": remote_commit or meta.get("commit_sha", ""),
                "updated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            }
        )
        save_install_meta(meta, app_root=app_root)
        say(f"Updated {files_updated} file(s) (v{new_ver}, {remote_commit[:7] if remote_commit else 'local'}).")
        return {
            "ok": True,
            "version": new_ver,
            "commit_sha": meta["commit_sha"],
            "files_updated": files_updated,
            "files_removed": files_removed,
            "seeded": seeded,
            "launcher": launcher_status,
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        shutil.rmtree(backup_dir, ignore_errors=True)
        try:
            if staging_parent.exists() and not any(staging_parent.iterdir()):
                staging_parent.rmdir()
        except OSError:
            pass


def perform_update(
    app_root: Path = DEFAULT_APP_ROOT,
    repo: Optional[str] = None,
    channel: Optional[str] = None,
    force: bool = False,
    progress: Optional[Callable[[str], None]] = None,
) -> dict[str, Any]:
    """Check GitHub and download+apply an update if newer (or when `force=True`)."""
    say = progress or (lambda _m: None)
    if (app_root / ".git").exists() and not force:
        return {
            "ok": True,
            "updated": False,
            "skipped_git_repo": True,
            "message": "Developer git checkout detected (.git present). Use `git pull` or pass --force.",
        }

    check = check_for_updates(app_root=app_root, repo=repo, channel=channel)
    if not check.ok:
        return {"ok": False, "updated": False, "error": check.error, "check": check.to_dict()}
    if not check.update_available and not force:
        return {
            "ok": True,
            "updated": False,
            "message": f"Already up to date (v{check.local_version}, {check.local_commit[:7] or 'latest'}).",
            "check": check.to_dict(),
        }
    if not check.download_url:
        return {"ok": False, "updated": False, "error": "No download URL returned by GitHub API."}

    say(f"Downloading update from {check.repo} ({check.remote_commit[:7]}) ...")
    try:
        zip_bytes = _http_download_bytes(check.download_url, timeout=45.0)
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as exc:
        return {"ok": False, "updated": False, "error": f"Download failed: {exc}", "check": check.to_dict()}

    res = apply_zip_update(
        zip_bytes,
        app_root=app_root,
        remote_version=check.remote_version,
        remote_commit=check.remote_commit,
        repo=check.repo,
        channel=check.channel,
        progress=say,
    )
    res["updated"] = bool(res.get("ok"))
    res["check"] = check.to_dict()
    return res

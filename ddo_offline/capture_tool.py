"""DDO Capture Tool: record a play session, decode it, scrub personal data, upload it for review.

Run it from the Start Menu ("Record DDO Capture"), the launcher menu, or:
    python -m ddo_offline capture            (interactive)
    python -m ddo_offline capture --offline  (record a session on the local server)
    python -m ddo_offline capture --live     (record the official game; needs admin, uses Windows pktmon)
    python -m ddo_offline capture --decode FILE   (decode an existing .pcapng / .jsonl, then upload)

Each session becomes a folder `captures/sessions/<date>_<label>/` with:
    README.md                 what was tested, notes/markers with timestamps, zones, packet counts
    packets.partNN.jsonl.gz   every packet decoded and split into sub-objects (see capture_decode.py)
and is uploaded to a *private* GitHub repo (default `<your-user>/ddo-captures`) so any AI or person
you give access can review it. Account names, subscription names and login tickets are scrubbed.
"""

from __future__ import annotations

import base64
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Optional
from uuid import uuid4

from .capture_decode import DecodeStats, EntityNamer, Scrubber, decode_capture, load_codebooks, load_string_tokens, write_records
from .capture_quality import (
    HOTKEY_LABEL,
    Coverage,
    LIVE_LOGIN_PORTS,
    HotkeyMarker,
    StatusTitle,
    client_log_highlights,
    copy_client_log,
    LineCounter,
    identify_zones,
    loss_advice,
    measure_loss,
)
from .config import OfflineConfig, default_db_path
from .research import content_version, export_files, session_manifest, write_json
from .updater import load_install_meta

APP_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_REPO_NAME = "ddo-captures"
TOKEN_FILE = Path(os.environ.get("APPDATA") or Path.home() / ".config") / "ddo-offline" / "github_token"
USER_AGENT = "ddo-offline-capture"

ZONE_PORT_NAMES = {
    # Server ports seen in the official game (ddo_korthos.pcapng); purely informational.
    9045: "The Grotto (dungeon)", 9025: "Shipwreck Shore", 9065: "Korthos Village / Heyton's Rest",
    9015: "Stormreach Harbor", 9054: "Marketplace", 9041: "Storehouse's Secret", 9043: "Leaky Dinghy",
    9000: "World (login)", 9001: "Zone (offline server)", 2900: "Chat",
}


# --------------------------------------------------------------------------- recording


class NoteTaker:
    """Collects notes typed in the console while recording, with timestamps from the start."""

    def __init__(self) -> None:
        self.t0 = time.time()
        self.notes: list[tuple[float, str]] = []
        self.marks: list[float] = []  # Ctrl+Alt+N presses (described after recording)
        self.stop = threading.Event()
        self._hotkey: Optional[HotkeyMarker] = None
        self._status: Optional[StatusTitle] = None

    def start_helpers(self, packets: Callable[[], Optional[int]] = lambda: None) -> None:
        """Hotkey markers + recording status in the window title (Windows)."""
        self._hotkey = HotkeyMarker(self.t0, self.marks.append)
        if self._hotkey.start():
            print(f"Press {HOTKEY_LABEL} in the game to drop a marker (you'll hear a beep); describe them afterwards.")
        self._status = StatusTitle(self.t0, packets, lambda: len(self.notes) + len(self.marks))
        self._status.start()

    def stop_helpers(self) -> None:
        if self._hotkey:
            self._hotkey.stop()
        if self._status:
            self._status.stop()

    def describe_marks(self, ask: Callable[[str], str] = input) -> None:
        """Ask what each hotkey marker was about; unanswered ones are kept as plain markers."""
        if not self.marks:
            return
        print(f"\nYou dropped {len(self.marks)} marker(s). Describe each (Enter to keep it as just a marker):")
        for i, t in enumerate(self.marks, 1):
            try:
                text = ask(f"  marker {i} at {int(t) // 60}:{int(t) % 60:02d} - what happened? ").strip()
            except (EOFError, KeyboardInterrupt):
                text = ""
            self.notes.append((t, text or f"marker {i} ({HOTKEY_LABEL})"))
        self.marks.clear()

    def run(self, prompt: str = "") -> None:
        while not self.stop.is_set():
            try:
                line = input(prompt)
            except (EOFError, KeyboardInterrupt):
                self.stop.set()
                return
            text = line.strip()
            if text.lower() in ("q", "quit", "stop", "done"):
                self.stop.set()
                return
            if text:
                self.notes.append((time.time() - self.t0, text))
                print(f"   noted at {time.time() - self.t0:6.1f}s: {text}")


def _is_windows_admin() -> bool:
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())  # type: ignore[attr-defined]
    except Exception:
        return False


def _relaunch_as_admin(args: list[str]) -> bool:
    try:
        import ctypes

        params = subprocess.list2cmdline(["-m", "ddo_offline", *args])
        rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, params, str(APP_ROOT), 1)  # type: ignore[attr-defined]
        return int(rc) > 32
    except Exception:
        return False


def _game_running() -> bool:
    try:
        out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, timeout=10).stdout.lower()
    except Exception:
        return False
    return "dndclient" in out


def record_offline(cfg: OfflineConfig, start_zone: str, notes: NoteTaker) -> Optional[Path]:
    """Start the offline server + game with packet logging, wait for the game to close."""
    cap_dir = cfg.resolve_path(cfg.capture_dir)
    cap_dir.mkdir(parents=True, exist_ok=True)
    before = {p.name for p in cap_dir.glob("ddo_udp_*.jsonl")}
    cmd = [sys.executable, "-m", "ddo_offline", "play", "--no-update", "--capture", "--hidden", "--start-zone", start_zone]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # server output goes to logs/play.log (bundled with the session)
    print("\nStarting DDO Offline with packet capture ...")
    proc = subprocess.Popen(cmd, cwd=str(APP_ROOT), creationflags=flags)

    counter = LineCounter()

    def _packets() -> Optional[int]:
        new = [p for p in cap_dir.glob("ddo_udp_*.jsonl") if p.name not in before]
        return counter(max(new, key=lambda p: p.stat().st_mtime) if new else None)

    notes.start_helpers(_packets)
    print("Play normally. Type a note here and press Enter at any moment to timestamp it")
    print("(e.g. 'about to jump', 'fell through floor', 'Cellimas dialogue wrong'). Type 'q' to stop early.\n")
    t = threading.Thread(target=notes.run, args=("note> ",), daemon=True)
    t.start()
    try:
        while proc.poll() is None and not notes.stop.is_set():
            time.sleep(0.5)
    except KeyboardInterrupt:  # Ctrl+C stops the recording; the session is still decoded
        print("\nStopping the recording.")
    if proc.poll() is None:
        proc.terminate()
    notes.stop.set()
    notes.stop_helpers()
    notes.describe_marks()
    new = sorted((p for p in cap_dir.glob("ddo_udp_*.jsonl") if p.name not in before), key=lambda p: p.stat().st_mtime)
    return new[-1] if new else None


def _pktmon(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["pktmon", *args], capture_output=True, text=True, check=check)


def record_live(out_dir: Path, notes: NoteTaker, launch_official: Optional[Path] = None) -> Optional[Path]:
    """Record the official game with Windows' built-in packet monitor (pktmon, Windows 10 2004+).

    Captures UDP only, then converts to .pcapng. Turbine ports are filtered out later when decoding.
    Falls back to Wireshark's dumpcap if pktmon is unavailable.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    etl = out_dir / f"live_{stamp}.etl"
    pcapng = out_dir / f"live_{stamp}.pcapng"
    dumpcap = shutil.which("dumpcap") or (r"C:\Program Files\Wireshark\dumpcap.exe" if Path(r"C:\Program Files\Wireshark\dumpcap.exe").exists() else None)
    use_pktmon = shutil.which("pktmon") is not None
    if not use_pktmon and not dumpcap:
        print("Neither pktmon (Windows 10 2004+) nor Wireshark's dumpcap was found; can't record the live game.")
        return None

    proc = None
    if use_pktmon:
        _pktmon("stop", check=False)
        _pktmon("filter", "remove", check=False)
        _pktmon("filter", "add", "DDO-UDP", "-t", "UDP")
        _pktmon("start", "--capture", "--comp", "nics", "--pkt-size", "0", "--file-name", str(etl))
    else:
        proc = subprocess.Popen([dumpcap, "-q", "-f", "udp portrange 9000-9100 or udp portrange 2900-2910", "-w", str(pcapng)])

    try:
        if launch_official and launch_official.exists():
            print(f"Starting the official launcher: {launch_official}")
            subprocess.Popen([str(launch_official)], cwd=str(launch_official.parent))
        notes.start_helpers()
        print("Recording. Log in and play. Type a note and press Enter to timestamp it; type 'q' when done.")
        print("Tip: a wired (Ethernet) connection records far more reliably than Wi-Fi.")
        print("(Recording also stops a few seconds after the game closes.)\n")
        t = threading.Thread(target=notes.run, args=("note> ",), daemon=True)
        t.start()
        seen_game = False
        try:
            while not notes.stop.is_set():
                time.sleep(2.0)
                running = _game_running()
                seen_game = seen_game or running
                if seen_game and not running:
                    print("Game closed; stopping the recording.")
                    break
        except KeyboardInterrupt:  # Ctrl+C stops the recording; the session is still decoded
            print("\nStopping the recording.")
    finally:
        notes.stop.set()
        notes.stop_helpers()
        if use_pktmon:
            _pktmon("stop", check=False)
            _pktmon("filter", "remove", check=False)
            # Windows 11 renamed `etl2pcap` to `pcapng`; try both.
            conv = _pktmon("etl2pcap", str(etl), "--out", str(pcapng), check=False)
            if not pcapng.exists():
                conv = _pktmon("pcapng", str(etl), "-o", str(pcapng), check=False)
            if not pcapng.exists():
                # Keep the .etl so nothing is lost; it can be converted by hand with pktmon.
                print("Could not convert the pktmon recording:", (conv.stdout or conv.stderr).strip())
                print(f"The raw recording is kept in {etl}")
            else:
                try:
                    etl.unlink()
                except OSError:
                    pass
        elif proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
    notes.describe_marks()
    return pcapng if pcapng.exists() else None


# --------------------------------------------------------------------------- session summary


def summarize(
    label: str,
    source: Path,
    stats: DecodeStats,
    records: list[dict[str, Any]],
    description: str,
    loss: Optional[dict[str, Any]] = None,
    zones: Optional[list[dict[str, Any]]] = None,
    log_lines: Optional[list[str]] = None,
) -> str:
    rooms: dict[str, set] = {}
    for r in records:
        for ph in r.get("physics", []) or []:
            if ph.get("room") is not None:
                rooms.setdefault(str(r["port"]), set()).add(ph["room"])
    texts: list[str] = []
    for r in records:
        for s in r.get("texts", []) or []:
            if len(s) >= 6 and s not in texts:
                texts.append(s)
    duration = records[-1]["t"] if records else 0
    lines = [
        f"# DDO capture: {label}",
        "",
        f"- **What was tested:** {description or '(not given)'}",
        f"- **Source:** `{source.name}` ({'live official game' if source.suffix != '.jsonl' else 'DDO Offline server'})",
        f"- **Recorded:** {datetime.datetime.now().strftime('%Y-%m-%d %H:%M')} local, {duration/60:.1f} minutes",
        f"- **Packets:** {stats.datagrams:,} ({stats.decoded:,} decoded, {stats.split_errors:,} not split into messages; framing {stats.by_framing})",
    ]
    if loss is not None:
        lines.append(
            f"- **Capture loss:** {loss['missing']:,} of {loss['expected']:,} zone packets missing ({loss['pct']:.1f}%)"
        )
    if zones:
        lines.append("- **Zones / quests:** " + ", ".join(
            f"{z['name']} ({z['t0'] / 60:.0f}-{z['t1'] / 60:.0f} min)" for z in zones
        ))
    lines += [
        "",
        "## Notes and markers (seconds from start)",
        "",
    ]
    lines += [f"- `{m['t']:8.1f}s` {m['marker']}" for m in sorted(stats.markers, key=lambda m: m["t"])] or ["- (none)"]
    lines += ["", "## Server ports (zones) in this session", "", "| Port | Zone | Packets | Dungeon rooms seen |", "|---|---|---|---|"]
    # Live servers hand out zone ports per session, so name each port from what was seen on it.
    port_names: dict[Any, list[str]] = {}
    for z in zones or []:
        port_names.setdefault(z.get("port"), []).append(z["name"])
    for port, n in sorted(stats.zones.items(), key=lambda kv: -kv[1]):
        pname = ", ".join(port_names.get(port, [])) or (ZONE_PORT_NAMES.get(port, "") if port in (2900, 9001) or source.suffix == ".jsonl" else "")
        lines.append(f"| {port} | {pname} | {n:,} | {', '.join(str(x) for x in sorted(rooms.get(str(port), [])))} |")
    if log_lines:
        lines += ["", "## Game client log: errors (full log in `client_log.txt`)", ""] + [f"- `{x}`" for x in log_lines]
    lines += ["", "## Readable text seen (first 40)", ""] + [f"- {t}" for t in texts[:40]]
    lines += [
        "",
        "## File format",
        "",
        "`packets.partNN.jsonl.gz`: one JSON object per UDP datagram, sorted by time:",
        "",
        "- `t` seconds from start, `dir` `C->S` (client to server) or `S->C`, `port` server port, `ch` world/zone/chat",
        "- `framing` how it was sent (`huffman` = compressed, decoded here), `act`/`seq`/`ack` Turbine header fields;"
        " `flags` names the `act` bits (Asheron's Call 2 packet flags, e.g. PAK, FRAGMENTS, TIME_SYNC)",
        "- `hex` the whole decompressed packet; `pieces` the body split into `[header_hex, data_hex]` sub-objects",
        "- `physics` decoded server position replies (`room` = dungeon room; `vel_flags` bits 2/4 = vx/vy, 0x40 = vz;"
        " `airborne`/`vz` while jumping or falling; `pos_extra` = raw bytes between the position flags and x)",
        "- `move` decoded client movement frames (`move`/`yaw` per-tick ring buffer; `act`/`extra` not yet understood)",
        "- `texts` readable strings; `raw` for packets that could not be decoded (session setup, chat)",
        "",
        "Personal data (account, subscription, login tickets, Windows user name) is replaced with `X`.",
    ]
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- GitHub upload


class GitHubUploader:
    """Publish a complete session to a private GitHub repository."""

    def __init__(self, token: str, opener: Callable[..., Any] = urllib.request.urlopen) -> None:
        self.token = token.strip()
        self._open = opener

    def _req(self, method: str, url: str, body: Optional[dict] = None) -> tuple[int, Any]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            url if url.startswith("http") else "https://api.github.com" + url,
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "User-Agent": USER_AGENT,
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        try:
            with self._open(req, timeout=300) as resp:
                raw = resp.read()
                return resp.status, (json.loads(raw) if raw else None)
        except urllib.error.HTTPError as exc:
            with exc:
                raw = exc.read()
            try:
                return exc.code, json.loads(raw) if raw else None
            except ValueError:
                return exc.code, None

    def whoami(self) -> str:
        code, data = self._req("GET", "/user")
        if code != 200 or not data:
            raise RuntimeError("GitHub didn't accept the token (check it has 'repo' / Contents read-write access).")
        return str(data["login"])

    def ensure_private_repo(self, owner: str, name: str) -> str:
        code, data = self._req("GET", f"/repos/{owner}/{name}")
        if code == 200:
            if not data.get("private", False):
                raise RuntimeError(f"{owner}/{name} is public; refusing to upload captures there.")
            return data["html_url"]
        code, data = self._req(
            "POST",
            "/user/repos",
            {
                "name": name,
                "private": True,
                "auto_init": True,
                "description": "Private DDO Offline packet captures for protocol review (scrubbed of personal data).",
            },
        )
        if code not in (200, 201):
            raise RuntimeError(f"Could not create private repo {owner}/{name} (HTTP {code}): {data}")
        self.put_file(owner, name, "README.md", REPO_README.encode("utf-8"), "Describe the capture repository")
        return data["html_url"]

    def put_file(self, owner: str, repo: str, path: str, content: bytes, message: str) -> None:
        url = f"/repos/{owner}/{repo}/contents/{path}"
        code, existing = self._req("GET", url)
        body: dict[str, Any] = {"message": message, "content": base64.b64encode(content).decode("ascii")}
        if code == 200 and isinstance(existing, dict) and existing.get("sha"):
            body["sha"] = existing["sha"]
        code, data = self._req("PUT", url, body)
        if code not in (200, 201):
            raise RuntimeError(f"Upload of {path} failed (HTTP {code}): {data}")

    def upload_session(
        self,
        owner: str,
        repo: str,
        session_dir: Path,
        progress: Callable[[str], None] = print,
        extra_files: Optional[dict[str, bytes]] = None,
    ) -> str:
        base = f"sessions/{session_dir.name}"
        files = export_files(session_dir)
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", session_dir.name):
            raise ValueError("Session folder names must use letters, numbers, underscores, dots or hyphens.")
        prefix = f"/repos/{owner}/{repo}"

        def request(method: str, suffix: str, body: Optional[dict] = None, status: int = 200) -> dict:
            code, data = self._req(method, prefix + suffix, body)
            if code != status or not isinstance(data, dict):
                raise RuntimeError(f"GitHub {method} {suffix} failed (HTTP {code}).")
            return data

        config = request("GET", "")
        if config.get("private") is not True:
            raise RuntimeError(f"{owner}/{repo} is public; refusing to upload captures there.")
        branch = urllib.parse.quote(config["default_branch"], safe="/")
        entries = []
        for f in files:
            progress(f"  uploading {f.name} ({f.stat().st_size / 1e6:.1f} MB) ...")
            content = base64.b64encode(f.read_bytes()).decode("ascii")
            blob = request("POST", "/git/blobs", {"content": content, "encoding": "base64"}, status=201)
            entries.append({"path": f"{base}/{f.name}", "mode": "100644", "type": "blob", "sha": blob["sha"]})
        for rel_path, raw_bytes in (extra_files or {}).items():
            content = base64.b64encode(raw_bytes).decode("ascii")
            blob = request("POST", "/git/blobs", {"content": content, "encoding": "base64"}, status=201)
            entries.append({"path": rel_path, "mode": "100644", "type": "blob", "sha": blob["sha"]})
        for _ in range(3):
            tip = request("GET", f"/git/ref/heads/{branch}")["object"]["sha"]
            parent_tree = request("GET", f"/git/commits/{tip}")["tree"]["sha"]
            tree = request("POST", "/git/trees", {"base_tree": parent_tree, "tree": entries}, status=201)["sha"]
            if tree == parent_tree:
                return f"https://github.com/{owner}/{repo}/tree/{tip}/{base}"
            commit = request("POST", "/git/commits", {
                "message": f"Add capture {session_dir.name}", "parents": [tip], "tree": tree,
            }, status=201)["sha"]
            code, _data = self._req("PATCH", f"{prefix}/git/refs/heads/{branch}", {"sha": commit, "force": False})
            if code == 200:
                return f"https://github.com/{owner}/{repo}/tree/{commit}/{base}"
            if code not in (409, 422):
                raise RuntimeError(f"Could not publish capture (HTTP {code}).")
        raise RuntimeError("The capture branch moved during upload. Retry publishing the saved session.")


REPO_README = """# DDO captures

Packet captures of Dungeons & Dragons Online sessions, recorded with the DDO Offline capture tool
(`python -m ddo_offline capture`) for reviewing and improving the
[DDO Offline](https://github.com/ajtchess-code/ddo-offline) server.

Each folder in `sessions/` is one recording:

- `README.md`: what was being tested, timestamped notes, zones visited, packet counts
- `packets.partNN.jsonl.gz`: every packet, already decompressed and split into sub-objects,
  with decoded physics replies, movement frames and readable text. The format is described at the
  bottom of each session README.

Captures from the official game show how the real servers behave; captures from DDO Offline show
what the offline server does. Comparing the two for the same action is the fastest way to find
what's broken or missing. Personal data (account, subscription, login tickets) has been scrubbed.
"""


def _find_token() -> Optional[str]:
    for env in ("DDO_CAPTURES_TOKEN", "GITHUB_TOKEN", "GH_TOKEN"):
        if os.environ.get(env):
            return os.environ[env]
    if shutil.which("gh"):
        try:
            out = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, timeout=15)
            if out.returncode == 0 and out.stdout.strip():
                return out.stdout.strip()
        except Exception:
            pass
    if TOKEN_FILE.exists():
        tok = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if tok:
            return tok
    return None


def _ask_for_token() -> Optional[str]:
    import getpass

    print("\nTo upload, the tool needs a GitHub token (asked once, saved only on this PC):")
    print("  1. Open https://github.com/settings/personal-access-tokens/new")
    print("  2. Name it 'DDO captures', Repository access: All repositories (so it can create the private repo)")
    print("  3. Permissions -> Repository -> Administration: Read and write, Contents: Read and write")
    print("  4. Generate, copy, and paste it below (it won't be shown).")
    tok = getpass.getpass("GitHub token (Enter to skip upload): ").strip()
    if not tok:
        return None
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    TOKEN_FILE.write_text(tok, encoding="utf-8")
    try:
        os.chmod(TOKEN_FILE, 0o600)
    except OSError:
        pass
    return tok


# --------------------------------------------------------------------------- main flow


def _slug(text: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "-", text.strip().lower()).strip("-")
    return (s or "session")[:40]


def _build_updated_tasks_blob(
    up: GitHubUploader,
    owner: str,
    repo: str,
    task_id: str,
    session_name: str,
) -> Optional[bytes]:
    """Fetch `tasks/capture_tasks.json` from `owner/repo` (or bundled default), mark `task_id` done, and return JSON bytes."""
    from dataclasses import asdict

    from .capture_tasks import REMOTE_TASKS_PATH, load_tasks_file, mark_task_done

    code, data = up._req("GET", f"/repos/{owner}/{repo}/contents/{REMOTE_TASKS_PATH}")
    tasks = None
    if code == 200 and isinstance(data, dict) and data.get("content"):
        try:
            raw = json.loads(base64.b64decode(data["content"]).decode("utf-8"))
            from .capture_tasks import CaptureTask

            items = raw.get("tasks", raw) if isinstance(raw, dict) else raw
            tasks = [CaptureTask(**item) for item in items]
        except Exception:
            tasks = None
    if tasks is None:
        tasks = load_tasks_file()
    if mark_task_done(tasks, task_id, session_name) is None:
        return None
    payload = {
        "schema_version": 1,
        "updated_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "target_repo": f"{owner}/{repo}",
        "tasks": [asdict(t) for t in tasks],
    }
    return (json.dumps(payload, indent=2) + "\n").encode("utf-8")


def process_and_upload(
    source: Path,
    cfg: OfflineConfig,
    label: str,
    description: str,
    notes: Optional[NoteTaker] = None,
    upload: bool = True,
    repo_name: str = DEFAULT_REPO_NAME,
    *,
    task_id: str = "",
    task_category: str = "",
    auto_upload: bool = False,
) -> Optional[Path]:
    install = cfg.find_ddo_install()
    print("\nDecoding the capture (loading Huffman codebooks from your DDO install) ...")
    c2s, s2c = load_codebooks(install)
    if c2s is None or s2c is None:
        print("  Couldn't load codebooks from client_general.dat; compressed packets will stay undecoded.")
    scrub = Scrubber()
    scrub.add(cfg.account_name, cfg.subscription_name, os.environ.get("USERNAME"), os.environ.get("USER"))
    tokens = load_string_tokens(default_db_path())
    if tokens:
        print(f"  Resolving {len(tokens):,} game strings (quest text, dialogue, objectives) from your database")
    namer = EntityNamer(install, tokens)
    try:
        records, stats = decode_capture(
            source, c2s, s2c, scrub, extra_markers=(notes.notes if notes else []), tokens=tokens, namer=namer
        )
    finally:
        namer.close()
    print(f"  {stats.datagrams:,} packets, {stats.decoded:,} decoded; {len(stats.markers)} notes/markers")
    if stats.datagrams == 0:
        print(
            "\nNo DDO packets were found in this capture, so nothing was saved or uploaded.\n"
            "If the game was running while recording, please report this (the file format may not be supported):\n"
            f"  {source}"
        )
        return None

    live = source.suffix.lower() != ".jsonl"
    loss = measure_loss(records, exclude_ports=LIVE_LOGIN_PORTS if live else ())
    print("  " + loss_advice(loss, live))
    zones = identify_zones(records)
    if zones:
        print("  Zones/quests recorded: " + ", ".join(z["name"] for z in zones))

    label = scrub.scrub_text(label)
    description = scrub.scrub_text(description)
    stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H%M%S")
    session_dir = cfg.resolve_path(cfg.capture_dir) / "sessions" / f"{stamp}_{_slug(label)[:64]}_{uuid4().hex[:8]}"
    session_dir.mkdir(parents=True)
    write_records(records, session_dir)
    since = notes.t0 - 60 if notes else (source.stat().st_mtime - 6 * 3600)
    log_path = copy_client_log(install, since, session_dir, scrub.scrub_text)
    play_log = APP_ROOT / "logs" / "play.log"
    if not live and play_log.is_file() and play_log.stat().st_mtime >= since:
        (session_dir / "server_log.txt").write_text(
            scrub.scrub_text(play_log.read_text(encoding="utf-8", errors="replace")[-4_000_000:]), encoding="utf-8"
        )
        print("  Included the offline server's log")
    log_lines = client_log_highlights(log_path)
    if log_path:
        print(f"  Included the game's own log ({len(log_lines)} kinds of client errors/warnings)")
    (session_dir / "README.md").write_text(
        scrub.scrub_text(summarize(label, source, stats, records, description, loss=loss, zones=zones, log_lines=log_lines)),
        encoding="utf-8",
    )
    world_revision = None
    if not live:
        try:
            world_revision = content_version(APP_ROOT / "data")["revision"]
        except (OSError, ValueError):
            pass
    manifest = session_manifest(
        session_dir, records, stats.markers, zones, loss,
        mode="live" if live else "offline", install=install,
        stats={"packets": stats.datagrams, "decoded": stats.decoded, "split_errors": stats.split_errors},
        log_highlights=log_lines, revision=load_install_meta(APP_ROOT).get("commit_sha", ""),
        content_revision=world_revision,
    )
    if task_id:
        manifest["task_id"] = task_id
    if task_category:
        manifest["task_category"] = task_category
    write_json(session_dir / "manifest.json", manifest)
    print(f"  Saved: {session_dir}")
    print(f"[CAPTURE_HELPER] SAVED {session_dir}")
    cov = Coverage(cfg.resolve_path(cfg.capture_dir) / "coverage.json")
    if zones:
        cov.record([z["key"] for z in zones], live=live, session=session_dir.name)
    nxt = cov.next_up()
    if nxt:
        print(f"  Next on the recording checklist: {nxt[1]} - {nxt[2]}")

    if not upload:
        return session_dir
    print("Files included in the private GitHub export:")
    for path in export_files(session_dir):
        print(f"  {path.name} ({path.stat().st_size:,} bytes)")
    if not auto_upload:
        try:
            ans = input("Upload this session? [y/N] ").strip().lower()
        except EOFError:
            ans = ""
        if ans not in ("y", "yes"):
            print(f"Saved locally. Publish later with capture --upload \"{session_dir}\"")
            return session_dir
    token = _find_token() or (None if auto_upload else _ask_for_token())
    if not token:
        print("Upload skipped (no GitHub token configured). You can upload later with: python -m ddo_offline capture --upload", session_dir)
        return session_dir
    up = GitHubUploader(token)
    try:
        if "/" in repo_name:
            target_owner, target_repo = repo_name.split("/", 1)
            extra: dict[str, bytes] = {}
            if task_id:
                blob = _build_updated_tasks_blob(up, target_owner, target_repo, task_id, session_dir.name)
                if blob is not None:
                    extra["tasks/capture_tasks.json"] = blob
            print(f"Uploading to https://github.com/{target_owner}/{target_repo} (private) ...")
            try:
                url = up.upload_session(target_owner, target_repo, session_dir, extra_files=extra)
            except Exception as direct_exc:
                # Fallback to contributor's own private <user>/ddo-captures repo if they don't have push access
                me = up.whoami()
                if me.lower() == target_owner.lower():
                    raise
                print(f"  Direct upload to {target_owner}/{target_repo} unavailable ({direct_exc}); uploading to {me}/{target_repo} ...")
                up.ensure_private_repo(me, target_repo)
                url = up.upload_session(me, target_repo, session_dir, extra_files=extra)
        else:
            owner = up.whoami()
            repo_url = up.ensure_private_repo(owner, repo_name)
            extra = {}
            if task_id:
                blob = _build_updated_tasks_blob(up, owner, repo_name, task_id, session_dir.name)
                if blob is not None:
                    extra["tasks/capture_tasks.json"] = blob
            print(f"Uploading to {repo_url} (private) ...")
            url = up.upload_session(owner, repo_name, session_dir, extra_files=extra)
        print(f"\nDone! Share this link with whoever is reviewing:\n  {url}")
        print(f"[CAPTURE_HELPER] UPLOADED {url}")
    except Exception as exc:
        print(f"Upload failed: {exc}\nThe decoded capture is still saved in {session_dir}")
        print(f"[CAPTURE_HELPER] UPLOAD_ERROR {exc}")
    return session_dir


def main(args: Any, cfg: OfflineConfig) -> int:
    mode = "checklist" if args.checklist else "live" if args.live else "offline" if args.offline else "decode" if args.decode else "upload" if args.upload else ""
    if not mode:
        print("DDO Capture Tool\n")
        print("  1) Record a session on DDO Offline (your local server)")
        print("  2) Record the official live game (for comparison; needs admin)")
        print("  3) Decode + upload an existing capture file")
        print("  4) Upload an already-decoded session folder")
        print("  5) What should I record next?")
        choice = input("\nChoose 1-5: ").strip()
        mode = {"1": "offline", "2": "live", "3": "decode", "4": "upload", "5": "checklist"}.get(choice, "")
        if not mode:
            return 1

    if mode == "checklist" or getattr(args, "checklist", False):
        cov = Coverage(cfg.resolve_path(cfg.capture_dir) / "coverage.json")
        print("\nRecording checklist ([x] = done; scripted quests need an OFFLINE run, the rest a LIVE one):\n")
        print("\n".join(cov.checklist_lines()))
        nxt = cov.next_up()
        if nxt:
            print(f"\nNext: {nxt[1]} - {nxt[2]}")
        if args.pause:
            try:
                input("\nPress Enter to close this window.")
            except EOFError:
                pass
        return 0

    if mode == "upload":
        folder = Path(args.upload or input("Session folder: ").strip().strip('"'))
        try:
            files = export_files(folder)
        except (OSError, ValueError) as exc:
            print(f"Cannot publish capture: {exc}", file=sys.stderr)
            return 1
        if not args.upload:
            print("Files included: " + ", ".join(path.name for path in files))
            if input("Upload this session? [y/N] ").strip().lower() not in ("y", "yes"):
                return 0
        token = _find_token() or _ask_for_token()
        if not token:
            return 1
        up = GitHubUploader(token)
        try:
            owner = up.whoami()
            up.ensure_private_repo(owner, args.repo)
            print(up.upload_session(owner, args.repo, folder))
        except Exception as exc:
            print(f"Upload failed: {exc}")
            return 1
        return 0

    if mode == "live" and os.name == "nt" and not _is_windows_admin():
        print("Recording the live game needs administrator rights; asking Windows to restart this tool as admin ...")
        command = ["capture", "--live", "--pause", "--repo", args.repo]
        if args.config:
            command[:0] = ["--config", str(Path(args.config).resolve())]
        if args.no_upload:
            command.append("--no-upload")
        for name in ("label", "description"):
            value = getattr(args, name)
            if value:
                command.extend([f"--{name}", value])
        if _relaunch_as_admin(command):
            return 0
        print("Couldn't get admin rights. Right-click 'Record DDO Capture' and choose 'Run as administrator'.")
        return 1

    label = args.label or input("Short name for this session (e.g. 'grotto jump test'): ").strip() or mode
    description = args.description or input("What are you testing or what went wrong? ").strip()
    task_id = getattr(args, "task", "") or ""
    task_category = getattr(args, "task_category", "") or ""
    auto_upload = bool(getattr(args, "auto_upload", False))
    markers_file = getattr(args, "markers_file", None)
    notes = NoteTaker()
    if markers_file and Path(markers_file).is_file():
        try:
            mdata = json.loads(Path(markers_file).read_text(encoding="utf-8"))
            for item in mdata:
                if isinstance(item, dict) and "t" in item and "text" in item:
                    notes.notes.append((float(item["t"]), str(item["text"])))
        except Exception:
            pass

    if mode == "decode":
        source = Path(args.decode or input("Capture file (.pcapng / .jsonl): ").strip().strip('"'))
    elif mode == "offline":
        source = record_offline(cfg, args.start_zone, notes)
    else:
        install = cfg.find_ddo_install()
        official = (install / "DNDLauncher.exe") if install else None
        source = record_live(cfg.resolve_path(cfg.capture_dir), notes, launch_official=official)
    if not source or not Path(source).exists():
        print("No capture was recorded.")
        return 1
    process_and_upload(
        Path(source), cfg, label, description,
        notes if (mode != "decode" or notes.notes) else None,
        upload=not args.no_upload, repo_name=args.repo,
        task_id=task_id, task_category=task_category, auto_upload=auto_upload,
    )
    if args.pause:  # the elevated (admin) window would otherwise close before the link can be read
        print("\nPress Enter to close this window.")
        try:
            input()
        except EOFError:
            pass
    return 0

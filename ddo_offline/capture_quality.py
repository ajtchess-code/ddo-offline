"""Capture quality and convenience helpers for the capture tool.

* `measure_loss`      how many server packets never made it into the recording (sequence gaps)
* `identify_zones`    which zones/quests a recording covers, from the game's own area/quest text
* `Coverage`          remembers what has been recorded (live / offline) and what still needs recording
* `HotkeyMarker`      Ctrl+Alt+N drops a timestamped marker without leaving the game (Windows)
* `StatusTitle`       shows recording time / packets / markers in the console window's title bar
* `copy_client_log`   bundles the game client's own log (dndclient64.log), scrubbed
"""

from __future__ import annotations

import datetime
import json
import os
import re
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Optional

# Above this share of missing server packets the recording is incomplete enough to matter (missing
# monster creations, broken dialogue). Wi-Fi captures typically lose 3-8%; wired Ethernet ~0%.
LOSS_WARN_PCT = 1.0

# Area/quest names used to recognise what a recording covers -> stable key. Quests that happen in a
# public area are recognised by a distinctive objective first.
AREA_NAMES = {
    "The Grotto": "the_grotto",
    "Shipwreck Shore": "shipwreck_shore",
    "Korthos Village": "korthos_village",
    "Heyton's Rest": "heyton_s_rest",
    "The Storehouse's Secret": "the_storehouse_s_secret",
    "The Cannith Crystal": "the_cannith_crystal",
    "Stopping the Sahuagin": "stopping_the_sahuagin",
    "The Wavecrest Tavern": "the_wavecrest_tavern",
    "Cannith Manufactury": "redemption",
    "Abandoned Cannith Manufactury": "redemption",
    "Korthos Island": "korthos_island",
    "Misery's Peak": "misery_s_peak",
    "Necromancer's Doom": "necromancer_s_doom",
    "Sacrifices": "sacrifices",
    "The Leaky Dinghy": "the_leaky_dinghy",
    "The Harbor": "the_harbor",
    "The Marketplace": "the_marketplace",
    "House Cannith": "house_cannith_enclave",
    "House Deneith": "house_deneith_enclave",
    "House Jorasco": "house_jorasco_enclave",
    "House Kundarak": "house_kundarak_enclave",
    "House Phiarlan": "house_phiarlan_enclave",
    "The Gatekeepers' Grove": "the_gatekeepers_grove",
    "Hall of Heroes": "hall_of_heroes_eberron",
}
AREA_HINTS = {
    "Protect the Wavecrest Tavern": ("The Collaborator", "the_collaborator"),
    "Defeat Jacoby Drexelhand": ("The Collaborator", "the_collaborator"),
}

# What to record, in a sensible order. `why` is shown to the player.
CHECKLIST: list[tuple[str, str, str]] = [
    ("the_grotto", "The Grotto", "test the scripted quest offline; compare with the live run"),
    ("korthos_village", "Korthos Village", "walk the whole village, use every door (fresh live data)"),
    ("heyton_s_rest", "Heyton's Rest", "scripted offline: play it through"),
    ("the_storehouse_s_secret", "The Storehouse's Secret", "scripted offline: play it through"),
    ("the_cannith_crystal", "The Cannith Crystal", "scripted offline: play it through"),
    ("the_collaborator", "The Collaborator", "scripted offline: play it through"),
    ("redemption", "Redemption", "record the Cannith Manufactury and Ursa's turn-in"),
    ("stopping_the_sahuagin", "Stopping the Sahuagin", "scripted offline: play it through"),
    ("misery_s_peak", "Misery's Peak", "not recorded live yet"),
    ("necromancer_s_doom", "Necromancer's Doom", "not recorded live yet"),
    ("sacrifices", "Sacrifices", "not recorded live yet"),
    ("the_harbor", "The Harbor", "older data: re-record live (removes other players' leftovers)"),
    ("the_marketplace", "The Marketplace", "older data: re-record live"),
    ("the_leaky_dinghy", "The Leaky Dinghy", "older data: re-record live"),
]


# --------------------------------------------------------------------------- loss


def _is_data_packet(r: dict) -> bool:
    act = r.get("act")
    if not act or r.get("seq") is None:
        return False
    try:
        return bool(bytes.fromhex(act)[3] & 0x04)
    except (ValueError, IndexError):
        return False


LIVE_LOGIN_PORTS = range(9000, 9010)  # official world/login servers (character select), not zone data


def measure_loss(records: list[dict], exclude_ports: Any = ()) -> dict[str, Any]:
    """Count server data packets missing from the recording, from gaps in each session's sequence.

    The server numbers every reliable packet; a recording that misses some shows holes. (Packets the
    client asked to be re-sent arrive again with the same number, so retransmits are not counted.)
    """
    per_session: dict[tuple, set[int]] = {}
    last: dict[Any, int] = {}
    session_no: Counter = Counter()
    for r in records:
        # Every reliable server packet (data, keepalive, ack) takes the next sequence number, and
        # unreliable ones repeat the current number, so gaps in the union are lost packets.
        if r.get("dir") != "S->C" or r.get("seq") is None or not r.get("act"):
            continue
        if r.get("ch") not in (None, "zone") or r.get("port") in exclude_ports:
            continue  # zone connections carry the world; login/chat traffic is partly in formats not decoded here
        port = r.get("port")
        seq = int(r["seq"])
        if seq == 0:
            continue  # session teardown/reset packets
        if port in last and seq < last[port] - 50:  # sequence restarted: new zone session on this port
            session_no[port] += 1
        last[port] = seq
        per_session.setdefault((port, session_no[port]), set()).add(seq)
    expected = missing = 0
    worst: list[tuple[float, Any]] = []
    for key, seqs in per_session.items():
        if len(seqs) < 2:
            continue
        span = max(seqs) - min(seqs) + 1
        expected += span
        miss = span - len(seqs)
        missing += miss
        worst.append((100.0 * miss / span, key[0]))
    pct = 100.0 * missing / expected if expected else 0.0
    worst.sort(reverse=True)
    return {"expected": expected, "missing": missing, "pct": round(pct, 2), "worst_ports": worst[:3]}


def loss_advice(loss: dict[str, Any], live: bool) -> str:
    pct = loss["pct"]
    if loss["expected"] == 0:
        return "Capture quality: no numbered server packets found."
    line = f"Capture quality: {loss['missing']:,} of {loss['expected']:,} zone packets missing ({pct:.1f}%)."
    if pct < LOSS_WARN_PCT:
        return line + " Excellent."
    worst = loss.get("worst_ports") or []
    if worst and worst[0][0] >= 10.0:
        line += f" Worst: server port {worst[0][1]} lost {worst[0][0]:.0f}% (usually the burst when entering a zone)."
    if live:
        return (
            line + " That's enough to lose monsters, NPCs or dialogue from the recording. Wi-Fi captures "
            "drop packets; recording over a wired Ethernet connection usually brings this close to 0%."
        )
    return line + " Unexpected for an offline recording; please mention it when reporting."


# --------------------------------------------------------------------------- zones


_CHAT_JOIN = re.compile(rb"(?:[\x20-\x7e]\x00){6,}")


def _zone_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower().replace("'", "")).strip("_")


def chat_zone_joins(records: list[dict]) -> list[tuple[float, str]]:
    """(time, zone name) for every `(Zone Name)+General` chat channel join (message 0x8141).

    The chat server joins the player to the zone's General channel within a fraction of a
    second of the new zone connection, so this names public zones exactly. Instances (quests)
    have no General channel.
    """
    out = []
    for r in records:
        if r.get("port") != 2900 or r.get("dir") != "S->C":
            continue
        try:
            raw = bytes.fromhex(r.get("hex") or r.get("raw") or "")
        except ValueError:
            continue
        if b"\x81\x41" not in raw:
            continue
        for m in _CHAT_JOIN.finditer(raw):
            s = m.group().decode("utf-16-le", errors="ignore")
            if s.startswith("(") and "+General" in s:
                name = s.split(")")[0][1:].strip()
                if name:
                    out.append((float(r["t"]), name))
    return out


def zone_connections(records: list[dict], gap: float = 20.0) -> list[tuple[float, float, Any]]:
    """(start, end, port) of each zone connection: a port's traffic, split at silences over `gap` s."""
    spans: list[list] = []
    current: dict[Any, list] = {}
    for r in records:
        if r.get("ch") != "zone":
            continue
        port, t = r.get("port"), float(r["t"])
        span = current.get(port)
        if span is None or t - span[1] > gap:
            span = [t, t, port]
            current[port] = span
            spans.append(span)
        span[1] = t
    return [tuple(s) for s in spans]


def identify_zones(records: list[dict]) -> list[dict[str, Any]]:
    """Zones/quests in the recording, in order, with start/end times.

    Public zones are named from the chat server's zone-channel joins; connections without one
    (quests, or captures without chat) fall back to the game's area/quest text (`strings`).
    """
    joins = chat_zone_joins(records)
    if joins:
        zones: dict[str, dict[str, Any]] = {}
        unnamed: list[tuple[float, float, Any]] = []
        last_on_port: dict[Any, str] = {}
        for t0, t1, port in zone_connections(records):
            near = [name for t, name in joins if abs(t - t0) <= 2.0]
            if not near and port in last_on_port:
                near = [last_on_port[port]]  # same connection after a quiet spell
            if not near:
                unnamed.append((t0, t1, port))
                continue
            last_on_port[port] = near[0]
            key = _zone_key(near[0])
            z = zones.setdefault(key, {"key": key, "name": near[0], "port": port, "t0": t0, "t1": t1})
            z["t1"] = max(z["t1"], t1)
        for t0, t1, port in unnamed:
            span = [r for r in records if r.get("port") == port and t0 <= float(r["t"]) <= t1]
            named = _identify_from_text(span)
            for z in named:
                zones.setdefault(z["key"], z)
            if not named:
                key = f"instance_{port}"
                zones.setdefault(key, {"key": key, "name": f"Unnamed instance (port {port})",
                                       "port": port, "t0": t0, "t1": t1})
        return sorted(zones.values(), key=lambda z: z["t0"])
    return _identify_from_text(records)


def _identify_from_text(records: list[dict]) -> list[dict[str, Any]]:
    """Zones named from area/quest text in decoded `strings` (the older method)."""
    found: list[dict[str, Any]] = []
    by_port: dict[Any, dict[str, Any]] = {}
    for r in records:
        if r.get("dir") != "S->C":
            continue
        strings = r.get("strings") or []
        hit = None
        for s in strings:
            if s in AREA_HINTS:
                hit = AREA_HINTS[s]
                break
        if hit is None:
            for s in strings:
                if s in AREA_NAMES:
                    hit = (s, AREA_NAMES[s])
                    break
        port = r.get("port")
        cur = by_port.get(port)
        if hit is not None:
            if cur is None or (cur["key"] != hit[1] and cur["key"] != "the_collaborator"):
                cur = {"key": hit[1], "name": hit[0], "port": port, "t0": r["t"], "t1": r["t"]}
                by_port[port] = cur
                found.append(cur)
            elif hit[1] == "the_collaborator" and cur["key"] != "the_collaborator":
                cur.update(key="the_collaborator", name="The Collaborator")
        if cur is not None:
            cur["t1"] = r["t"]
    # one entry per key, earliest first
    seen: dict[str, dict[str, Any]] = {}
    for z in found:
        if z["key"] not in seen:
            seen[z["key"]] = z
        else:
            seen[z["key"]]["t1"] = max(seen[z["key"]]["t1"], z["t1"])
    return sorted(seen.values(), key=lambda z: z["t0"])


class Coverage:
    """`captures/coverage.json`: which zones have been recorded live / offline, and when."""

    def __init__(self, path: Path) -> None:
        self.path = path
        try:
            self.data: dict[str, dict[str, str]] = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.data = {}

    def record(self, keys: list[str], live: bool, session: str) -> None:
        stamp = datetime.date.today().isoformat()
        for k in keys:
            self.data.setdefault(k, {})["live" if live else "offline"] = f"{stamp} ({session})"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, indent=1, sort_keys=True), encoding="utf-8")

    def checklist_lines(self) -> list[str]:
        lines = []
        for key, name, why in CHECKLIST:
            have = self.data.get(key, {})
            live, off = have.get("live"), have.get("offline")
            needs_offline = why.startswith(("scripted", "test"))
            done = (off if needs_offline else live)
            mark = "x" if done else " "
            status = f"done {done}" if done else why
            lines.append(f"  [{mark}] {name:28s} {status}")
        return lines

    def next_up(self) -> Optional[tuple[str, str, str]]:
        for key, name, why in CHECKLIST:
            have = self.data.get(key, {})
            if not (have.get("offline") if why.startswith(("scripted", "test")) else have.get("live")):
                return key, name, why
        return None


# --------------------------------------------------------------------------- hotkey + status


WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
MOD_ALT, MOD_CONTROL, MOD_NOREPEAT = 0x0001, 0x0002, 0x4000
VK_N = 0x4E
HOTKEY_LABEL = "Ctrl+Alt+N"


class HotkeyMarker:
    """Global Ctrl+Alt+N: drop a timestamped marker while the game has focus (Windows only).

    Calls `on_mark(seconds_since_start)` and beeps so you know it registered. Describe the marks
    after recording (the tool asks).
    """

    def __init__(self, t0: float, on_mark: Callable[[float], None]) -> None:
        self.t0 = t0
        self.on_mark = on_mark
        self.thread: Optional[threading.Thread] = None
        self.thread_id = 0
        self.ok = False

    def start(self) -> bool:
        if os.name != "nt":
            return False
        ready = threading.Event()
        self.thread = threading.Thread(target=self._loop, args=(ready,), daemon=True)
        self.thread.start()
        ready.wait(2.0)
        return self.ok

    def _loop(self, ready: threading.Event) -> None:
        try:
            import ctypes
            from ctypes import wintypes

            user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32  # type: ignore[attr-defined]
            self.thread_id = kernel32.GetCurrentThreadId()
            self.ok = bool(user32.RegisterHotKey(None, 1, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_N))
            ready.set()
            if not self.ok:
                return
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY:
                    self.on_mark(time.time() - self.t0)
                    try:
                        import winsound

                        winsound.MessageBeep(0x40)
                    except Exception:
                        pass
            user32.UnregisterHotKey(None, 1)
        except Exception:
            ready.set()

    def stop(self) -> None:
        if self.thread_id:
            try:
                import ctypes

                ctypes.windll.user32.PostThreadMessageW(self.thread_id, WM_QUIT, 0, 0)  # type: ignore[attr-defined]
            except Exception:
                pass


class StatusTitle:
    """Keeps the console title updated: `REC 12:34 | 18,532 packets | 3 markers`."""

    def __init__(self, t0: float, packets: Callable[[], Optional[int]], markers: Callable[[], int]) -> None:
        self.t0 = t0
        self.packets = packets
        self.markers = markers
        self.stop_evt = threading.Event()

    def text(self) -> str:
        el = int(time.time() - self.t0)
        parts = [f"REC {el // 60}:{el % 60:02d}"]
        n = self.packets()
        if n is not None:
            parts.append(f"{n:,} packets")
        parts.append(f"{self.markers()} markers ({HOTKEY_LABEL} to mark)")
        return " | ".join(parts)

    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self) -> None:
        while not self.stop_evt.wait(2.0):
            set_console_title(self.text())

    def stop(self) -> None:
        self.stop_evt.set()
        set_console_title("DDO Capture Tool")


def set_console_title(text: str) -> None:
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.kernel32.SetConsoleTitleW(text)  # type: ignore[attr-defined]
        except Exception:
            pass


class LineCounter:
    """Counts lines in a growing file, reading only what was appended since the last call."""

    def __init__(self) -> None:
        self.path: Optional[Path] = None
        self.offset = 0
        self.count = 0

    def __call__(self, path: Optional[Path]) -> int:
        if path is None:
            return self.count
        if path != self.path:
            self.path, self.offset, self.count = path, 0, 0
        try:
            with open(path, "rb") as fh:
                fh.seek(self.offset)
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    self.count += chunk.count(b"\n")
                    self.offset += len(chunk)
        except OSError:
            pass
        return self.count


# --------------------------------------------------------------------------- client log

CLIENT_LOGS = ("dndclient64.log", "dndclient.log")
CLIENT_LOG_MAX_BYTES = 4_000_000


def copy_client_log(install: Optional[Path], since: float, dest_dir: Path, scrub: Callable[[str], str]) -> Optional[Path]:
    """Copy the game's own log (written during this recording) into the session, scrubbed."""
    if install is None:
        return None
    for name in CLIENT_LOGS:
        src = Path(install) / name
        try:
            if not src.is_file() or src.stat().st_mtime < since:
                continue
            raw = src.read_bytes()
        except OSError:
            continue
        # Decide the encoding before trimming: the BOM is only at the start of the file, and a
        # UTF-16 log must be cut on a 2-byte boundary.
        enc = {b"\xff\xfe": "utf-16-le", b"\xfe\xff": "utf-16-be"}.get(raw[:2], "utf-8")
        body = raw[2:] if enc != "utf-8" else raw
        if len(body) > CLIENT_LOG_MAX_BYTES:
            body = body[-CLIENT_LOG_MAX_BYTES:]
            if enc != "utf-8" and len(body) % 2:
                body = body[1:]
        text = body.decode(enc, errors="replace")
        out = dest_dir / "client_log.txt"
        out.write_text(scrub(text), encoding="utf-8")
        return out
    return None


def client_log_highlights(path: Optional[Path], limit: int = 12) -> list[str]:
    """Error-ish lines from the client log (most useful when the offline server confused the client)."""
    if path is None or not path.is_file():
        return []
    counts: Counter = Counter()
    first: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        low = line.lower()
        if "error" in low or "attempting to set" in low or "failed" in low or "assert" in low:
            key = "".join("#" if c.isdigit() else c for c in line.split(":", 1)[-1].strip())[:90]
            counts[key] += 1
            first.setdefault(key, line.strip()[:160])
    return [f"{n}x {first[k]}" for k, n in counts.most_common(limit)]

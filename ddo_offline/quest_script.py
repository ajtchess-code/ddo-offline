"""Data-driven quest scripts recorded from live play (see tools/build_grotto_quest.py).

A script is a chain of *beats*. Each beat has a trigger (use an object, finish a conversation, walk
into an area, kill a group of monsters) and the server responses the live game sent for it: objective
updates, banners, dialogue windows, door/trap/chest state. Responses keep their original relative
timing (e.g. "Resting..." then "Rested." 12 s later).

Beats fire in order. An `optional` beat may be skipped: the next required beat still fires, and any
optional beats before it are then closed.

`QuestScriptRunner` is pure logic: its methods return entries `{"pieces": [[hdr_hex, data_hex], ...]}`
that the caller renumbers and packs (`build_npc_script_entry_packet`), plus XP to award.
"""

from __future__ import annotations

import gzip
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

DEFAULT_DATA_DIR = Path(__file__).resolve().parent.parent / "data"

ENCODED_NAME_LEN_BYTE = 1  # Turbine short string: 1-byte char count + UTF-16LE


def quest_script_path(zone_slug: str, data_dir: Path = DEFAULT_DATA_DIR) -> Path:
    return data_dir / "quests" / f"{zone_slug}.json.gz"


def load_quest_script(zone_slug: str, data_dir: Path = DEFAULT_DATA_DIR) -> Optional[dict[str, Any]]:
    path = quest_script_path(zone_slug, data_dir)
    if not path.exists():
        return None
    try:
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("beats") else None


def _fit_name(name: str, width: int) -> str:
    """Fit `name` into exactly `width` characters (pad with spaces / trim), keeping the message size."""
    return (name[:width]).ljust(width)


@dataclass
class QuestEvents:
    entries: list[dict] = field(default_factory=list)
    xp: int = 0
    completed: list[str] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.entries or self.xp or self.completed)


@dataclass
class QuestScriptRunner:
    script: dict[str, Any]
    char_name: str = ""
    gender_tag: str = "M"
    done: set[str] = field(default_factory=set)
    scheduled: list[tuple[float, dict]] = field(default_factory=list)
    conversation: Optional[str] = None  # beat id of the open conversation
    conv_step: int = 0
    killed: set[str] = field(default_factory=set)
    fired: set[str] = field(default_factory=set)

    # ------------------------------------------------------------------ helpers
    @property
    def beats(self) -> list[dict]:
        return self.script["beats"]

    def _conditions_met(self, beat: dict) -> bool:
        return (
            self.fired.issuperset(beat.get("requires", []))
            and self.fired.isdisjoint(beat.get("blocked_by", []))
        )

    def _eligible(self) -> list[dict]:
        """Beats that may fire now: the next required beat and any optional beats before it, plus
        `unordered` beats (e.g. taking chest loot) whose `after` beat is done."""
        out: list[dict] = []
        for b in self.beats:
            if b["id"] in self.done or b.get("unordered"):
                continue
            if self._conditions_met(b):
                out.append(b)
            if not b.get("optional"):
                break
        for b in self.beats:
            if (b.get("unordered") and b["id"] not in self.done
                    and (not b.get("after") or b["after"] in self.done) and self._conditions_met(b)):
                out.append(b)
        return out

    def _rename(self, pieces: list[list[str]]) -> list[list[str]]:
        live = str(self.script.get("live_player_name") or "")
        if not live or not self.char_name:
            return pieces
        old = bytes([len(live)]) + live.encode("utf-16-le")
        want = f"{self.char_name.strip()} [{self.gender_tag}]"
        if len(want) > len(live):
            want = self.char_name.strip()
        new = bytes([len(live)]) + _fit_name(want, len(live)).encode("utf-16-le")
        out = []
        for h, d in pieces:
            db = bytes.fromhex(d)
            if old in db:
                db = db.replace(old, new)
            out.append([h, db.hex()])
        return out

    def _schedule(self, now: float, groups: list[dict], events: QuestEvents) -> None:
        for g in groups:
            entry = {"kind": "data", "seq": 0, "pieces": self._rename(g["pieces"])}
            delay = float(g.get("delay", 0.0))
            if delay <= 0.05:
                events.entries.append(entry)
            else:
                self.scheduled.append((now + delay, entry))
        self.scheduled.sort(key=lambda x: x[0])

    def _fire(self, beat: dict, now: float, events: QuestEvents) -> None:
        # Close any optional beats that were skipped before this one (unordered beats stay open).
        if not beat.get("unordered"):
            for b in self.beats:
                if b is beat:
                    break
                if not b.get("unordered"):
                    self.done.add(b["id"])
        self.done.add(beat["id"])
        self.fired.add(beat["id"])
        self._schedule(now, beat.get("response", []), events)
        events.xp += int(beat.get("xp", 0))
        events.completed.append(beat["id"])

    # ------------------------------------------------------------------ triggers
    def on_use(self, iid_hex: str, now: float) -> QuestEvents:
        ev = QuestEvents()
        iid_hex = iid_hex.lower()
        for b in self._eligible():
            if b["kind"] == "use" and b.get("iid") == iid_hex:
                self._fire(b, now, ev)
                break
            if b["kind"] == "conversation" and b.get("npc") == iid_hex and self.conversation != b["id"]:
                self.conversation = b["id"]
                self.conv_step = 0
                groups = b.get("groups") or []
                if groups:
                    self._schedule(now, groups[0], ev)
                    self.conv_step = 1
                break
        return ev

    def on_request(self, body: bytes, now: float) -> QuestEvents:
        """A client `02 40` request (e.g. `33 00 12 84 <item>` = take an item from a chest)."""
        ev = QuestEvents()
        for b in self._eligible():
            if b["kind"] == "request" and b.get("pattern") and bytes.fromhex(b["pattern"]) in body:
                self._fire(b, now, ev)
                break
        return ev

    def has_conversation(self) -> bool:
        return self.conversation is not None

    def on_dialogue_click(self, now: float) -> QuestEvents:
        ev = QuestEvents()
        if self.conversation is None:
            return ev
        beat = next((b for b in self.beats if b["id"] == self.conversation), None)
        if beat is None or beat["id"] in self.done or not self._conditions_met(beat):
            self.conversation = None
            return ev
        groups = beat.get("groups") or []
        if self.conv_step < len(groups):
            self._schedule(now, groups[self.conv_step], ev)
            self.conv_step += 1
            return ev
        self.conversation = None
        self._fire(beat, now, ev)
        return ev

    def on_position(self, x: float, y: float, z: float, now: float) -> QuestEvents:
        ev = QuestEvents()
        for b in self._eligible():
            pos = b.get("pos")
            if not pos or b["kind"] not in ("area", "use"):
                continue
            if math.dist((x, y, z), pos) <= float(b.get("radius", 8.0)):
                self._fire(b, now, ev)
                break
        return ev

    def on_kill(self, iid_hex: str, now: float) -> QuestEvents:
        self.killed.add(iid_hex.lower())
        ev = QuestEvents()
        for b in self._eligible():
            if b["kind"] == "kills" and b.get("iids") and (
                len(set(b["iids"]) & self.killed) >= b.get("min_kills", len(set(b["iids"])))
            ):
                self._fire(b, now, ev)
                break
        return ev

    def poll(self, now: float) -> QuestEvents:
        ev = QuestEvents()
        while self.scheduled and self.scheduled[0][0] <= now:
            ev.entries.append(self.scheduled.pop(0)[1])
        return ev

    def status(self) -> str:
        nxt = next(
            (b for b in self.beats if b["id"] not in self.done and not b.get("optional") and not b.get("unordered")),
            None,
        )
        return f"{len(self.done)}/{len(self.beats)} steps done; next: {nxt['id'] if nxt else 'complete'}"


def make_runner(zone_slug: str, char_name: str = "", gender_enum: int = 0, data_dir: Path = DEFAULT_DATA_DIR) -> Optional[QuestScriptRunner]:
    script = load_quest_script(zone_slug, data_dir)
    if script is None:
        return None
    return QuestScriptRunner(script=script, char_name=char_name, gender_tag="F" if gender_enum == 0x2000 else "M")

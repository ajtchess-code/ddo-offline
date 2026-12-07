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
    if not isinstance(data, dict) or not data.get("beats"):
        return None
    if zone_slug == "the_grotto" and not any(beat["id"] == "ladder_gate" for beat in data["beats"]):
        from .grotto_followup import OLD_AMBUSH_IIDS, ambush_beats, capture, ladder_beats

        beats = [beat for beat in data["beats"] if beat["id"] != "take_loot"]
        crevice = next((n for n, beat in enumerate(beats) if beat["id"] == "crevice"), None)
        if crevice is not None:
            beats[crevice:crevice] = ladder_beats()
        ambush = next((n for n, beat in enumerate(beats) if beat["id"] == "ambush"), None)
        if ambush is not None:
            wave_beats, spawns = ambush_beats(beats[ambush])
            beats[ambush:ambush + 1] = wave_beats
            data["spawns"] = [s for s in data.get("spawns", []) if s["iid"] not in OLD_AMBUSH_IIDS] + spawns
        for beat in beats:
            if beat["id"] == "locked_door_found":
                beat["response"].append({"delay": 0, "pieces": capture()["pool_gate"]})
        data["beats"] = beats
    return data


def _fit_name(name: str, width: int) -> str:
    """Fit `name` into exactly `width` characters (pad with spaces / trim), keeping the message size."""
    return (name[:width]).ljust(width)


@dataclass
class QuestEvents:
    entries: list[dict] = field(default_factory=list)
    xp: int = 0
    completed: list[str] = field(default_factory=list)
    dialogue: Optional[tuple[bytes, Optional[bytes]]] = None
    reward_offer: bool = False

    def __bool__(self) -> bool:
        return bool(self.entries or self.xp or self.completed or self.dialogue or self.reward_offer)


@dataclass
class QuestScriptRunner:
    script: dict[str, Any]
    char_name: str = ""
    gender_tag: str = "M"
    done: set[str] = field(default_factory=set)
    scheduled: list[tuple[float, dict]] = field(default_factory=list)
    conversation: Optional[str] = None  # beat id of the open conversation
    conv_step: int = 0
    conv_node: Optional[str] = None
    dialogue_serial: int = 0
    awaiting_grotto_reward: bool = False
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
        response = beat.get("response", [])
        if beat["id"] == "chest":
            # Keep the opening action and objective changes. The updated offer has per-item state.
            old_items = {h[12:28] for g in response for h, _ in g["pieces"]
                         if h.startswith("040001") and h[28:32] == "8083"}
            response = [
                dict(g, pieces=[[h, d] for h, d in g["pieces"]
                                if h[12:28] not in old_items and h[10:26] not in old_items
                                and not d.startswith("0025001284")])
                for g in response
            ]
            response = [g for g in response if g["pieces"]]
        if beat["id"] == "cellimas_end":
            # The older replay included an offer and an already-chosen item. The live offer
            # and the player's choice are handled by the reward RPCs now.
            reward_iids = {h[12:28] for g in response for h, _ in g["pieces"]
                           if h.startswith("040001") and h[28:32] == "8083"}
            response = [
                dict(g, pieces=[[h, d] for h, d in g["pieces"]
                                if h[12:28] not in reward_iids and h[10:26] not in reward_iids
                                and not d.startswith(("000100f686", "000200f686"))])
                for g in response
            ]
            response = [g for g in response if g["pieces"]]
        self._schedule(now, response, events)
        events.xp += int(beat.get("xp", 0))
        events.completed.append(beat["id"])

    # ------------------------------------------------------------------ triggers
    def on_use(self, iid_hex: str, now: float, *, position: Optional[tuple[float, float, float]] = None) -> QuestEvents:
        ev = QuestEvents()
        iid_hex = iid_hex.lower()
        for b in self._eligible():
            if b["kind"] == "use" and b.get("iid") == iid_hex:
                if b.get("pos") and (
                    position is None or math.dist(position, b["pos"]) > float(b.get("radius", 8.0))
                ):
                    continue
                self._fire(b, now, ev)
                break
            if b["kind"] == "conversation" and b.get("npc") == iid_hex and self.conversation != b["id"]:
                if b["id"] == "cellimas_end" and self.awaiting_grotto_reward:
                    ev.reward_offer = True
                    break
                self.conversation = b["id"]
                self.conv_step = 0
                if b["id"] in ("cellimas_intro", "cellimas_end"):
                    self._cellimas_window(b, "identify" if b["id"] == "cellimas_intro" else "farewell", ev)
                    break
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

    def _cellimas_window(self, beat: dict, node: str, events: QuestEvents) -> None:
        from .grotto_dialogue import body_for

        self.conv_node = node
        self.dialogue_serial += 1
        npc = bytes.fromhex(beat["npc"])
        events.dialogue = (npc, body_for(npc, node, self.dialogue_serial))

    def on_dialogue_click(self, now: float, value: Optional[int] = None, dialog: Optional[int] = None) -> QuestEvents:
        ev = QuestEvents()
        if self.conversation is None:
            return ev
        beat = next((b for b in self.beats if b["id"] == self.conversation), None)
        if beat is None or beat["id"] in self.done or not self._conditions_met(beat):
            self.conversation = None
            return ev
        if self.conv_node is not None:
            from .grotto_dialogue import INTRO

            if value is None or dialog != (7 if value == -1 else 29):
                return ev
            target = next((target for option, _, target in INTRO[self.conv_node][1] if option == value), None)
            if target is None:
                return ev
            if target not in ("advance", "close", "reward"):
                self._cellimas_window(beat, target, ev)
                return ev
            self.conversation = self.conv_node = None
            ev.dialogue = (bytes.fromhex(beat["npc"]), None)
            if target == "advance":
                self._fire(beat, now, ev)
            elif target == "reward":
                self.awaiting_grotto_reward = ev.reward_offer = True
            return ev
        groups = beat.get("groups") or []
        if self.conv_step < len(groups):
            self._schedule(now, groups[self.conv_step], ev)
            self.conv_step += 1
            return ev
        self.conversation = None
        self._fire(beat, now, ev)
        return ev

    def on_grotto_reward_claim(self, now: float) -> QuestEvents:
        ev = QuestEvents()
        if self.awaiting_grotto_reward:
            self.awaiting_grotto_reward = False
            beat = next(b for b in self.beats if b["id"] == "cellimas_end")
            self._fire(beat, now, ev)
        return ev

    def on_position(self, x: float, y: float, z: float, now: float) -> QuestEvents:
        ev = QuestEvents()
        for b in self._eligible():
            pos = b.get("pos")
            if not pos or b["kind"] not in ("area", "use"):
                continue
            bounds = b.get("bounds")
            inside = (
                all(lo <= value <= hi for lo, value, hi in zip(bounds[0], (x, y, z), bounds[1]))
                if bounds else math.dist((x, y, z), pos) <= float(b.get("radius", 8.0))
            )
            if inside:
                self._fire(b, now, ev)
                break
        return ev

    def _complete_ready_kills(self, now: float, events: QuestEvents) -> None:
        while self.killed:
            for beat in self._eligible():
                if beat["kind"] != "kills" or not beat.get("iids"):
                    continue
                targets = set(beat["iids"])
                if len(targets & self.killed) >= beat.get("min_kills", len(targets)):
                    self._fire(beat, now, events)
                    break
            else:
                return

    def on_kill(self, iid_hex: str, now: float) -> QuestEvents:
        self.killed.add(iid_hex.lower())
        ev = QuestEvents()
        self._complete_ready_kills(now, ev)
        return ev

    def poll(self, now: float) -> QuestEvents:
        ev = QuestEvents()
        while self.scheduled and self.scheduled[0][0] <= now:
            ev.entries.append(self.scheduled.pop(0)[1])
        # A door, dialogue, or area can unlock an objective whose targets already died.
        self._complete_ready_kills(now, ev)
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

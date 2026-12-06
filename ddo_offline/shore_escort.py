"""Talbron's Shipwreck Shore dialogue tokens and recorded escort to the Grotto."""

from __future__ import annotations

import json
import math
import struct
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from .dialogue_builder import Option, build_show_dialogue_body
from .npc_conversations import CLOSE_LABEL
from .quest_script import QuestEvents

TALBRON_IID = bytes.fromhex("39d517b004002a03")
TALBRON_DID = 0x7000B954
CAMP_POSITION = (76.81, 40.95, 219.54)
CAVE_POSITION = (112.30, 9.07, 233.66)
TALK_RADIUS = 6.0
TEXT_TABLE = 0x25007FFB
NAME_TOKEN = 0x0DA44875
OFFER_TOKEN = 0x04F6F8E2
ARRIVAL_TOKEN = 0x06A1D8EF


@lru_cache(maxsize=1)
def _route(data_dir: Path) -> tuple[tuple[float, str, str], ...]:
    path = data_dir / "reference" / "shipwreck_shore_talbron.json"
    if not path.is_file():
        return ()
    capture = json.loads(path.read_text(encoding="utf-8"))
    old_iid = capture["source_iid"]
    old_cell = struct.pack("<I", int(capture["landblock"], 16)).hex()
    shore_cell = struct.pack("<I", 0x578C65DF).hex()
    return tuple(
        (delay, header.replace(old_iid, TALBRON_IID.hex()),
         body.replace(old_iid, TALBRON_IID.hex()).replace(old_cell, shore_cell))
        for delay, header, body in capture["entries"]
    )


def place_talbron_at_camp(stream: list[dict], data_dir: Path) -> list[dict]:
    """Move the existing Talbron instance to the starting point of the recorded route."""
    route = _route(data_dir)
    if not route:
        return stream
    camp_transform = route[0][2]
    return [
        dict(entry, pieces=[
            [header, camp_transform]
            if header.startswith("030002") and header[10:28] == TALBRON_IID.hex() + "53"
            else [header, body]
            for header, body in entry["pieces"]
        ])
        for entry in stream
    ]


@dataclass
class TalbronEscort:
    data_dir: Path
    npc_iid: bytes = TALBRON_IID
    offered_on_approach: bool = False
    started_at: float | None = None
    next_entry: int = 0
    arrived: bool = False

    def nearby(self, xyz: tuple[float, float, float]) -> bool:
        return math.dist(xyz, CAVE_POSITION if self.arrived else CAMP_POSITION) <= TALK_RADIUS

    def start(self, xyz: tuple[float, float, float]) -> bytes | None:
        if not self.nearby(xyz) or (self.started_at is not None and not self.arrived):
            return None
        self.offered_on_approach = True
        options = [Option(*CLOSE_LABEL, -1, closes=True)]
        line = ARRIVAL_TOKEN if self.arrived else OFFER_TOKEN
        if not self.arrived and _route(self.data_dir):
            options.insert(0, Option(0x0605B524, TEXT_TABLE, 0))
        return build_show_dialogue_body(self.npc_iid, (NAME_TOKEN, TEXT_TABLE), (line, TEXT_TABLE), options)

    def choose(self, value: int, now: float) -> None:
        if value == 0 and self.started_at is None and _route(self.data_dir):
            self.started_at = now

    def poll(self, now: float) -> QuestEvents:
        events = QuestEvents()
        if self.started_at is None or self.arrived:
            return events
        route = _route(self.data_dir)
        while self.next_entry < len(route):
            delay, header, body = route[self.next_entry]
            if now < self.started_at + delay:
                break
            events.entries.append({"kind": "data", "pieces": [[header, body]]})
            self.next_entry += 1
        self.arrived = self.next_entry == len(route)
        return events

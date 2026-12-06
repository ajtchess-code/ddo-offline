"""Where NPCs stand, from the client's own world places table, and the messages that spawn them.

client_general.dat's world places table (0x0E000006, `graphics_records.parse_places_table`) is the
data behind the minimap's notes: for every map note, waypoint, door, chest, prisoner or NPC it
gives the area (0x70 area template), the object template, the landblock, room, position and
rotation, followed by the note's label (a StringInfo, usually the template's own name).

Templates whose header says script package 1177 are agents: real NPCs with `Name`, stats, and for
vendors and bankers `Shop_Array` / `Inventory_MaxShopSlots`. 3,351 of the 10,574 places are agents
(1,804 different NPCs in 330 areas): every quest giver, trainer, vendor, banker and auctioneer
that has a map note. Jeets Shimis's entry, (48.0, 125.9, 208.0) on Shipwreck Shore, is where the
live server spawned him in the recording.

An NPC is spawned with two messages, as the live server does (recorded on Shipwreck Shore and in
the Wavecrest Tavern):

- position `03 00 02 00 00 <iid> 53 <u16 len>`: `00 04 <f64 time> 00 <landblock word> <flags>
  [u16 room if flags & 8] <f32 x y z> <heading byte> 00`. The heading byte is the yaw turned
  clockwise in 1/256ths of a turn (Jeets: rotation yaw 200.8 degrees -> 0x71).
- create `04 00 01 00 00 00 <iid> 80 83 <u16 len>`: `00 04 80 81 0d 00 00 00 00 <u32 template>
  <static id>` and a fixed tail. The static id is `<u24 index> <instance> <u32 block>` with
  block = `0x04000000 | region << 20 | X << 12 | Y << 4 | kind` (kind 0 outdoors, 8 inside); the
  client fills in looks, name and stats from the template.

Nothing here is copied into the repository: the catalog is built from the player's own files.
"""

from __future__ import annotations

import json
import math
import re
import struct
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable, Optional

PLACES_TABLE_DID = 0x0E000006
AGENT_PACKAGE = 1177
_TIME = bytes.fromhex("37 86 f6 fd a2 67 85 41")  # server clock (f64) as recorded; the client doesn't check it
_CREATE_TAIL = bytes.fromhex("73 11 00 00 00 00 03 02 d7 00 02 a2 00 00 80 3f 80 a9 50 00 10 00 74 02 00 00 00 00 00 00 02 00 00")


@dataclass
class NpcPlace:
    area: int  # 0x70 area template
    template: int  # 0x70 NPC template
    name: str
    region: int
    block_x: int
    block_y: int
    room: int
    x: float
    y: float
    z: float
    yaw: float  # radians, from the place's rotation quaternion

    @property
    def indoors(self) -> bool:
        return self.room != 0


def heading_byte(yaw: float) -> int:
    return round(-yaw / (2 * math.pi) * 256) % 256


def yaw_of(rotation: tuple[float, float, float, float]) -> float:
    w, _x, _y, z = rotation
    return 2 * math.atan2(z, w)


def place_label(tail: bytes, lookup) -> Optional[str]:
    """The map note's label: the StringInfo `<u32 token> <u32 table 0x25......> 00 01 00` in the
    entry's tail. `lookup(table, token)` resolves it."""
    j = tail.find(b"\x25\x00\x01\x00")
    if j < 7:
        return None
    tok, tab = struct.unpack_from("<II", tail, j - 7)
    return lookup(tab, tok)


@dataclass
class WorldPlace:
    area: int
    template: int
    name: str
    region: int
    block_x: int
    block_y: int
    room: int
    x: float
    y: float
    z: float
    yaw: float
    place_id: int = 0
    icon_did: int = 0

    @property
    def indoors(self) -> bool:
        return self.room != 0


def _resolve_exact_label(label: object, lookup) -> str:
    if isinstance(label, dict):
        if label.get("text"):
            return str(label["text"])
        try:
            tab = int(str(label.get("table_did")), 16)
            tok = int(str(label.get("token_id")), 16)
            return lookup(tab, tok) or ""
        except (TypeError, ValueError):
            return ""
    return label if isinstance(label, str) else ""


def world_places_from_table(data: bytes, lookup) -> list[WorldPlace]:
    """All entries of 0x0E000006 (NPCs, waypoints, doors, chests, shrines, POIs) via exact decoding."""
    from .graphics_records import parse_places_table_exact

    exact = parse_places_table_exact(data)
    if exact is None:
        return []
    out: list[WorldPlace] = []
    for p in exact:
        name = re.sub(r"\[[^\]]*\]", "", _resolve_exact_label(p.label, lookup)).strip()
        out.append(
            WorldPlace(
                area=p.area,
                template=p.template,
                name=name,
                region=p.region,
                block_x=p.landblock[0],
                block_y=p.landblock[1],
                room=p.room,
                x=p.position[0],
                y=p.position[1],
                z=p.position[2],
                yaw=yaw_of(p.rotation),
                place_id=p.place_id,
                icon_did=p.icon_did,
            )
        )
    return out


def npc_places_from_table(data: bytes, is_agent, lookup) -> list[NpcPlace]:
    """NPC entries of the places table. `is_agent(template)` says whether a template is an NPC.

    Uses `parse_places_table_exact` (100% of 10,636 entries) when the buffer is a full 0x0E000006
    record, falling back to `parse_places_table` for partial synthetic test buffers.
    """
    from .graphics_records import parse_places_table, parse_places_table_exact

    exact = parse_places_table_exact(data)
    if exact is not None:
        out: list[NpcPlace] = []
        for p in exact:
            if not is_agent(p.template):
                continue
            name = re.sub(r"\[[^\]]*\]", "", _resolve_exact_label(p.label, lookup)).strip()
            out.append(
                NpcPlace(
                    area=p.area,
                    template=p.template,
                    name=name,
                    region=p.region,
                    block_x=p.landblock[0],
                    block_y=p.landblock[1],
                    room=p.room,
                    x=p.position[0],
                    y=p.position[1],
                    z=p.position[2],
                    yaw=yaw_of(p.rotation),
                )
            )
        return out

    places = parse_places_table(data)
    out = []
    for k, p in enumerate(places):
        if not is_agent(p.template):
            continue
        end = places[k + 1].offset if k + 1 < len(places) else len(data)
        start = p.offset + 30 + (16 if data[p.offset] & 0x20 else 0)
        name = place_label(data[start:end], lookup) or ""
        name = re.sub(r"\[[^\]]*\]", "", name).strip()
        out.append(
            NpcPlace(
                area=p.area,
                template=p.template,
                name=name,
                region=p.region,
                block_x=p.landblock[0],
                block_y=p.landblock[1],
                room=p.room,
                x=p.position[0],
                y=p.position[1],
                z=p.position[2],
                yaw=yaw_of(p.rotation),
            )
        )
    return out


def build_npc_catalog(ddo_dir: Path) -> list[NpcPlace]:
    """Read the places table from client_general.dat and keep the NPCs (takes a few seconds)."""
    from .dat_reader import TurbineDatArchive
    from .gamelogic_records import parse_template_header, parse_template_header_full
    from .starter_weapons import _LocalStrings

    ddo_dir = Path(ddo_dir)
    with TurbineDatArchive(ddo_dir / "client_general.dat") as gen:
        entry = gen.find_entry(PLACES_TABLE_DID)
        if entry is None:
            return []
        table = gen.read_entry_data(entry)
    kinds: dict[int, bool] = {}
    with TurbineDatArchive(ddo_dir / "client_gamelogic.dat") as logic, _LocalStrings(
        ddo_dir / "client_local_English.dat"
    ) as strings:

        def is_agent(tmpl: int) -> bool:
            if tmpl not in kinds:
                ok = False
                e = logic.find_entry(tmpl)
                if e is not None:
                    try:
                        raw_hdr = logic.read_entry_data(e)
                        h = parse_template_header_full(raw_hdr) or parse_template_header(raw_hdr)
                        ok = h is not None and h.package == AGENT_PACKAGE
                    except Exception:
                        ok = False
                kinds[tmpl] = ok
            return kinds[tmpl]

        return npc_places_from_table(table, is_agent, strings.resolve)


def catalog_path(user_dir: Path) -> Path:
    return Path(user_dir) / "npc_places.json"


def load_npc_catalog(user_dir: Path, ddo_dir: Optional[Path] = None) -> list[NpcPlace]:
    path = catalog_path(user_dir)
    if path.is_file():
        try:
            return [NpcPlace(**p) for p in json.loads(path.read_text(encoding="utf-8"))]
        except (OSError, ValueError, TypeError):
            pass
    if ddo_dir is None:
        return []
    try:
        places = build_npc_catalog(ddo_dir)
    except Exception:
        return []
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps([asdict(p) for p in places]), encoding="utf-8")
    except OSError:
        pass
    return places


def npcs_in_area(places: Iterable[NpcPlace], area_did: int) -> list[NpcPlace]:
    key = area_did & 0xFFFFFF
    return [p for p in places if (p.area & 0xFFFFFF) == key]


# ---------------------------------------------------------------------------------------------
# Spawn messages

NPC_IID_BASE = 0xB1C00000


def npc_iid(index: int) -> bytes:
    """Server-assigned object ids look like `<u32> 04 00 2a 03` (Jeets: 3ad517b0 04002a03)."""
    return struct.pack("<I", NPC_IID_BASE + index) + bytes.fromhex("04002a03")


def static_id(index: int, place: NpcPlace, instance: int = 0x01) -> bytes:
    kind = 8 if place.indoors else 0
    block = 0x04000000 | (place.region & 0xF) << 20 | (place.block_x & 0xFF) << 12 | (place.block_y & 0xFF) << 4 | kind
    return struct.pack("<I", index & 0xFFFFFF)[:3] + bytes([instance & 0xFF]) + struct.pack("<I", block)


def landblock_word(place: NpcPlace, instance: int = 0x01) -> int:
    kind = 0x5F if place.indoors else 0xDF
    return (instance & 0xFF) << 24 | (place.block_y & 0xFF) << 16 | (place.block_x & 0xFF) << 8 | kind


def position_body(place: NpcPlace, instance: int = 0x01) -> bytes:
    body = b"\x00\x04" + _TIME + b"\x00" + struct.pack("<I", landblock_word(place, instance))
    body += (b"\x08" + struct.pack("<H", place.room & 0xFFFF)) if place.indoors else b"\x00"
    body += struct.pack("<fff", place.x, place.y, place.z) + bytes([heading_byte(place.yaw), 0])
    return body


def create_body(index: int, place: NpcPlace, instance: int = 0x01) -> bytes:
    return (
        bytes.fromhex("00 04 80 81 0d 00 00 00 00")
        + struct.pack("<I", place.template)
        + static_id(index, place, instance)
        + _CREATE_TAIL
    )


def npc_spawn_entry(index: int, place: NpcPlace, instance: int = 0x01) -> dict:
    """A zone-stream entry (same shape as recorded ones) that spawns `place`'s NPC."""
    iid = npc_iid(index)
    pos = position_body(place, instance)
    create = create_body(index, place, instance)
    pos_head = bytes.fromhex("03 00 02 00 00") + iid + b"\x53" + struct.pack("<H", len(pos))
    create_head = bytes.fromhex("04 00 01 00 00 00") + iid + b"\x80\x83" + struct.pack("<H", len(create))
    return {"kind": "data", "seq": 0, "pieces": [[pos_head.hex(), pos.hex()], [create_head.hex(), create.hex()]]}


def npc_spawn_entries(places: Iterable[NpcPlace], first_index: int = 0x100) -> list[dict]:
    return [npc_spawn_entry(first_index + k, p) for k, p in enumerate(places)]


# ---------------------------------------------------------------------------------------------
# Server hookup (mirrors areas.configure)

_DDO_DIR: Optional[Path] = None
_USER_DIR: Optional[Path] = None
_CATALOG: Optional[list[NpcPlace]] = None


def configure(ddo_dir: Optional[Path], user_dir: Optional[Path], background: bool = True) -> None:
    global _DDO_DIR, _USER_DIR, _CATALOG
    _DDO_DIR = Path(ddo_dir) if ddo_dir else None
    _USER_DIR = Path(user_dir) if user_dir else None
    _CATALOG = None
    if background and _DDO_DIR is not None and _USER_DIR is not None:
        import threading

        threading.Thread(target=catalog, name="npc-places", daemon=True).start()


def catalog() -> list[NpcPlace]:
    global _CATALOG
    if _CATALOG is None:
        _CATALOG = load_npc_catalog(_USER_DIR, _DDO_DIR) if _USER_DIR else []
    return _CATALOG

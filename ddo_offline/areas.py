"""Every area in the game, from the client's own data, and a way into the ones never recorded.

The game data (client_gamelogic.dat) defines 880 areas (0x79 templates with `Area_Name`): The Harbor,
Korthos Village, Reincarnation Grove, Plains of Shavarath, The Feywild, Crystal Cove, every Night
Revels variant... Each names its minimaps (0x78 `UI_Map_GameMap` records), and a map's
`UI_Map_BlockOffsetX/Y` is the world block it covers: for a dungeon exactly the landblock its
rooms are in (the Grotto's map says 0xa4/0xe3, the landblock of the Grotto's cell 0x01e3a45f).

A position's landblock word is `<instance byte><Y><X><kind>`, kind 0x5f for dungeons and
interiors (followed by a u16 room) and 0xdf outdoors. A dungeon's rooms come from
client_cell_N.dat (`cellmesh.DungeonReader.rooms`), which gives a spawn point inside it.

What the client data does not contain is who stands in an area (NPCs, monsters, chests), what
NPCs say, quest scripts and loot: those are the live server's. An area entered this way is the
real terrain and buildings with only the player in it, plus whatever is placed by the server.

Nothing here is copied into the repository: the catalog is built from the player's own game files
and cached under the user data folder.
"""

from __future__ import annotations

import json
import re
import struct
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional


@dataclass
class Area:
    did: int
    name: str
    block_x: int
    block_y: int
    public: bool
    max_players: int

    @property
    def slug(self) -> str:
        return "area_" + re.sub(r"[^a-z0-9]+", "_", self.name.lower()).strip("_") + f"_{self.did & 0xFFFFFF:06x}"


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", re.sub(r"\[[^\]]*\]", "", text).lower())


def build_area_catalog(ddo_dir: Path) -> list[Area]:
    """Scan the player's client_gamelogic.dat for area templates (takes a minute; cached by caller)."""
    from .dat_reader import TurbineDatArchive
    from .property_schema import MASTER_PROPERTY_LIST_DID, parse_property_definitions_bytes
    from .starter_weapons import _LocalStrings
    from .weenie_reader import parse_weenie_properties

    areas: list[Area] = []
    with TurbineDatArchive(Path(ddo_dir) / "client_gamelogic.dat") as arch:
        entry = arch.find_entry(MASTER_PROPERTY_LIST_DID)
        defs = parse_property_definitions_bytes(arch.read_entry_data(entry)) if entry else {}
        ids = {d.name: k for k, d in defs.items()}
        if "Area_Name" not in ids:
            return []
        key = struct.pack("<I", ids["Area_Name"]) * 2
        templates = [e for e in arch.iter_entries() if (e.did >> 24) == 0x79]
        with _LocalStrings(Path(ddo_dir) / "client_local_English.dat") as strings:
            for e in templates:
                try:
                    raw = arch.read_entry_data(e)
                except Exception:
                    continue
                if key not in raw:
                    continue
                props = parse_weenie_properties(raw, defs).get("properties", {})
                si = props.get("Area_Name")
                if not isinstance(si, dict):
                    continue
                name = strings.resolve(int(si["table_did"], 16), int(si["token_id"], 16)) or ""
                name = re.sub(r"\[[^\]]*\]", "", name).strip()
                bx = by = -1
                map_ref = props.get("UI_Map_DefaultInteriorGameMap_DBPC") or props.get("UI_Map_DefaultExteriorGameMap_DBPC")
                if isinstance(map_ref, str):
                    m_entry = arch.find_entry(int(map_ref, 16))
                    if m_entry is not None:
                        mp = parse_weenie_properties(arch.read_entry_data(m_entry), defs).get("properties", {})
                        gm = mp.get("UI_Map_GameMap") or {}
                        bx, by = int(gm.get("UI_Map_BlockOffsetX", -1)), int(gm.get("UI_Map_BlockOffsetY", -1))
                if not name or bx < 0:
                    continue
                areas.append(
                    Area(
                        did=0x70000000 | (e.did & 0xFFFFFF),
                        name=name,
                        block_x=bx,
                        block_y=by,
                        public=bool(props.get("Area_IsPublicSpace")),
                        max_players=int(props.get("Area_MaxPlayerCount") or 0),
                    )
                )
    return areas


def catalog_path(user_dir: Path) -> Path:
    return Path(user_dir) / "area_catalog.json"


def load_area_catalog(user_dir: Path, ddo_dir: Optional[Path] = None) -> list[Area]:
    path = catalog_path(user_dir)
    if path.is_file():
        try:
            return [Area(**a) for a in json.loads(path.read_text(encoding="utf-8"))]
        except (OSError, ValueError, TypeError):
            pass
    if ddo_dir is None:
        return []
    areas = build_area_catalog(ddo_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps([asdict(a) for a in areas]), encoding="utf-8")
    except OSError:
        pass
    return areas


def find_area(areas: list[Area], query: str) -> Optional[Area]:
    q = _norm(query)
    if not q:
        return None
    exact = [a for a in areas if _norm(a.name) == q]
    if exact:
        return exact[0]
    part = [a for a in areas if q in _norm(a.name)]
    return min(part, key=lambda a: len(a.name)) if part else None


def landblock_word(block_x: int, block_y: int, instance: int = 0x01, dungeon: bool = True) -> int:
    return ((instance & 0xFF) << 24) | ((block_y & 0xFF) << 16) | ((block_x & 0xFF) << 8) | (0x5F if dungeon else 0xDF)


def spawn_point(reader, area: Area) -> Optional[tuple[int, int, float, float, float]]:
    """(region, room, x, y, z) inside the area's dungeon block: the room with the most portals
    (a hub), standing on its origin. None when the block has no rooms in any region."""
    word = landblock_word(area.block_x, area.block_y)
    for region in (1, 2, 3, 4):
        try:
            rooms = reader.rooms(region, word)
        except Exception:
            rooms = []
        if rooms:
            hub = max(rooms, key=lambda r: len(r.portals or []))
            return region, int(hub.cell), float(hub.x), float(hub.y), float(hub.z)
    return None


# ---------------------------------------------------------------------------------------------
# A zone stream for an unrecorded area: a recorded interior's entry stream with only the player
# kept, every position moved into the new area, and the area id swapped.

TEMPLATE_DUNGEON = "the_wavecrest_tavern"  # interior: `<word ..5f> 08 <u16 room> <xyz>` positions
TEMPLATE_OUTDOOR = "korthos_village"       # outdoor: `<word ..df> 00 <xyz>` positions


def outdoor_spawn_point(area: Area) -> Optional[tuple[int, int, int, float, float, float]]:
    """Find an outdoor `(region, block_x, block_y, x, y, z)` for `area` from the world places table
    (`0x0E000006`) or terrain grid (`client_cell_N.dat`)."""
    from . import npc_places, terrain

    people = npc_places.npcs_in_area(npc_places.catalog(), area.did)
    own = [p for p in people if (p.block_x, p.block_y) == (area.block_x, area.block_y)]
    pick = (own or people)[0] if (own or people) else None
    if pick is not None:
        return int(pick.region or 1), pick.block_x, pick.block_y, float(pick.x), float(pick.y), float(pick.z)

    t_reader = getattr(terrain, "_READER", None)
    if t_reader is not None:
        for region in (1, 2, 3, 4):
            try:
                grid = t_reader.grid(region, area.block_x, area.block_y)
            except Exception:
                grid = None
            if grid is not None:
                z = float(grid.height_at(80.0, 80.0))
                return region, area.block_x, area.block_y, 80.0, 80.0, z
    return None


def area_places_summary(area_did: int, limit: int = 12) -> list[str]:
    """Return human-readable NPC/landmark lines for `area_did` from the `0x0E000006` world places table."""
    from . import npc_conversations, npc_places

    people = npc_places.npcs_in_area(npc_places.catalog(), area_did)
    if not people:
        return []
    lines: list[str] = []
    for idx, p in enumerate(people[:limit], 1):
        role = npc_conversations.npc_service_kind(p.template, fallback_name=p.name)
        role_tag = f" [{role}]" if role else ""
        lines.append(f"  {idx}. {p.name}{role_tag} ({p.x:.1f}, {p.y:.1f}, {p.z:.1f})")
    if len(people) > limit:
        lines.append(f"  ... and {len(people) - limit} more place(s).")
    return lines


def area_encounter_spots(area_did: int, limit: int = 12) -> list[dict]:
    """Return encounter / landmark points in `area_did` from the `0x0E000006` world places table."""
    from . import npc_places

    people = npc_places.npcs_in_area(npc_places.catalog(), area_did)
    return [
        {
            "name": p.name,
            "template": p.template,
            "x": p.x,
            "y": p.y,
            "z": p.z,
            "room": p.room,
        }
        for p in people[:limit]
    ]


def _piece_iid(h: bytes) -> Optional[bytes]:
    """The object a stream piece is about, or None for the player's own channels/UI messages."""
    if len(h) >= 14 and h[0] == 0x04 and h[1] in (0x00, 0x04) and h[2] != 0x40:
        return h[6:14]
    if len(h) >= 16 and h[0] == 0x04 and h[1] == 0x10:
        return h[8:16]
    if len(h) >= 13 and h[0] == 0x03 and h[1] == 0x00 and h[2] == 0x02:
        return h[5:13]
    return None


def _patch_positions(data: bytes, old_word: int, new_word: int, room: int, xyz: tuple[float, float, float]) -> bytes:
    """Every `<old word> <flags> [u16 room] <xyz>` position block -> the new place."""
    b = bytearray(data)
    old = struct.pack("<I", old_word)
    k = b.find(old)
    while k != -1:
        flags_at = k + 4
        if flags_at < len(b):
            p = flags_at + 1
            if b[flags_at] & 0x08:
                if p + 2 <= len(b):
                    struct.pack_into("<H", b, p, room & 0xFFFF)
                p += 2
            if p + 12 <= len(b):
                vals = struct.unpack_from("<fff", b, p)
                if all(abs(v) < 1e5 for v in vals):
                    struct.pack_into("<fff", b, p, *xyz)
            struct.pack_into("<I", b, k, new_word)
        k = b.find(old, k + 4)
    return bytes(b)


def build_area_stream(
    template: list[dict],
    template_word: int,
    template_areas: set[int],
    area: Area,
    new_word: int,
    room: int,
    xyz: tuple[float, float, float],
) -> list[dict]:
    out: list[dict] = []
    new_did = struct.pack("<I", area.did)
    for entry in template:
        pieces = []
        for hh, dh in entry.get("pieces", []):
            h = bytes.fromhex(hh)
            iid = _piece_iid(h)
            if iid is not None and iid[6:8] != b"\x2a\x02":
                continue  # someone or something else in the recorded zone
            d = _patch_positions(bytes.fromhex(dh), template_word, new_word, room, xyz)
            h = _patch_positions(h, template_word, new_word, room, xyz)
            if b"\xaa\x86" in d[:6]:
                for did in template_areas:
                    d = d.replace(struct.pack("<I", did), new_did)
            pieces.append([h.hex(), d.hex()])
        if pieces:
            e = dict(entry)
            e["pieces"] = pieces
            out.append(e)
    return out


def area_npc_entries(area: Area) -> list[dict]:
    """Spawn entries for the NPCs the world places table puts in `area` (vendors, trainers, quest
    givers, bankers: everyone with a map note), preferring those in the area's own block."""
    from . import npc_places

    people = npc_places.npcs_in_area(npc_places.catalog(), area.did)
    own = [p for p in people if (p.block_x, p.block_y) == (area.block_x, area.block_y)]
    return npc_places.npc_spawn_entries(own or people)


def _template_area_calls(template: list[dict]):
    from .client_rpc import parse_rpc

    for entry in template:
        for hh, dh in entry.get("pieces", []):
            call = parse_rpc(bytes.fromhex(dh))
            if call is not None and call.interface == 0x86AA and len(call.payload) >= 4:
                did = struct.unpack_from("<I", call.payload, len(call.payload) - 4)[0]
                if did >> 24 == 0x70:
                    yield call.method, did


def template_area_ids(template: list[dict]) -> set[int]:
    """Area DIDs referenced by the recorded zone."""
    return {did for _, did in _template_area_calls(template)}


def placement_area_id(template: list[dict]) -> Optional[int]:
    """Use the entry position's area, or the first area announcement if entry was missed."""
    announced = None
    for method, did in _template_area_calls(template):
        if method == 0x02:
            return did
        if method == 0x06 and announced is None:
            announced = did
    return announced


# ---------------------------------------------------------------------------------------------
# Server hookup

_DDO_DIR: Optional[Path] = None
_USER_DIR: Optional[Path] = None
_CATALOG: Optional[list[Area]] = None


def configure(ddo_dir: Optional[Path], user_dir: Optional[Path], background: bool = True) -> None:
    """Point the catalog at the player's folders. The first scan of the game data takes a minute,
    so it runs in the background at server start; the result is cached for later runs."""
    global _DDO_DIR, _USER_DIR, _CATALOG
    _DDO_DIR = Path(ddo_dir) if ddo_dir else None
    _USER_DIR = Path(user_dir) if user_dir else None
    _CATALOG = None
    if background and _DDO_DIR is not None and _USER_DIR is not None:
        import threading

        threading.Thread(target=catalog, name="area-catalog", daemon=True).start()


def catalog() -> list[Area]:
    global _CATALOG
    if _CATALOG is None:
        _CATALOG = load_area_catalog(_USER_DIR, _DDO_DIR) if _USER_DIR else []
    return _CATALOG


def prepare_area_zone(query: str) -> Optional[tuple[str, Area]]:
    """Build (or reuse) the zone stream for the area named `query`: (stream slug, area), supporting
    both interior/dungeon areas (`0x5F` rooms) and outdoor areas (`0xDF` terrain / places)."""
    import gzip

    from . import cellmesh
    from .ddo_world_flow import SYNTHETIC_STREAMS, _load_stream, inspect_zone_stream_state, resolve_zone_stream_path

    area = find_area(catalog(), query)
    if area is None or _USER_DIR is None:
        return None
    ver = "v2" if area.public else "v3"  # v3: non-public dungeons auto-populated with mobs/shrine/boss/chest
    path = _USER_DIR / "area_zones" / f"{area.slug}.{ver}.json.gz"
    if not path.is_file():
        spot = spawn_point(cellmesh._READER, area) if cellmesh._READER is not None else None
        region_for_pop = 1
        rooms_for_pop = []
        if spot is not None:
            _region, room, x, y, z = spot
            region_for_pop = _region
            tmpl_slug = TEMPLATE_DUNGEON
            new_word = landblock_word(area.block_x, area.block_y, dungeon=True)
            if not area.public and cellmesh._READER is not None:
                try:
                    rooms_for_pop = cellmesh._READER.rooms(_region, new_word) or []
                except Exception:
                    rooms_for_pop = []
        else:
            out_spot = outdoor_spawn_point(area)
            if out_spot is None:
                return None
            _region, bx, by, x, y, z = out_spot
            room = 0
            tmpl_slug = TEMPLATE_OUTDOOR
            new_word = landblock_word(bx, by, dungeon=False)
        template = _load_stream(resolve_zone_stream_path(tmpl_slug))
        if not template:
            return None
        state = inspect_zone_stream_state(tmpl_slug)
        stream = build_area_stream(
            template,
            int(state["cell_id"]),
            template_area_ids(template),
            area,
            new_word,
            room,
            (x, y, z + 0.5),
        )
        stream.extend(area_npc_entries(area))
        if not area.public and rooms_for_pop:
            from .dungeon_populator import build_dungeon_population_entries

            stream.extend(
                build_dungeon_population_entries(
                    area, rooms_for_pop, region=region_for_pop, start_xyz=(x, y, z)
                )
            )
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with gzip.open(path, "wt", encoding="utf-8") as fh:
                json.dump(stream, fh)
        except OSError:
            return None
    SYNTHETIC_STREAMS[area.slug] = path
    return area.slug, area

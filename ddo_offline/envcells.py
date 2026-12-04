"""Dungeon and interior rooms ("EnvCells") from the client_cell_N.dat files.

Each dungeon or interior landblock has one record with id 0x80 2N XX YY in client_cell_N.dat
(N = region). It is the AC2 CEnvCell list: every room in the block with its position, rotation,
the id of its room mesh (a 0x01xxxxxx "CellMesh" record in one of the portal-type dat files),
its doorways (portals) and the rooms visible from it (stab list).

Record layout (zlib-compressed in the dat, little-endian):

    u32 did, u32 version (1), u32 unknown, u8 unknown, packed count of rooms
    then per room:
        u16 cell                        room number, from 2 upwards (0x0001 is the outdoors)
        u32 cell word                   YY<<24 | XX<<16 | region<<8 | flags (low bits 0x1b; 0x20 = has rotation; 0x40 seen in region 1)
        u16 cell                        the same room number again (the position's "extra" field)
        f32 x, y, z                     metres, landblock-local, the room's origin
        f32 w, x, y, z                  rotation quaternion, only when flags & 0x20
        u32 pack flags                  AC2 ENVCELL_PACK_*: 1 seen outside, 2 entities, 4 properties
        u32 mesh did                    0x01xxxxxx CellMesh
        u32 portal count, portals       15 bytes each: u32 index, u16 other cell, u16 other portal,
                                        6 bytes, u8
        u32 stab count, u16 cells       rooms drawn from this one
        ...                             shared cells, entities and properties (not decoded)

The rooms are found by their position header (room number twice around the cell word), so the
undecoded tail of each room doesn't stop the parse. The room numbers are the u16 "room" that the
server sends in dungeon positions (position flags ..5f), so a player's room can be looked up here.
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator, Optional

ROTATION_FLAG = 0x20
PACK_SEEN_OUTSIDE = 0x1
PACK_HAS_ENTITIES = 0x2
PACK_HAS_PROPERTIES = 0x4
PORTAL_SIZE = 15


@dataclass
class EnvCell:
    cell: int
    cell_word: int
    x: float
    y: float
    z: float
    rotation: tuple[float, float, float, float] = (1.0, 0.0, 0.0, 0.0)
    pack_flags: int = 0
    mesh_did: int = 0
    portals: list[tuple[int, int, int]] = field(default_factory=list)  # (index, other cell, other portal)
    stab: list[int] = field(default_factory=list)

    @property
    def landblock(self) -> tuple[int, int]:
        """(X, Y) of the landblock this room belongs to."""
        return (self.cell_word >> 16) & 0xFF, (self.cell_word >> 24) & 0xFF

    @property
    def region(self) -> int:
        return (self.cell_word >> 8) & 0xFF

    def to_dict(self) -> dict:
        return {
            "cell": self.cell, "x": round(self.x, 3), "y": round(self.y, 3), "z": round(self.z, 3),
            "rotation": [round(v, 5) for v in self.rotation], "mesh": f"0x{self.mesh_did:08x}",
            "pack_flags": self.pack_flags, "portals": [list(p) for p in self.portals], "stab": self.stab,
        }


def envcell_did(region: int, x: int, y: int) -> int:
    return 0x80000000 | ((0x20 | region) << 16) | (x << 8) | y


def _header_pattern(region: int) -> re.Pattern:
    # <u16 cell><flags: low five bits 0x1b><region><X><Y><u16 cell, same value>
    return re.compile(rb"(..)([\x1b\x3b\x5b\x7b\x9b\xbb\xdb\xfb])" + re.escape(bytes([region])) + rb"(..)\1", re.S)


def _read_portals_and_stab(data: bytes, off: int, cell: EnvCell) -> None:
    """Best effort: fill portals and stab list; leaves them empty if the bytes don't fit."""
    try:
        (n_portals,) = struct.unpack_from("<I", data, off)
        if n_portals > 64:
            return
        p = off + 4
        portals = []
        for _ in range(n_portals):
            idx, other, other_idx = struct.unpack_from("<IHH", data, p)
            portals.append((idx, other, other_idx))
            p += PORTAL_SIZE
        (n_stab,) = struct.unpack_from("<I", data, p)
        if n_stab > 4096:
            return
        stab = list(struct.unpack_from(f"<{n_stab}H", data, p + 4))
    except struct.error:
        return
    cell.portals = portals
    cell.stab = stab


def parse_envcells(data: bytes, region: int) -> list[EnvCell]:
    """All rooms in one decompressed 0x802N record."""
    cells: list[EnvCell] = []
    seen: set[int] = set()
    for m in _header_pattern(region).finditer(data):
        h = m.start(2)
        number = struct.unpack("<H", m.group(1))[0]
        if number in seen or number == 0:
            continue
        flags = data[h]
        (cell_word,) = struct.unpack_from("<I", data, h)
        off = h + 6
        try:
            x, y, z = struct.unpack_from("<3f", data, off)
            off += 12
            rot = (1.0, 0.0, 0.0, 0.0)
            if flags & ROTATION_FLAG:
                rot = struct.unpack_from("<4f", data, off)
                off += 16
            pack_flags, mesh = struct.unpack_from("<II", data, off)
        except struct.error:
            continue
        if not all(abs(v) < 1e5 for v in (x, y, z)) or (mesh >> 24) not in (0x00, 0x01):
            continue
        cell = EnvCell(number, cell_word, x, y, z, tuple(rot), pack_flags, mesh)
        _read_portals_and_stab(data, off + 8, cell)
        seen.add(number)
        cells.append(cell)
    cells.sort(key=lambda c: c.cell)
    return cells


def iter_envcell_blocks(archive, region: int) -> Iterator[tuple[int, list[EnvCell]]]:
    """(did, rooms) for every room record in an open TurbineDatArchive for client_cell_<region>."""
    for entry in archive.iter_entries():
        if (entry.did >> 16) != (0x8000 | 0x20 | region):
            continue
        rooms = parse_envcells(archive.read_entry_data(entry), region)
        if rooms:
            yield entry.did, rooms


def load_block(ddo_dir: Path | str, region: int, x: int, y: int) -> list[EnvCell]:
    """Rooms of one landblock straight from the game files (empty if there are none)."""
    from .dat_reader import TurbineDatArchive

    path = Path(ddo_dir) / f"client_cell_{region}.dat"
    if not path.exists():
        return []
    with TurbineDatArchive(path) as archive:
        entry = archive.find_entry(envcell_did(region, x, y))
        if entry is None:
            return []
        return parse_envcells(archive.read_entry_data(entry), region)


def room_at(cells: list[EnvCell], cell: int) -> Optional[EnvCell]:
    for c in cells:
        if c.cell == cell:
            return c
    return None

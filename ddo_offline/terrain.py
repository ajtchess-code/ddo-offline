"""Reader for DDO's outdoor terrain records (client_cell_1..4.dat). Research stage: see docs/TERRAIN.md.

What is decoded (verified against the player's DDO install, 2026-12-03):

* `client_cell_N.dat` is region N. Each holds one record per landblock of a 255 x 255 grid with
  DID `0x80 0N XX YY` (`0x8002678b` = region 2, landblock X 0x67, Y 0x8b). Most are 54-57 byte
  placeholders; landblocks with terrain in that region are 1.5-20 KB (zlib-compressed).
* The landblock in a position block (`<u32 landblock>` in `03 40 05 .. 75` / `03 00 02 .. 53`) is
  `instance << 24 | Y << 16 | X << 8 | layout`, positions are local to the 160 m landblock, X grows
  east (x 160 -> 0 moves to X+1) and Y north. The top byte is an instance number, not geometry.
* A terrain record starts `<u32 did> <u32 0> <u32 0> <u32 1089>` followed by a 33 x 33 grid of u16
  (index = east_index * 33 + north_index, 5 m spacing). Neighbouring landblocks share their edge
  rows exactly, so it is a continuous height-like field. Then: `00 <u32 1089> 1089 bytes`,
  `ff <u32 289> ...` (17 x 17), `00 <u32 256> ...` (16 x 16) sections, still unidentified.

Height: `value * 2000 / 65536` metres (u16 over 0-2000 m), each 5 m square split into two triangles
south-west to north-east. Verified against the real server's ground positions in region 1 (Korthos,
Stormreach, the House enclaves; see docs/TERRAIN.md). Region 2 holds a different map at some of the
same landblock numbers, so each zone picks the region its recorded positions stand on (`calibrate`).
Still unknown: the other sections of a terrain record and the compressed 99 x 99 `0x80 5N` tiles.
"""

from __future__ import annotations

import struct
from pathlib import Path
from typing import Optional

BLOCK_SIZE_M = 160.0
# Heights are u16 over 0-2000 m. Measured on the player's install (December 2026): with this scale
# and no fitting, 80-92% of the real server's ground positions in open landblocks are within 0.5 m
# (Korthos, Gatekeepers' Grove, Marketplace), with a constant +6 cm, and the misses are people on
# docks, roofs and stairs above the terrain, almost never below it.
HEIGHT_SCALE = 2000.0 / 65536.0
HEIGHT_OFFSET_M = 0.06
REGIONS = (1, 2, 3, 4)


def landblock_xy(cell_id: int) -> tuple[int, int]:
    """(X, Y) of the landblock in a position block's landblock word."""
    return (cell_id >> 8) & 0xFF, (cell_id >> 16) & 0xFF


def terrain_did(region: int, x: int, y: int) -> int:
    return 0x80000000 | ((region & 0x0F) << 16) | ((x & 0xFF) << 8) | (y & 0xFF)


def is_outdoor(cell_id: int) -> bool:
    """Outdoor landblocks end in 0xdf (no room id); dungeons/interiors in 0x5f (+ u16 room)."""
    return (cell_id & 0xFF) == 0xDF


class TerrainGrid:
    def __init__(self, region: int, x: int, y: int, values: list[int], side: int) -> None:
        self.region, self.x, self.y, self.values, self.side = region, x, y, values, side

    def raw_at(self, lx: float, ly: float) -> float:
        """The raw u16 field at a local position (metres inside the landblock). Each 5 m square is two
        triangles split from its south-west to its north-east corner, which fits the real server's
        ground positions better than bilinear interpolation."""
        s = self.side
        fx = min(max(lx / BLOCK_SIZE_M * (s - 1), 0.0), s - 1.0001)
        fy = min(max(ly / BLOCK_SIZE_M * (s - 1), 0.0), s - 1.0001)
        i, j = int(fx), int(fy)
        tx, ty = fx - i, fy - j
        v = self.values
        a, b = v[i * s + j], v[(i + 1) * s + j]
        c, d = v[i * s + j + 1], v[(i + 1) * s + j + 1]
        if tx >= ty:
            return a + (b - a) * tx + (d - b) * ty
        return a + (c - a) * ty + (d - c) * tx

    def height_at(self, lx: float, ly: float) -> float:
        """Ground height in metres (the server keeps characters HEIGHT_OFFSET_M above it)."""
        return self.raw_at(lx, ly) * HEIGHT_SCALE + HEIGHT_OFFSET_M


class TerrainReader:
    """Opens `client_cell_N.dat` files lazily from a DDO install folder."""

    def __init__(self, ddo_install_dir: Path) -> None:
        self.dir = Path(ddo_install_dir)
        self._archives: dict[int, object] = {}
        self._cache: dict[tuple[int, int, int], Optional[TerrainGrid]] = {}

    def _archive(self, region: int):
        if region not in self._archives:
            from .dat_reader import TurbineDatArchive

            path = self.dir / f"client_cell_{region}.dat"
            if not path.is_file():
                self._archives[region] = None
            else:
                arch = TurbineDatArchive(path)
                arch.__enter__()
                self._archives[region] = arch
        return self._archives[region]

    def grid(self, region: int, x: int, y: int) -> Optional[TerrainGrid]:
        key = (region, x, y)
        if key in self._cache:
            return self._cache[key]
        grid = None
        arch = self._archive(region)
        if arch is not None:
            entry = arch.find_entry(terrain_did(region, x, y))  # type: ignore[attr-defined]
            if entry is not None and entry.size >= 500:
                grid = parse_terrain_record(arch.read_entry_data(entry), region, x, y)  # type: ignore[attr-defined]
        self._cache[key] = grid
        return grid

    def regions_with_terrain(self, x: int, y: int) -> list[int]:
        return [r for r in REGIONS if self.grid(r, x, y) is not None]

    def close(self) -> None:
        for arch in self._archives.values():
            if arch is not None:
                try:
                    arch.__exit__(None, None, None)  # type: ignore[attr-defined]
                except Exception:
                    pass
        self._archives.clear()


def parse_terrain_record(data: bytes, region: int, x: int, y: int) -> Optional[TerrainGrid]:
    if len(data) < 16:
        return None
    count = struct.unpack_from("<I", data, 12)[0]
    side = int(round(count ** 0.5))
    if side * side != count or side < 2 or len(data) < 16 + 2 * count:
        return None
    return TerrainGrid(region, x, y, list(struct.unpack_from(f"<{count}H", data, 16)), side)


# --------------------------------------------------------------------------- gameplay use

_READER: Optional[TerrainReader] = None
_ZONE_CACHE: dict[str, Optional["ZoneTerrain"]] = {}

# A zone uses the region whose terrain the recorded positions sit on: enough of them on the ground
# (within 0.5 m) and almost none under it (outdoors nobody stands below the terrain).
MIN_ON_GROUND = 0.5  # the Harbor (44%) and House Cannith (35%) are mostly docks and raised streets
MAX_BELOW = 0.1
MIN_SAMPLES = 15


def configure(ddo_install_dir: Optional[Path]) -> None:
    """Point gameplay terrain at the player's DDO folder (call once at server start)."""
    global _READER
    if _READER is not None:
        _READER.close()
    _READER = TerrainReader(Path(ddo_install_dir)) if ddo_install_dir else None
    _ZONE_CACHE.clear()


class ZoneTerrain:
    """Ground height for one zone from its region's terrain."""

    def __init__(self, reader: TerrainReader, region: int, on_ground: float, below: float, samples: int) -> None:
        self.reader, self.region = reader, region
        self.on_ground, self.below, self.samples = on_ground, below, samples

    def height(self, cell_id: int, x: float, y: float) -> Optional[float]:
        """Ground height at a position given relative to the landblock in `cell_id` (x/y may run past
        the 160 m edge, as the server keeps one landblock per zone)."""
        bx, by = landblock_xy(cell_id)
        dx, dy = int(x // BLOCK_SIZE_M), int(y // BLOCK_SIZE_M)
        grid = self.reader.grid(self.region, (bx + dx) & 0xFF, (by + dy) & 0xFF)
        if grid is None:
            return None
        return grid.height_at(x - dx * BLOCK_SIZE_M, y - dy * BLOCK_SIZE_M)


def calibrate(reader: TerrainReader, ground_samples: list[tuple[int, float, float, float]]) -> Optional[ZoneTerrain]:
    """Pick the region whose terrain the recorded positions stand on; None if none fits."""
    pts = [(lb, x, y, z) for lb, x, y, z in ground_samples if is_outdoor(lb)]
    if len(pts) < MIN_SAMPLES:
        return None
    best: Optional[ZoneTerrain] = None
    for region in REGIONS:
        diffs = []
        for lb, x, y, z in pts:
            grid = reader.grid(region, *landblock_xy(lb))
            if grid is not None:
                diffs.append(z - grid.height_at(x, y))
        if len(diffs) < MIN_SAMPLES:
            continue
        on = sum(abs(d) < 0.5 for d in diffs) / len(diffs)
        below = sum(d < -0.5 for d in diffs) / len(diffs)
        if on < MIN_ON_GROUND or below > MAX_BELOW:
            continue
        if best is None or on > best.on_ground:
            best = ZoneTerrain(reader, region, on, below, len(diffs))
    return best


def zone_terrain(zone_slug: str, ground_samples: list[tuple[int, float, float, float]]) -> Optional[ZoneTerrain]:
    """Cached calibrated terrain for a zone (None without a DDO folder or a good match)."""
    if _READER is None:
        return None
    if zone_slug not in _ZONE_CACHE:
        try:
            _ZONE_CACHE[zone_slug] = calibrate(_READER, ground_samples)
        except Exception:  # unreadable dat file: fall back to the recorded-position estimate
            _ZONE_CACHE[zone_slug] = None
    return _ZONE_CACHE[zone_slug]

"""Reader for DDO's outdoor terrain records (client_cell_1..4.dat). Research stage: see docs/TERRAIN.md.

What is decoded (verified against the player's DDO install, 2026-12-03):

* `client_cell_N.dat` is region N. Each holds one record per landblock of a 255 x 255 grid with
  DID `0x80 0N XX YY` (`0x8002678b` = region 2, landblock X 0x67, Y 0x8b). Most are 54-57 byte
  placeholders; landblocks with terrain in that region are 1.5-20 KB (zlib-compressed).
* The landblock in a position block (`<u32 landblock>` in `03 40 05 .. 75` / `03 00 02 .. 53`) is
  `instance << 24 | Y << 16 | X << 8 | layout`, positions are local to the 160 m landblock, X grows
  east (x 160 -> 0 moves to X+1) and Y north. The top byte is an instance number, not geometry.
* A terrain record starts `<u32 did> <u32 0> <u32 0> <u32 1089>` followed by a 33 x 33 grid of u16
  (index = east_index * 33 + north_index, 5 m spacing). The second header word can instead
  reference a room record. The observed layers after the height grid include an optional second
  height grid, a 33 x 33 byte grid and a 17 x 17 word grid. Their gameplay meanings remain open.

Height: `value * 2000 / 65536` metres (u16 over 0-2000 m), each 5 m square split into two triangles
south-west to north-east. Verified against the real server's ground positions in region 1 (Korthos,
Stormreach, the House enclaves; see docs/TERRAIN.md). Region 2 holds a different map at some of the
same landblock numbers, so each zone picks the region its recorded positions stand on (`calibrate`).
Still unknown: the other sections of a terrain record and the compressed 99 x 99 `0x80 5N` tiles.
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .mopp import RootCut, read_root_cuts, verified_triangle_terminals

BLOCK_SIZE_M = 160.0
# Heights are u16 over 0-2000 m. Measured on the player's install (December 2026): with this scale
# and no fitting, 80-92% of the real server's ground positions in open landblocks are within 0.5 m
# (Korthos, Gatekeepers' Grove, Marketplace), with a constant +6 cm, and the misses are people on
# docks, roofs and stairs above the terrain, almost never below it.
HEIGHT_SCALE = 2000.0 / 65536.0
HEIGHT_OFFSET_M = 0.06
# Do not step up terrain faces steeper than 45 degrees on Shipwreck Shore.
SHORE_WALK_GRADE = 1.0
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


@dataclass(frozen=True)
class TerrainLayers:
    room_record_did: Optional[int]
    secondary_heights: Optional[tuple[int, ...]]
    vertex_bytes: bytes
    coarse_words: tuple[int, ...]
    trailing_offset: int
    extended_values: Optional[tuple[float, ...]] = None
    extended_payload: Optional[bytes] = None


def _read_terrain_extended(
    data: bytes, offset: int,
) -> Optional[tuple[tuple[float, ...], bytes, int]]:
    header_end = offset + 21
    if header_end > len(data) or data[offset] != 1:
        return None
    *values, size = struct.unpack_from("<4fI", data, offset + 1)
    end = header_end + size
    if end > len(data):
        return None
    return tuple(values), data[header_end:end], end


def parse_terrain_layers(data: bytes) -> Optional[TerrainLayers]:
    """Read the grids following the primary 33×33 height field."""
    height_count = 33 * 33
    offset = 16 + 2 * height_count
    if len(data) < offset + 4:
        return None
    did, room_did, reserved, count = struct.unpack_from("<4I", data)
    if did >> 20 != 0x800 or reserved or count != height_count:
        return None
    if room_did not in (0, did | 0x00200000):
        return None

    secondary = None
    extended_values = None
    extended_payload = None
    flag = data[offset]
    if flag in (0, 1):
        offset += 1
    if flag == 1:
        end = offset + 4 + 2 * height_count
        if end >= len(data) or struct.unpack_from("<I", data, offset)[0] != height_count:
            return None
        secondary = struct.unpack_from(f"<{height_count}H", data, offset + 4)
        if data[end] == 1:
            extra = _read_terrain_extended(data, end)
            if extra is None:
                return None
            extended_values, extended_payload, end = extra
            if end == len(data):
                return None
        offset = end
        if data[offset] in (0, 1):
            offset += 1

    byte_end = offset + 4 + height_count
    coarse_count = 17 * 17
    coarse_end = byte_end + 4 + 4 * coarse_count
    if coarse_end > len(data):
        return None
    if struct.unpack_from("<I", data, offset)[0] != height_count:
        return None
    if struct.unpack_from("<I", data, byte_end)[0] != coarse_count:
        return None
    coarse = struct.unpack_from(f"<{coarse_count}I", data, byte_end + 4)
    return TerrainLayers(
        room_did or None, secondary, data[offset + 4:byte_end], coarse, coarse_end,
        extended_values, extended_payload,
    )


@dataclass(frozen=True)
class TerrainMaterialLayer:
    material_key: int
    surface_did: Optional[int]
    flag: int
    first_index: int
    triangle_count: int
    first_vertex: int
    vertex_span: int

    @property
    def values(self) -> tuple[int, int, int, int]:
        return self.first_index, self.triangle_count, self.first_vertex, self.vertex_span


def parse_terrain_material_layers(
    data: bytes, terrain: TerrainLayers,
) -> Optional[tuple[list[TerrainMaterialLayer], int]]:
    """Read the counted material and surface table after the 17×17 grid."""
    return _read_terrain_material_layers(data, terrain.trailing_offset)


def _read_terrain_material_layers(data: bytes, start: int) -> Optional[tuple[list[TerrainMaterialLayer], int]]:
    row = struct.Struct("<IIB4H")
    if start + 4 > len(data):
        return None
    (count,) = struct.unpack_from("<I", data, start)
    start += 4
    end = start + count * row.size
    if end > len(data):
        return None
    layers = []
    for key, surface, flag, a, b, c, d in row.iter_unpack(data[start:end]):
        if (surface and surface >> 24 != 0x41) or flag not in (0, 1):
            return None
        layers.append(TerrainMaterialLayer(key, surface or None, flag, a, b, c, d))
    return layers, end


@dataclass(frozen=True)
class TerrainMaterialGeometry:
    triangle_indices: tuple[int, ...]
    tile_material_keys: tuple[int, ...]
    trailing_offset: int


def _terrain_array_count(data: bytes, offset: int) -> Optional[tuple[int, int]]:
    if offset >= len(data):
        return None
    lead = data[offset]
    if lead < 0x80:
        return lead, offset + 1
    if lead < 0xC0 and offset + 2 <= len(data):
        return ((lead & 0x3F) << 8) | data[offset + 1], offset + 2
    if data[offset:offset + 2] == b"\xc0\x00" and offset + 4 <= len(data):
        return struct.unpack_from("<H", data, offset + 2)[0], offset + 4
    return None


def parse_terrain_material_geometry(
    data: bytes, layers: list[TerrainMaterialLayer], offset: int,
) -> Optional[TerrainMaterialGeometry]:
    """Decode the triangle index buffer and the 32×32 material-key grid."""
    header = _terrain_array_count(data, offset)
    if header is None:
        return None
    count, start = header
    expected = max((row.first_index + 3 * row.triangle_count for row in layers), default=0)
    index_end = start + count * 2
    if count != expected or index_end > len(data):
        return None
    indices = struct.unpack_from(f"<{count}H", data, start)
    if any(index >= 33 * 33 for index in indices):
        return None

    header = _terrain_array_count(data, index_end)
    if header is None:
        return None
    count, start = header
    end = start + count * 2
    if count != (32 * 32 if layers else 0) or end > len(data):
        return None
    materials = struct.unpack_from(f"<{count}H", data, start)
    keys = {layer.material_key for layer in layers}
    if any(key not in keys for key in materials):
        return None
    return TerrainMaterialGeometry(indices, materials, end)


@dataclass(frozen=True)
class TerrainFooter:
    secondary_materials: Optional[list[TerrainMaterialLayer]]
    secondary_geometry: Optional[TerrainMaterialGeometry]
    extended_values: Optional[tuple[float, ...]]
    extended_payload: Optional[bytes]
    final_flag: Optional[int]


def parse_terrain_footer(
    data: bytes, terrain: TerrainLayers, geometry: TerrainMaterialGeometry,
) -> Optional[TerrainFooter]:
    """Read the optional second material set, extension, and final flag."""
    offset = geometry.trailing_offset
    if offset > len(data):
        return None
    materials = None
    secondary = None
    if terrain.secondary_heights is not None:
        table = _read_terrain_material_layers(data, offset)
        if table is None:
            return None
        materials, offset = table
        secondary = parse_terrain_material_geometry(data, materials, offset)
        if secondary is None:
            return None
        offset = secondary.trailing_offset
    values, payload = None, None
    if len(data) - offset > 1:
        extra = _read_terrain_extended(data, offset)
        if extra is None:
            return None
        values, payload, offset = extra
    tail = data[offset:]
    if tail not in (b"", b"\0", b"\1"):
        return None
    return TerrainFooter(materials, secondary, values, payload, tail[0] if tail else None)


@dataclass(frozen=True)
class TerrainCollisionTree:
    origin: tuple[float, float, float]
    scale: float
    root_cuts: tuple[RootCut, ...]
    terminal_ids: tuple[int, ...]


def terrain_terminal_cell(terminal_id: int) -> tuple[int, int]:
    """Return east and north indices for a collision terminal's grid square."""
    if not 0 <= terminal_id < 32 * 32 * 2:
        raise ValueError("Terrain collision terminal ID outside the grid")
    north, east = divmod(terminal_id // 2, 32)
    return east, north


def parse_terrain_collision_tree(
    values: tuple[float, ...], code: bytes,
) -> Optional[TerrainCollisionTree]:
    """Verify a terrain MOPP against the 2,048 triangles of a 32×32 grid."""
    if len(values) != 4 or not all(math.isfinite(v) for v in values) or values[3] <= 0:
        return None
    try:
        cuts, _ = read_root_cuts(code)
    except ValueError:
        return None
    if not cuts:
        return None
    terminals = verified_triangle_terminals(code, 32 * 32 * 2)
    if terminals is None:
        return None
    x, y, z, scale = values
    return TerrainCollisionTree((x, y, z), scale, cuts, terminals)


@dataclass(frozen=True)
class TerrainTile:
    did: int
    samples: bytes
    render_textures: tuple[int, ...]
    render_surfaces: tuple[int, ...]
    regional_record_did: int
    extra: bytes

    def sample_at(self, major: int, minor: int) -> tuple[int, tuple[float, float, float]]:
        """Return the sample word and three normal components in stored order."""
        if not (0 <= major < 99 and 0 <= minor < 99):
            raise IndexError("Terrain tile sample outside the 99×99 grid")
        block_east, east = divmod(major, 33)
        block_north, north = divmod(minor, 33)
        index = (block_east * 3 + block_north) * 1089 + east * 33 + north
        value, a, b, c = struct.unpack_from("<HBBB", self.samples, index * 5)
        return value, tuple((component - 127.5) / 127.5 for component in (a, b, c))


def parse_terrain_tile(data: bytes) -> Optional[TerrainTile]:
    """Decode a 99×99 tile with its trailing regional and render references."""
    sample_end = 8 + 99 * 99 * 5
    if len(data) < sample_end + 24:
        return None
    did, count = struct.unpack_from("<II", data)
    region = (did >> 16) & 0xF
    if did >> 20 != 0x805 or region not in REGIONS or count != 99 * 99:
        return None
    texture, texture_alt, surface, surface_alt, extra_texture, regional = struct.unpack_from(
        "<6I", data, len(data) - 24
    )
    if regional >> 16 != 0x2700 + region or texture >> 24 != 0x40 or surface >> 24 != 0x41:
        return None
    textures = tuple(value for value in (texture, texture_alt, extra_texture) if value)
    surfaces = tuple(value for value in (surface, surface_alt) if value)
    if any(value >> 24 != 0x40 for value in textures) or any(value >> 24 != 0x41 for value in surfaces):
        return None
    return TerrainTile(did, data[8:sample_end], textures, surfaces, regional, data[sample_end:-24])


@dataclass(frozen=True)
class TileLandblockBounds:
    sample_count: int
    bounds: tuple[float, ...]
    flags: int
    lod_ranges: tuple[tuple[int, int], ...]
    next_sample_index: int


@dataclass(frozen=True)
class TerrainTileInstance:
    companion_key: int
    east: float
    up: float
    north: float
    scale: float
    extra_value: float
    flags: int


@dataclass(frozen=True)
class TerrainTileDetails:
    landblocks: tuple[TileLandblockBounds, ...]
    bounds: tuple[float, ...]
    block_size: float
    tagged_heights: tuple[tuple[int, float], ...]
    instances: tuple[TerrainTileInstance, ...]


def _read_tile_bounds(data: bytes, offset: int) -> tuple[tuple[TileLandblockBounds, ...], tuple[float, ...]]:
    rows = []
    for index in range(9):
        count, *box, flags, a, b, c, d, e, f, g, h, next_index = struct.unpack_from(
            "<I6fH9I", data, offset + 8 + index * 66
        )
        rows.append(TileLandblockBounds(count, tuple(box), flags, ((a, b), (c, d), (e, f), (g, h)), next_index))
    return tuple(rows), struct.unpack_from("<6f", data, offset + 598)


def _read_tile_details(data: bytes, offset: int, size_offset: int) -> Optional[TerrainTileDetails]:
    if size_offset + 9 > len(data):
        return None
    rows, bounds = _read_tile_bounds(data, offset)
    size, count = struct.unpack_from("<fB", data, size_offset)
    height_start = size_offset + 5
    height_end = height_start + count * 5
    if size != BLOCK_SIZE_M or height_end + 4 > len(data):
        return None
    heights = tuple(struct.iter_unpack("<Bf", data[height_start:height_end]))
    (instance_count,) = struct.unpack_from("<I", data, height_end)
    instance_start = height_end + 4
    if instance_start + instance_count * 23 != len(data):
        return None
    instances = tuple(TerrainTileInstance(*row) for row in struct.iter_unpack("<H5fB", data[instance_start:]))
    return TerrainTileDetails(rows, bounds, size, heights, instances)


@dataclass(frozen=True)
class TerrainTileMetadata:
    primary_landblocks: tuple[TileLandblockBounds, ...]
    primary_bounds: tuple[float, ...]
    details: TerrainTileDetails
    second_samples: Optional[bytes]


def parse_terrain_tile_metadata(tile: TerrainTile) -> Optional[TerrainTileMetadata]:
    """Read a tile's bounds, LOD index ranges and optional second sample layer."""
    data = tile.extra
    if len(data) < 632 or data[:8] != bytes(8):
        return None
    flag = data[622]
    second = None
    if flag == 0:
        details = _read_tile_details(data, 0, 623)
        if details is None:
            return None
        return TerrainTileMetadata(details.landblocks, details.bounds, details, second)
    if flag != 1:
        return None
    (count,) = struct.unpack_from("<I", data, 623)
    second_end = 627 + count * 5
    if count > 9801 or count % 1089 or second_end + 631 > len(data):
        return None
    second = data[627:second_end]
    rows, bounds = _read_tile_bounds(data, 0)
    details = _read_tile_details(data, second_end, second_end + 622)
    if details is None or sum(row.sample_count for row in details.landblocks) != count:
        return None
    return TerrainTileMetadata(rows, bounds, details, second)


@dataclass(frozen=True)
class RegionalTileEntry:
    key: int
    index: int
    values: tuple[float, float]


@dataclass(frozen=True)
class RegionalTileRecord:
    did: int
    entries: tuple[RegionalTileEntry, ...]
    render_textures: tuple[int, ...]
    values: tuple[float, float]


def parse_regional_tile_record(data: bytes) -> Optional[RegionalTileRecord]:
    """Read the counted entries and render links in the 0x27 tile companion."""
    row = struct.Struct("<IHff")
    if len(data) < 22:
        return None
    did, version, count = struct.unpack_from("<IBB", data)
    end = 6 + count * row.size
    if did >> 24 != 0x27 or version != 1 or end + 16 != len(data):
        return None
    first, second, a, b = struct.unpack_from("<IIff", data, end)
    textures = tuple(did for did in (first, second) if did)
    if any(did >> 24 != 0x40 for did in textures):
        return None
    entries = tuple(RegionalTileEntry(key, index, (x, y)) for key, index, x, y in row.iter_unpack(data[6:end]))
    return RegionalTileRecord(did, entries, textures, (a, b))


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

    def clip_shore_move(
        self, cell_id: int, x: float, y: float, z: float, dx: float, dy: float,
    ) -> tuple[float, float]:
        """Stop at steep uphill terrain faces, retaining movement along the face."""
        here = self.height(cell_id, x, y)
        if here is None:
            return dx, dy

        def blocked(step_x: float, step_y: float) -> bool:
            there = self.height(cell_id, x + step_x, y + step_y)
            return (
                there is not None
                and there > z - HEIGHT_OFFSET_M + 0.001
                and there - here > SHORE_WALK_GRADE * math.hypot(step_x, step_y)
            )

        if not blocked(dx, dy):
            return dx, dy
        if abs(dx) >= abs(dy) and dx and not blocked(dx, 0):
            return dx, 0.0
        if dy and not blocked(0, dy):
            return 0.0, dy
        if dx and not blocked(dx, 0):
            return dx, 0.0
        return 0.0, 0.0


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

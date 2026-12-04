"""Room meshes (0x01xxxxxx "CellMesh" records in client_general.dat) and dungeon floors.

The first part of a room mesh is its collision shell, in the room's own frame (metres):

    u32 did, u8 flags (1), packed vertex count, vertices (3 x f32),
    packed triangle count, triangles (3 x u16 vertex index), then the render data (not decoded).

A flat 7.5 m floor tile is 5 vertices and 4 triangles at z = 0; a furnished room has hundreds.
Triangle winding isn't consistent, so a floor is any triangle whose normal is near vertical.

`DungeonFloor` places every room's shell at the room's origin and rotation (from envcells.py) and
answers "what floor is under this point", the dungeon counterpart of terrain.py.
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

from .envcells import EnvCell

FLOOR_MIN_NZ = 0.7  # |normal z| at least this (slopes up to ~45 degrees are walkable)
WALL_MAX_NZ = 0.3  # |normal z| below this is a wall
BODY_HEIGHTS = (0.7, 1.4)  # where a moving body is tested against walls, metres above its feet


def _segment_hits_triangle(p, q, tri) -> bool:
    """Does the segment p->q cross triangle tri (Moller-Trumbore)?"""
    a, b, c = tri
    dx, dy, dz = q[0] - p[0], q[1] - p[1], q[2] - p[2]
    e1 = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
    e2 = (c[0] - a[0], c[1] - a[1], c[2] - a[2])
    h = (dy * e2[2] - dz * e2[1], dz * e2[0] - dx * e2[2], dx * e2[1] - dy * e2[0])
    det = e1[0] * h[0] + e1[1] * h[1] + e1[2] * h[2]
    if abs(det) < 1e-12:
        return False
    inv = 1.0 / det
    s = (p[0] - a[0], p[1] - a[1], p[2] - a[2])
    u = inv * (s[0] * h[0] + s[1] * h[1] + s[2] * h[2])
    if u < 0.0 or u > 1.0:
        return False
    qv = (s[1] * e1[2] - s[2] * e1[1], s[2] * e1[0] - s[0] * e1[2], s[0] * e1[1] - s[1] * e1[0])
    v = inv * (dx * qv[0] + dy * qv[1] + dz * qv[2])
    if v < 0.0 or u + v > 1.0:
        return False
    t = inv * (e2[0] * qv[0] + e2[1] * qv[1] + e2[2] * qv[2])
    return 0.0 <= t <= 1.0


def _packed(data: bytes, pos: int) -> tuple[int, int]:
    v = data[pos]
    pos += 1
    if v & 0x80:
        v = ((v & 0x7F) << 8) | data[pos]
        pos += 1
    return v, pos


@dataclass
class CellMesh:
    did: int
    vertices: list[tuple[float, float, float]]
    triangles: list[tuple[int, int, int]]


def parse_cellmesh(data: bytes) -> Optional[CellMesh]:
    """The collision shell of a room mesh, or None if the record has another layout."""
    try:
        (did,) = struct.unpack_from("<I", data, 0)
        if data[4] != 1:
            return None
        nv, pos = _packed(data, 5)
        verts = [struct.unpack_from("<3f", data, pos + 12 * i) for i in range(nv)]
        pos += 12 * nv
        nt, pos = _packed(data, pos)
        tris = [struct.unpack_from("<3H", data, pos + 6 * i) for i in range(nt)]
    except (struct.error, IndexError):
        return None
    if any(max(t) >= nv for t in tris) or any(abs(c) > 1000 for v in verts for c in v):
        return None
    return CellMesh(did, verts, tris)


def _rotate(q: tuple[float, float, float, float], v: tuple[float, float, float]) -> tuple[float, float, float]:
    w, x, y, z = q
    vx, vy, vz = v
    # v' = q v q*, expanded
    tx = 2 * (y * vz - z * vy)
    ty = 2 * (z * vx - x * vz)
    tz = 2 * (x * vy - y * vx)
    return (vx + w * tx + (y * tz - z * ty), vy + w * ty + (z * tx - x * tz), vz + w * tz + (x * ty - y * tx))


@dataclass
class _Tri:
    ax: float
    ay: float
    az: float
    bx: float
    by: float
    bz: float
    cx: float
    cy: float
    cz: float
    minx: float
    maxx: float
    miny: float
    maxy: float

    def z_at(self, x: float, y: float) -> Optional[float]:
        d = (self.by - self.cy) * (self.ax - self.cx) + (self.cx - self.bx) * (self.ay - self.cy)
        if abs(d) < 1e-9:
            return None
        l1 = ((self.by - self.cy) * (x - self.cx) + (self.cx - self.bx) * (y - self.cy)) / d
        l2 = ((self.cy - self.ay) * (x - self.cx) + (self.ax - self.cx) * (y - self.cy)) / d
        l3 = 1 - l1 - l2
        eps = -1e-4
        if l1 < eps or l2 < eps or l3 < eps:
            return None
        return l1 * self.az + l2 * self.bz + l3 * self.cz


class DungeonFloor:
    """Walkable triangles of one dungeon block, in the block's frame, bucketed on a 7.5 m grid."""

    GRID = 7.5

    def __init__(self) -> None:
        self._buckets: dict[tuple[int, int], list[_Tri]] = {}
        self._walls: dict[tuple[int, int], list[tuple[tuple[float, float, float], ...]]] = {}
        self.rooms = 0
        self.missing_meshes: set[int] = set()

    @classmethod
    def build(cls, rooms: Iterable[EnvCell], meshes: dict[int, CellMesh]) -> "DungeonFloor":
        floor = cls()
        for room in rooms:
            mesh = meshes.get(room.mesh_did)
            if mesh is None:
                floor.missing_meshes.add(room.mesh_did)
                continue
            floor.add_room(room, mesh)
        return floor

    def add_room(self, room: EnvCell, mesh: CellMesh) -> None:
        self.rooms += 1
        world = []
        for v in mesh.vertices:
            rx, ry, rz = _rotate(room.rotation, v)
            world.append((rx + room.x, ry + room.y, rz + room.z))
        for i, j, k in mesh.triangles:
            a, b, c = world[i], world[j], world[k]
            ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
            wx, wy, wz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
            nx, ny, nz = uy * wz - uz * wy, uz * wx - ux * wz, ux * wy - uy * wx
            length = math.sqrt(nx * nx + ny * ny + nz * nz)
            if length < 1e-9:
                continue
            if abs(nz) / length < WALL_MAX_NZ:
                g = self.GRID
                for gx in range(math.floor(min(a[0], b[0], c[0]) / g), math.floor(max(a[0], b[0], c[0]) / g) + 1):
                    for gy in range(math.floor(min(a[1], b[1], c[1]) / g), math.floor(max(a[1], b[1], c[1]) / g) + 1):
                        self._walls.setdefault((gx, gy), []).append((a, b, c))
            if abs(nz) / length < FLOOR_MIN_NZ:
                continue
            tri = _Tri(*a, *b, *c, min(a[0], b[0], c[0]), max(a[0], b[0], c[0]),
                       min(a[1], b[1], c[1]), max(a[1], b[1], c[1]))
            g = self.GRID
            for gx in range(math.floor(tri.minx / g), math.floor(tri.maxx / g) + 1):
                for gy in range(math.floor(tri.miny / g), math.floor(tri.maxy / g) + 1):
                    self._buckets.setdefault((gx, gy), []).append(tri)

    def heights(self, x: float, y: float) -> list[float]:
        """Every floor height under (x, y), lowest first."""
        key = (math.floor(x / self.GRID), math.floor(y / self.GRID))
        out = []
        for tri in self._buckets.get(key, ()):
            if tri.minx - 1e-3 <= x <= tri.maxx + 1e-3 and tri.miny - 1e-3 <= y <= tri.maxy + 1e-3:
                z = tri.z_at(x, y)
                if z is not None:
                    out.append(z)
        return sorted(out)

    def wall_between(self, x0: float, y0: float, x1: float, y1: float, z: float, reach: float = 0.3) -> bool:
        """Would moving from (x0, y0) to (x1, y1) with feet at z pass through a wall? The move is
        extended by `reach` (the body's radius) so a body stops short of the wall."""
        length = math.hypot(x1 - x0, y1 - y0)
        if length < 1e-6 or not self._walls:
            return False
        ex, ey = x1 + (x1 - x0) / length * reach, y1 + (y1 - y0) / length * reach
        g = self.GRID
        keys = {(math.floor(x / g), math.floor(y / g)) for x, y in ((x0, y0), (ex, ey), ((x0 + ex) / 2, (y0 + ey) / 2))}
        for key in keys:
            for tri in self._walls.get(key, ()):
                for hgt in BODY_HEIGHTS:
                    if _segment_hits_triangle((x0, y0, z + hgt), (ex, ey, z + hgt), tri):
                        return True
        return False

    def floor_below(self, x: float, y: float, z: float, step: float = 0.6) -> Optional[float]:
        """Highest floor at most `step` above z (so stairs and small ledges count), else None."""
        best = None
        for h in self.heights(x, y):
            if h <= z + step:
                best = h
        return best


def load_meshes(folder: Path | str) -> dict[int, CellMesh]:
    """Room meshes from a folder of <did>.bin files (as saved by dat_survey.py)."""
    out = {}
    for path in Path(folder).glob("01*.bin"):
        mesh = parse_cellmesh(path.read_bytes())
        if mesh is not None:
            out[mesh.did] = mesh
    return out


# --- Dungeon floors for the server ------------------------------------------------------------

FLOOR_OFFSET_M = 0.055  # players stand this far above the mesh floor (as with terrain)
MIN_SAMPLES = 10
MIN_ON_FLOOR = 0.5


def dungeon_block_did(region: int, cell_id: int) -> int:
    """Room-record id for a dungeon position's landblock word (bytes 1 and 2 of the word)."""
    return 0x80000000 | ((0x20 | region) << 16) | (((cell_id >> 8) & 0xFF) << 8) | ((cell_id >> 16) & 0xFF)


class DungeonReader:
    """Reads rooms from client_cell_N.dat and room meshes from client_general.dat, with caches."""

    def __init__(self, ddo_install_dir: Path) -> None:
        self.dir = Path(ddo_install_dir)
        self._archives: dict[str, object] = {}
        self._meshes: dict[int, Optional[CellMesh]] = {}

    def _archive(self, name: str):
        if name not in self._archives:
            from .dat_reader import TurbineDatArchive

            path = self.dir / name
            arch = None
            if path.is_file():
                arch = TurbineDatArchive(path)
                arch.__enter__()
            self._archives[name] = arch
        return self._archives[name]

    def rooms(self, region: int, cell_id: int) -> list[EnvCell]:
        from .envcells import parse_envcells

        arch = self._archive(f"client_cell_{region}.dat")
        if arch is None:
            return []
        entry = arch.find_entry(dungeon_block_did(region, cell_id))  # type: ignore[attr-defined]
        if entry is None:
            return []
        return parse_envcells(arch.read_entry_data(entry), region)  # type: ignore[attr-defined]

    def mesh(self, did: int) -> Optional[CellMesh]:
        if did not in self._meshes:
            mesh = None
            arch = self._archive("client_general.dat")
            if arch is not None:
                entry = arch.find_entry(did)  # type: ignore[attr-defined]
                if entry is not None:
                    mesh = parse_cellmesh(arch.read_entry_data(entry))  # type: ignore[attr-defined]
            self._meshes[did] = mesh
        return self._meshes[did]

    def floor(self, region: int, cell_id: int) -> Optional[DungeonFloor]:
        rooms = self.rooms(region, cell_id)
        if not rooms:
            return None
        meshes = {}
        for did in {r.mesh_did for r in rooms}:
            m = self.mesh(did)
            if m is not None:
                meshes[did] = m
        return DungeonFloor.build(rooms, meshes)

    def close(self) -> None:
        for arch in self._archives.values():
            if arch is not None:
                try:
                    arch.__exit__(None, None, None)  # type: ignore[attr-defined]
                except Exception:
                    pass
        self._archives.clear()


class ZoneDungeon:
    """Floor height inside one dungeon or interior."""

    def __init__(self, floor: DungeonFloor, region: int, on_floor: float, samples: int) -> None:
        self.floor, self.region, self.on_floor, self.samples = floor, region, on_floor, samples

    def height(self, x: float, y: float, z_ref: float) -> Optional[float]:
        h = self.floor.floor_below(x, y, z_ref)
        return None if h is None else h + FLOOR_OFFSET_M

    def clip_move(self, x: float, y: float, z: float, dx: float, dy: float) -> tuple[float, float]:
        """The part of a step (dx, dy) that doesn't go through a wall: the whole step, or a slide
        along one axis, or nothing."""
        wall = self.floor.wall_between
        if not wall(x, y, x + dx, y + dy, z):
            return dx, dy
        if dx and not wall(x, y, x + dx, y, z):
            return dx, 0.0
        if dy and not wall(x, y, x, y + dy, z):
            return 0.0, dy
        return 0.0, 0.0


def calibrate_dungeon(reader: DungeonReader, cell_id: int,
                      samples: list[tuple[float, float, float]]) -> Optional[ZoneDungeon]:
    """Pick the region whose rooms the recorded positions (x, y, z) stand on; None if none fits."""
    if len(samples) < MIN_SAMPLES:
        return None
    best: Optional[ZoneDungeon] = None
    for region in (1, 2, 3, 4):
        floor = reader.floor(region, cell_id)
        if floor is None:
            continue
        on = sum(1 for x, y, z in samples
                 if (h := floor.floor_below(x, y, z + 0.3)) is not None and abs(z - h - FLOOR_OFFSET_M) < 0.25)
        frac = on / len(samples)
        if frac >= MIN_ON_FLOOR and (best is None or frac > best.on_floor):
            best = ZoneDungeon(floor, region, frac, len(samples))
    return best


_READER: Optional[DungeonReader] = None
_ZONE_CACHE: dict[str, Optional[ZoneDungeon]] = {}


def configure(ddo_install_dir: Optional[Path]) -> None:
    """Point dungeon floors at the player's DDO folder (call once at server start)."""
    global _READER
    if _READER is not None:
        _READER.close()
    _READER = DungeonReader(Path(ddo_install_dir)) if ddo_install_dir else None
    _ZONE_CACHE.clear()


def zone_dungeon(zone_slug: str, cell_id: int, samples: list[tuple[float, float, float]]) -> Optional[ZoneDungeon]:
    """Cached calibrated floors for a dungeon zone (None outdoors, without a DDO folder or a fit)."""
    if _READER is None or (cell_id & 0xFF) != 0x5F:
        return None
    if zone_slug not in _ZONE_CACHE:
        try:
            _ZONE_CACHE[zone_slug] = calibrate_dungeon(_READER, cell_id, samples)
        except Exception:
            _ZONE_CACHE[zone_slug] = None
    return _ZONE_CACHE[zone_slug]

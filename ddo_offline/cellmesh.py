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
WALL_MAX_NZ = 0.68  # |normal z| below this is a solid wall (closes the 0.3..0.7 gap on sloped rocks/obstacles)
BODY_HEIGHTS = (0.35, 0.85, 1.45)  # where a moving body is tested against walls, metres above its feet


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


def parse_physics_mesh(data: bytes) -> Optional[CellMesh]:
    """A 0x66 physics mesh (client_general.dat): the collision shape of an object.

    Same encoding as a room shell without the header: packed vertex count, vertices (3 x f32),
    packed triangle count, triangles (3 x u16), then a Havok MOPP spatial tree. All 8,255 records
    in the 2026-12 client parse this way; an object reaches its mesh through entity desc (0x47) ->
    visual desc (0x1f) -> setup (0x04, `physics_mesh_did`).
    """
    try:
        nv, pos = _packed(data, 0)
        verts = [struct.unpack_from("<3f", data, pos + 12 * i) for i in range(nv)]
        pos += 12 * nv
        nt, pos = _packed(data, pos)
        tris = [struct.unpack_from("<3H", data, pos + 6 * i) for i in range(nt)]
    except (struct.error, IndexError):
        return None
    if not nv or not nt or any(max(t) >= nv for t in tris):
        return None
    return CellMesh(0, verts, tris)


@dataclass(frozen=True)
class PhysicsMeshFull:
    vertices: tuple[tuple[float, float, float], ...]
    triangles: tuple[tuple[int, int, int], ...]
    mopp_origin: Optional[tuple[float, float, float]]
    mopp_scale: Optional[float]
    mopp_code: bytes
    trailing_marker: int


def parse_physics_mesh_full(data: bytes) -> Optional[PhysicsMeshFull]:
    """Decode a 0x66 physics mesh end-to-end, including its Havok MOPP spatial payload."""
    try:
        nv, pos = _packed(data, 0)
        verts_end = pos + 12 * nv
        if verts_end >= len(data):
            return None
        verts = tuple(struct.iter_unpack("<3f", data[pos:verts_end]))
        nt, pos = _packed(data, verts_end)
        tris_end = pos + 6 * nt
        if tris_end >= len(data):
            return None
        tris = tuple(struct.iter_unpack("<3H", data[pos:tris_end]))
        if any(max(t) >= nv for t in tris):
            return None
        pos = tris_end
        has_mopp = data[pos]
        pos += 1
        if has_mopp not in (0, 1):
            return None
        origin: Optional[tuple[float, float, float]] = None
        scale: Optional[float] = None
        code = b""
        if has_mopp:
            if pos + 20 > len(data):
                return None
            ox, oy, oz, scale, mlen = struct.unpack_from("<4fI", data, pos)
            pos += 20
            if pos + mlen > len(data):
                return None
            origin = (ox, oy, oz)
            code = data[pos : pos + mlen]
            pos += mlen
        trailing_marker = 0
        if pos + 1 == len(data) and data[pos] == 1:
            trailing_marker = 1
            pos += 1
        if pos != len(data):
            return None
        return PhysicsMeshFull(verts, tris, origin, scale, code, trailing_marker)
    except (struct.error, IndexError):
        return None


def physics_mesh_did(setup_tail: bytes) -> Optional[int]:
    """The 0x66 physics mesh a setup (0x04) names, if any (8,086 of 14,734 setups have one)."""
    if len(setup_tail) >= 21 and setup_tail[16] == 0 and setup_tail[20] == 0x66:
        return struct.unpack_from("<I", setup_tail, 17)[0]
    return None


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
        self.add_shape(mesh, room.rotation, (room.x, room.y, room.z))

    def add_shape(self, mesh: CellMesh, rotation: tuple[float, float, float, float],
                  origin: tuple[float, float, float], scale: tuple[float, float, float] = (1.0, 1.0, 1.0)) -> None:
        """Add a collision mesh placed at `origin` with `rotation` (w, x, y, z) and `scale`."""
        sx, sy, sz = scale
        world = []
        for vx, vy, vz in mesh.vertices:
            rx, ry, rz = _rotate(rotation, (vx * sx, vy * sy, vz * sz))
            world.append((rx + origin[0], ry + origin[1], rz + origin[2]))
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

    def wall_between(self, x0: float, y0: float, x1: float, y1: float, z: float, reach: float = 0.45) -> bool:
        """Would moving from (x0, y0) to (x1, y1) with feet at z pass through a wall?

        Tests a forward-extended ray plus left/right shoulder rays (±0.25 m) so a player cannot
        corner-clip or force-push diagonally through thin or sloped dungeon walls.
        """
        length = math.hypot(x1 - x0, y1 - y0)
        if length < 1e-6 or not self._walls:
            return False
        ux, uy = (x1 - x0) / length, (y1 - y0) / length
        ex, ey = x1 + ux * reach, y1 + uy * reach
        px, py = -uy * 0.25, ux * 0.25
        rays = (
            (x0, y0, ex, ey),
            (x0 + px, y0 + py, ex + px, ey + py),
            (x0 - px, y0 - py, ex - px, ey - py),
        )
        g = self.GRID
        keys = set()
        for sx, sy, tx, ty in rays:
            for x, y in ((sx, sy), (tx, ty), ((sx + tx) / 2, (sy + ty) / 2)):
                keys.add((math.floor(x / g), math.floor(y / g)))
        for key in keys:
            for tri in self._walls.get(key, ()):
                for hgt in BODY_HEIGHTS:
                    for sx, sy, tx, ty in rays:
                        if _segment_hits_triangle((sx, sy, z + hgt), (tx, ty, z + hgt), tri):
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

    def placed(self, region: int, cell_id: int, prop_defs: Optional[dict] = None) -> list:
        """Objects placed in the block (see placed_objects.py)."""
        from .placed_objects import parse_placed_objects

        arch = self._archive(f"client_cell_{region}.dat")
        if arch is None:
            return []
        did = dungeon_block_did(region, cell_id)
        entry = arch.find_entry(did)  # type: ignore[attr-defined]
        if entry is None:
            return []
        return parse_placed_objects(arch.read_entry_data(entry), did, prop_defs)  # type: ignore[attr-defined]

    def _record(self, file: str, did: int) -> Optional[bytes]:
        arch = self._archive(file)
        if arch is None:
            return None
        entry = arch.find_entry(did)  # type: ignore[attr-defined]
        return arch.read_entry_data(entry) if entry is not None else None  # type: ignore[attr-defined]

    def object_shape(self, entity_desc: int) -> Optional[CellMesh]:
        """Collision mesh of a placed object's entity desc (0x47 -> 0x1f -> 0x04 -> 0x66)."""
        cache = self.__dict__.setdefault("_shapes", {})
        if entity_desc in cache:
            return cache[entity_desc]
        shape = None
        try:
            from .gamelogic_records import parse_entity_desc
            from .graphics_records import parse_setup, visual_desc_setups

            raw = self._record("client_gamelogic.dat", entity_desc)
            desc = parse_entity_desc(raw, {}) if raw else None
            vraw = self._record("client_general.dat", desc.visual_desc) if desc and desc.visual_desc else None
            for setup_did in visual_desc_setups(vraw) if vraw else []:
                sraw = self._record("client_general.dat", setup_did)
                mdid = physics_mesh_did(parse_setup(sraw).tail) if sraw else None
                mraw = self._record("client_general.dat", mdid) if mdid else None
                shape = parse_physics_mesh(mraw) if mraw else None
                if shape is not None:
                    break
        except Exception:
            shape = None
        cache[entity_desc] = shape
        return shape

    def add_placed_shapes(self, floor: "DungeonFloor", region: int, cell_id: int, prop_defs: dict,
                          *, include=None) -> int:
        """Add the collision of every placed object (decks, crates, invisible walls) to `floor`.
        Walls only meant for monsters (`monsterwall`) are left out."""
        added = 0
        for obj in self.placed(region, cell_id, prop_defs):
            if include is not None and not include(obj):
                continue
            if "monster" in obj.name.lower():
                continue
            shape = self.object_shape(obj.entity_desc)
            if shape is None:
                continue
            scale = obj.properties.get("Physics_AdjustableScale") or (1.0, 1.0, 1.0)
            try:
                scale = tuple(float(v) for v in scale)[:3]
            except (TypeError, ValueError):
                scale = (1.0, 1.0, 1.0)
            floor.add_shape(shape, obj.rotation, obj.position, scale)  # type: ignore[arg-type]
            added += 1
        floor.objects = getattr(floor, "objects", 0) + added
        return added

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
        # Patrol routes placed by the designers: lists of (x, y, z) waypoints (see placed_objects).
        self.patrols: list[list[tuple[float, float, float]]] = []

    def height(self, x: float, y: float, z_ref: float) -> Optional[float]:
        h = self.floor.floor_below(x, y, z_ref)
        return None if h is None else h + FLOOR_OFFSET_M

    def clip_move(
        self, x: float, y: float, z: float, dx: float, dy: float, *, airborne: bool = False
    ) -> tuple[float, float]:
        """The part of a step (dx, dy) that doesn't go through a wall or off walkable dungeon floor:
        the whole step, a slide along one axis, or nothing."""
        on_floor_now = (not airborne) and (self.floor.floor_below(x, y, z + 0.6) is not None)

        def _blocked(nx: float, ny: float) -> bool:
            if self.floor.wall_between(x, y, nx, ny, z):
                return True
            if on_floor_now and self.floor.floor_below(nx, ny, z + 0.6) is None:
                return True
            return False

        if not _blocked(x + dx, y + dy):
            return dx, dy
        if dx and not _blocked(x + dx, y):
            return dx, 0.0
        if dy and not _blocked(x, y + dy):
            return 0.0, dy
        return 0.0, 0.0


def calibrate_dungeon(reader: DungeonReader, cell_id: int,
                      samples: list[tuple[float, float, float]]) -> Optional[ZoneDungeon]:
    """Pick the region whose rooms the recorded positions (x, y, z) stand on; None if none fits."""
    if len(samples) < MIN_SAMPLES:
        return None
    best: Optional[ZoneDungeon] = None

    def fit(floor: DungeonFloor) -> float:
        on = sum(1 for x, y, z in samples
                 if (h := floor.floor_below(x, y, z + 0.3)) is not None and abs(z - h - FLOOR_OFFSET_M) < 0.25)
        return on / len(samples)

    defs = None
    for region in (1, 2, 3, 4):
        floor = reader.floor(region, cell_id)
        if floor is None:
            continue
        frac = fit(floor)
        if frac < MIN_ON_FLOOR:
            # Halls built from placed objects (the Hall of Heroes: 0% on its room boxes, 73% once
            # its 755 placed collision shapes are added) only fit with those shapes.
            if defs is None:
                from .templates import property_definitions

                defs = property_definitions()
            if defs and reader.add_placed_shapes(floor, region, cell_id, defs):
                frac = fit(floor)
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


def load_patrols(reader: DungeonReader, region: int, cell_id: int) -> list[list[tuple[float, float, float]]]:
    """Patrol routes (at least two nodes) placed in a dungeon block."""
    from .placed_objects import patrol_routes
    from .templates import property_definitions

    defs = property_definitions()
    if not defs:
        return []
    objs = reader.placed(region, cell_id, defs)
    return [[o.position for o in route] for route in patrol_routes(objs) if len(route) >= 2]


def zone_dungeon(zone_slug: str, cell_id: int, samples: list[tuple[float, float, float]]) -> Optional[ZoneDungeon]:
    """Cached calibrated floors for a dungeon zone (None outdoors, without a DDO folder or a fit)."""
    if _READER is None or (cell_id & 0xFF) != 0x5F:
        return None
    if zone_slug not in _ZONE_CACHE:
        try:
            zd = calibrate_dungeon(_READER, cell_id, samples)
            if zd is not None:
                zd.patrols = load_patrols(_READER, zd.region, cell_id)
                from .templates import property_definitions

                defs = property_definitions()
                if defs and not getattr(zd.floor, "objects", 0):
                    # Placed objects (decks, crates) can add floors; keep them only if the recorded
                    # positions fit at least as well with them.
                    trial = _READER.floor(zd.region, cell_id)
                    if trial is not None and _READER.add_placed_shapes(trial, zd.region, cell_id, defs):
                        on = sum(1 for x, y, z in samples if (h := trial.floor_below(x, y, z + 0.3)) is not None
                                 and abs(z - h - FLOOR_OFFSET_M) < 0.25) / max(1, len(samples))
                        if on >= MIN_ON_FLOOR and on >= zd.on_floor - 0.05:
                            zd.floor, zd.on_floor = trial, on
                if zone_slug == "the_grotto_dungeon" and defs and not getattr(zd.floor, "objects", 0):
                    # The zone-wide fit can reject scenery because of unrelated rooms. These
                    # local walkway and ledge meshes are the actual upper platform in cells 6–8.
                    _READER.add_placed_shapes(
                        zd.floor, zd.region, cell_id, defs,
                        include=lambda obj: (
                            obj.name.startswith("st_ca_lava_platform_")
                            and abs(obj.position[0]) < 20 and 15 < obj.position[1] < 40
                            and -196 < obj.position[2] < -187
                        ),
                    )
            _ZONE_CACHE[zone_slug] = zd
        except Exception:
            _ZONE_CACHE[zone_slug] = None
    return _ZONE_CACHE[zone_slug]

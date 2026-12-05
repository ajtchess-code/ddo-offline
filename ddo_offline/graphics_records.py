"""Graphics, animation and sound records (client_general.dat, client_anim.dat).

| Range      | What                         | Reader                     | Checked on            |
|------------|------------------------------|----------------------------|-----------------------|
| 0x2aXXXXXX | sound info                   | parse_sound_info           | all 28,519            |
| 0x31XXXXXX | material instance            | parse_material_instance    | 6,498 of 6,509        |
| 0x40XXXXXX | render texture (mip levels)  | parse_render_texture       | 25,492 of 25,666      |
| 0x04XXXXXX | setup: Havok skeleton + tail | parse_setup                | all 14,734            |
| 0x05XXXXXX | animation: header + Havok    | parse_animation            | 1,752 of 1,848 sample |
| 0x06XXXXXX | mesh material references     | parse_mesh_header          | all 1,971 mesh records |
| 0x1fXXXXXX | visual description           | visual_desc_setups (links) | layout differs from AC2 |
| 0x801NXXYY | regional map-block metadata   | parse_map_block            | all 260,100 map blocks |

Setups and animations embed Havok 2011 tagfiles (`havok_tagfile.py`): skeletons are
`hkaSkeleton` (bone names, reference pose), animations `hkaSplineCompressedAnimation` or
`hkaInterleavedUncompressedAnimation` (duration, tracks, frames at 60 fps).
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field
from typing import Any, Iterator, Optional

from . import havok_tagfile


@dataclass(frozen=True)
class MeshHeader:
    did: int
    header_word: int
    material_instances: tuple[int, ...]
    body_offset: int


def parse_mesh_header(data: bytes) -> Optional[MeshHeader]:
    """Decode the material table preceding a mesh's format-dependent body."""
    if len(data) < 12:
        return None
    did, header_word, count = struct.unpack_from("<3I", data)
    end = 12 + 4 * count
    if did >> 24 != 0x06 or end > len(data):
        return None
    materials = struct.unpack_from(f"<{count}I", data, 12)
    if any(material >> 24 != 0x31 for material in materials):
        return None
    return MeshHeader(did, header_word, materials, end)


@dataclass(frozen=True)
class MeshGroup:
    material_instance: int
    material_modifier: int
    positions: tuple[tuple[float, float, float], ...]
    bounds: tuple[float, ...]
    extra_words: tuple[int, ...]
    triangles: tuple[tuple[int, int, int], ...]
    vertex_offset: int
    vertex_stride: int


@dataclass(frozen=True)
class MeshGeometry:
    did: int
    groups: tuple[MeshGroup, ...]
    tail_offset: int

    @property
    def vertex_stride(self) -> Optional[int]:
        """The common stride, if every group uses the same layout."""
        stride = self.groups[0].vertex_stride
        return stride if all(group.vertex_stride == stride for group in self.groups) else None


@dataclass(frozen=True)
class MeshVertexAttributes:
    normal: tuple[float, float, float]
    uv: tuple[float, float]
    tangent: Optional[tuple[float, float, float]]
    bitangent: Optional[tuple[float, float, float]]
    color_bytes: Optional[bytes]
    influences: tuple[tuple[int, float], ...]


def mesh_vertex_attributes(data: bytes, group: MeshGroup) -> Iterator[MeshVertexAttributes]:
    """Read attributes from a group returned by `parse_mesh_geometry`."""
    stride = group.vertex_stride
    color_size = 4 if stride == 60 else 0
    influence_slots = max(0, (stride - 56) // 5)
    for i in range(len(group.positions)):
        start = group.vertex_offset + i * stride
        normal = struct.unpack_from("<3f", data, start + 12)
        color = data[start + 24:start + 28] if color_size else None
        uv = struct.unpack_from("<2f", data, start + 24 + color_size)
        tangent = bitangent = None
        if stride != 32:
            tx, ty, tz, bx, by, bz = struct.unpack_from("<6f", data, start + 32 + color_size)
            tangent, bitangent = (tx, ty, tz), (bx, by, bz)
        influences = ()
        if influence_slots:
            joint_ids = data[start + 56:start + 56 + influence_slots]
            weights = struct.unpack_from(f"<{influence_slots}f", data, start + 56 + influence_slots)
            influences = tuple(zip(joint_ids, weights))
        yield MeshVertexAttributes(normal, uv, tangent, bitangent, color, influences)


_MESH_VERTEX_STRIDES = {
    0x00000112: 32,
    0x30000112: 56,
    0x30000152: 60,
    0x30010112: 61,
    0x30020112: 66,
    0x30030112: 71,
    0x30040112: 76,
}


def _mesh_geometry(data: bytes, header: MeshHeader) -> Optional[MeshGeometry]:
    pos = header.body_offset
    group_count, = struct.unpack_from("<I", data, pos)
    pos += 4
    if group_count != len(header.material_instances) or not group_count:
        return None
    vertices_by_group = []
    for _ in range(group_count):
        modifier, count = struct.unpack_from("<II", data, pos)
        pos += 8
        vertex_offset = pos
        stride = _MESH_VERTEX_STRIDES.get(modifier)
        if stride is None or not count:
            return None
        end = pos + count * stride
        if end + 28 > len(data):
            return None
        positions = tuple(struct.unpack_from("<3f", data, i) for i in range(pos, end, stride))
        bounds = struct.unpack_from("<6f", data, end)
        extra_count, = struct.unpack_from("<I", data, end + 24)
        if extra_count > 4 * count:
            return None
        if any(not math.isfinite(v) for vertex in positions for v in vertex):
            return None
        axes = tuple(zip(*positions))
        actual_bounds = tuple(min(axis) for axis in axes) + tuple(max(axis) for axis in axes)
        if any(not math.isclose(actual, stored, abs_tol=0.05) for actual, stored in zip(actual_bounds, bounds)):
            return None
        pos = end + 28
        extra_words = struct.unpack_from(f"<{extra_count}I", data, pos)
        vertices_by_group.append((modifier, positions, bounds, extra_words, vertex_offset, stride))
        pos += 4 * extra_count

    index_groups, = struct.unpack_from("<I", data, pos)
    pos += 4
    if index_groups != group_count:
        return None
    groups = []
    for material, vertex_group in zip(header.material_instances, vertices_by_group):
        modifier, positions, bounds, extra_words, vertex_offset, stride = vertex_group
        count, = struct.unpack_from("<I", data, pos)
        pos += 4
        end = pos + count * 2
        if not count or count % 3 or end > len(data):
            return None
        triangles = tuple(struct.iter_unpack("<3H", memoryview(data)[pos:end]))
        if any(index >= len(positions) for triangle in triangles for index in triangle):
            return None
        groups.append(MeshGroup(material, modifier, positions, bounds, extra_words, triangles, vertex_offset, stride))
        pos = end
    return MeshGeometry(header.did, tuple(groups), pos)


def parse_mesh_geometry(data: bytes) -> Optional[MeshGeometry]:
    """Decode vertex positions and triangle indices for the verified mesh body variants."""
    header = parse_mesh_header(data)
    if header is None:
        return None
    try:
        return _mesh_geometry(data, header)
    except struct.error:
        return None


@dataclass(frozen=True)
class MeshTopology:
    vertex_references: tuple[tuple[int, int], ...]
    corners: tuple[tuple[int, int], ...]  # welded vertex and edge index, three per face
    edges: tuple[tuple[int, int, int, int], ...]  # start vertex, face, end vertex, opposite face


@dataclass(frozen=True)
class MeshSpatialPayload:
    origin: tuple[float, float, float]
    scale: float
    code: bytes


@dataclass(frozen=True)
class MeshSection:
    kind: int
    group_references: tuple[tuple[int, int, int], ...]
    topology: Optional[MeshTopology]
    spatial_flags: tuple[int, ...]
    spatial_payload: Optional[MeshSpatialPayload]
    prefix_marker: bool


@dataclass(frozen=True)
class MeshSections:
    sections: tuple[MeshSection, ...]
    trailing_bytes: bytes


def parse_mesh_sections(data: bytes, mesh: MeshGeometry) -> Optional[MeshSections]:
    """Read welded topology and opaque spatial payloads after the render triangles."""
    pos = mesh.tail_offset

    def read(layout: str, count: int) -> tuple:
        nonlocal pos
        size = struct.calcsize(layout) * count
        end = pos + size
        if end > len(data):
            raise struct.error("Truncated mesh topology")
        entries = tuple(struct.iter_unpack(layout, memoryview(data)[pos:end]))
        pos = end
        return entries

    def read_topology() -> MeshTopology:
        (vertex_count,), = read("<I", 1)
        vertices = read("<BH", vertex_count)
        (face_count,), = read("<I", 1)
        corners = read("<HH", face_count * 3)
        (edge_count,), = read("<I", 1)
        edges = read("<4H", edge_count)
        return MeshTopology(vertices, corners, edges)

    sections = []
    try:
        (count,), = read("<I", 1)
        for i in range(count):
            # A few records insert 01 between sections. Keep it without assigning a meaning.
            marker = bool(i and data[pos:pos + 1] == b"\x01" and data[pos + 1:pos + 5] in
                          (b"\x01\0\0\0", b"\x02\0\0\0"))
            pos += int(marker)
            (kind, group_count), = read("<2I", 1)
            groups = read("<B3I", group_count)
            (has_topology,), = read("<B", 1)
            if kind not in (1, 2) or has_topology not in (0, 1) or not groups:
                return None
            if any(tag != 4 or max(a, b, c) >= len(mesh.groups) for tag, a, b, c in groups):
                return None
            topology = read_topology() if has_topology else None
            if topology is not None and not _valid_mesh_topology(topology):
                return None

            (has_spatial,), = read("<B", 1)
            if has_spatial not in (0, 1):
                return None
            flags = (has_spatial,)
            spatial = None
            if has_spatial:
                (has_code,), = read("<B", 1)
                if has_code not in (0, 1):
                    return None
                flags += (has_code,)
                if has_code:
                    (x, y, z, scale, size), = read("<4fI", 1)
                    end = pos + size
                    if end > len(data):
                        return None
                    spatial = MeshSpatialPayload((x, y, z), scale, data[pos:end])
                    pos = end
            references = tuple((a, b, c) for _, a, b, c in groups)
            sections.append(MeshSection(kind, references, topology, flags, spatial, marker))
    except struct.error:
        return None
    return MeshSections(tuple(sections), data[pos:])


def _valid_mesh_topology(topology: MeshTopology) -> bool:
    corners, edges = topology.corners, topology.edges
    vertex_count, edge_count = len(topology.vertex_references), len(edges)
    face_count = len(corners) // 3
    for i, (vertex, edge) in enumerate(corners):
        face, corner = divmod(i, 3)
        other_vertex = corners[3 * face + (corner + 1) % 3][0]
        if max(vertex, other_vertex) >= vertex_count or edge >= edge_count:
            return False
        start, near, end, far = edges[edge]
        if (vertex, face, other_vertex) not in ((start, near, end), (end, far, start)):
            return False
    if any(max(start, end) >= vertex_count or near >= face_count or (far != 0xFFFF and far >= face_count)
           for start, near, end, far in edges):
        return False
    return True


@dataclass(frozen=True)
class MapBlock:
    did: int
    region: int
    landblock: tuple[int, int]
    metadata_words: tuple[int, int, int, int]


def parse_map_block(data: bytes) -> Optional[MapBlock]:
    """Decode the record wrapper and retain the four words without assigning semantics."""
    if len(data) != 24:
        return None
    did, payload_bytes, a, b, c, d = struct.unpack("<6I", data)
    region = (did >> 16) & 0xF
    if did >> 20 != 0x801 or region not in (1, 2, 3, 4) or payload_bytes != 16:
        return None
    return MapBlock(did, region, ((did >> 8) & 0xFF, did & 0xFF), (a, b, c, d))


@dataclass
class SoundInfo:
    did: int
    flags: int
    rand_freq_top: float
    rand_freq_bottom: float
    priority: float
    min_distance: float
    max_distance: float  # DDO addition (AC2 has no such field)
    wave: int  # 0x0a sound file (Ogg Vorbis, client_local_<language>.dat or client_sound.dat)


def parse_sound_info(data: bytes) -> Optional[SoundInfo]:
    if len(data) != 32:
        return None
    did, flags, top, bot, pri, mind, maxd, wave = struct.unpack("<II5fI", data)
    return SoundInfo(did, flags, top, bot, pri, mind, maxd, wave)


@dataclass
class MaterialInstance:
    did: int
    material: int  # 0x2b render material
    material_type: int
    modifiers: list[int]  # 0x30 material modifiers
    flags: int


def parse_material_instance(data: bytes) -> Optional[MaterialInstance]:
    if len(data) < 16:
        return None
    did, mat, mtype, n = struct.unpack_from("<IIII", data, 0)
    end = 16 + 4 * n
    if end + 2 != len(data):
        return None
    mods = list(struct.unpack_from(f"<{n}I", data, 16))
    (flags,) = struct.unpack_from("<H", data, end)
    return MaterialInstance(did, mat, mtype, mods, flags)


@dataclass
class RenderTexture:
    did: int
    texture_type: int
    levels: list[int]  # 0x41 render surfaces, largest first
    extra: bytes = b""


def parse_render_texture(data: bytes) -> Optional[RenderTexture]:
    """u32 did, u8 type, u32 n, n surface ids, then (usually) `u32 0, u32 15`."""
    if len(data) < 9:
        return None
    did = struct.unpack_from("<I", data, 0)[0]
    ttype = data[4]
    (n,) = struct.unpack_from("<I", data, 5)
    end = 9 + 4 * n
    if end > len(data):
        return None
    levels = list(struct.unpack_from(f"<{n}I", data, 9))
    return RenderTexture(did, ttype, levels, data[end:])


@dataclass
class Setup:
    did: int
    bones: list[str]
    reference_pose: list[tuple]  # per bone: translation (4), rotation (4), scale (4)
    raw_parent_indices: list[int]
    tail: bytes  # DDO data after the skeleton: holding points, bounding boxes (not decoded)


def parse_setup(data: bytes) -> Optional[Setup]:
    """u32 did, u32 size of the Havok data, Havok tagfile (one hkaSkeleton), tail."""
    if len(data) < 16:
        return None
    did = struct.unpack_from("<I", data, 0)[0]
    try:
        r = havok_tagfile.read_tagfile(data)
    except (havok_tagfile.TagfileError, IndexError, struct.error):
        return None
    sk = next((o for o in r.objects if isinstance(o, dict) and o["__class__"] == "hkaSkeleton"), {})
    return Setup(did, [b.get("name", "") for b in sk.get("bones", [])], list(sk.get("referencePose", [])),
                 list(sk.get("parentIndices", [])), data[r.p:])


@dataclass
class Animation:
    did: int
    duration: float
    tracks: int
    kind: str = ""
    frames: int = 0
    frame_duration: float = 0.0
    havok: dict[str, Any] = field(default_factory=dict)


def parse_animation(data: bytes, did: int = 0) -> Optional[Animation]:
    """f32 duration, u32 transform tracks (bones), u8, u32 Havok size, Havok tagfile, per-bone tail."""
    if len(data) < 21:
        return None
    duration, tracks = struct.unpack_from("<fI", data, 0)
    anim = Animation(did, duration, tracks)
    try:
        r = havok_tagfile.read_tagfile(data)
    except (havok_tagfile.TagfileError, IndexError, struct.error):
        return anim
    obj = next((o for o in r.objects if isinstance(o, dict) and "Animation" in o["__class__"]), None)
    if obj:
        anim.kind = obj["__class__"]
        anim.frames = int(obj.get("numFrames", 0) or 0)
        anim.frame_duration = float(obj.get("frameDuration", 0.0) or 0.0)
        anim.havok = {k: v for k, v in obj.items() if not isinstance(v, list) or len(v) < 64}
    return anim


def visual_desc_setups(data: bytes) -> list[int]:
    """Setup ids (0x04XXXXXX) a 0x1f visual description refers to (layout not decoded)."""
    out = []
    for i in range(0, len(data) - 3):
        if data[i + 3] == 0x04 and data[i + 2] == 0x00:
            v = struct.unpack_from("<I", data, i)[0]
            if v & 0xFFFFFF and v not in out:
                out.append(v)
    return out


# --- World places table (client_general.dat 0x0e000006) ------------------------------------


@dataclass
class Place:
    region: int
    landblock: tuple[int, int]  # (X, Y)
    room: int  # 0 outdoors / dungeon room number
    position: tuple[float, float, float]
    rotation: tuple[float, float, float, float]
    area: int  # 0x70 area template (zone)
    template: int  # 0x70 object template: RandomEncounter, POI Mapnote, Waypoint, monsters, chests ...
    offset: int = 0


def parse_places_table(data: bytes) -> list[Place]:
    """Entries of the world places table: `u32 cell word (flags, region, X, Y), u16 room,
    xyz, [rotation if flags & 0x20], u32 area template, u32 0, u32 object template`, followed by
    a variable tail (map note text, icon, flags; not decoded). 10,574 of 10,636 entries in DDO
    2026 are found by scanning for that head."""
    import math

    places: list[Place] = []
    i, n = 8, len(data)
    while i + 30 <= n:
        flags, region = data[i], data[i + 1]
        if (flags & 0x1B) == 0x1B and 1 <= region <= 4:
            rot = 16 if flags & 0x20 else 0
            if i + 30 + rot <= n:
                area, zero, tmpl = struct.unpack_from("<III", data, i + 18 + rot)
                if area >> 24 == 0x70 and zero == 0 and tmpl >> 24 == 0x70:
                    vals = struct.unpack_from(f"<{3 + rot // 4}f", data, i + 6)
                    if all(math.isfinite(v) and abs(v) < 1e5 for v in vals):
                        room = struct.unpack_from("<H", data, i + 4)[0]
                        places.append(Place(region, (data[i + 2], data[i + 3]), room, tuple(vals[:3]),
                                            tuple(vals[3:]) if rot else (1.0, 0.0, 0.0, 0.0), area, tmpl, i))
                        i += 30 + rot
                        continue
        i += 1
    return places

"""Graphics, animation and sound records (client_general.dat, client_anim.dat).

| Range      | What                         | Reader                     | Checked on            |
|------------|------------------------------|----------------------------|-----------------------|
| 0x2aXXXXXX | sound info                   | parse_sound_info           | all 28,519            |
| 0x31XXXXXX | material instance            | parse_material_instance    | 6,498 of 6,509        |
| 0x40XXXXXX | render texture (mip levels)  | parse_render_texture       | all 25,666                 |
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

    @property
    def area_index(self) -> int:
        """Zero-based Area_Data index at payload offsets 9 and 10."""
        return (self.metadata_words[2] >> 8) & 0xFFFF

    @property
    def water_key(self) -> Optional[int]:
        """Water table key at payload offset 5, with zero indicating no key."""
        return ((self.metadata_words[1] >> 8) & 0xFF) or None

    @property
    def water_height_byte(self) -> int:
        """Quantized water surface height at payload offset 4."""
        return self.metadata_words[1] & 0xFF

    @property
    def water_height_m(self) -> Optional[float]:
        if self.water_key is None:
            return None
        return self.water_height_byte * 1000.0 / 255


def parse_map_block(data: bytes) -> Optional[MapBlock]:
    """Decode the record wrapper and preserve the original metadata words."""
    if len(data) != 24:
        return None
    did, payload_bytes, a, b, c, d = struct.unpack("<6I", data)
    region = (did >> 16) & 0xF
    if did >> 20 != 0x801 or region not in (1, 2, 3, 4) or payload_bytes != 16:
        return None
    return MapBlock(did, region, ((did >> 8) & 0xFF, did & 0xFF), (a, b, c, d))


@dataclass(frozen=True)
class RegionDescription:
    did: int
    region: int
    surface_did: int
    linked_tables: tuple[int, ...]
    header_data: bytes
    table_prefixes: tuple[bytes, ...]
    footer: bytes


def parse_region_description(data: bytes) -> Optional[RegionDescription]:
    """Read the table references in the two observed 0x0F region layouts."""
    if len(data) not in (124, 128):
        return None
    did, region, surface = struct.unpack_from("<III", data)
    if did >> 24 != 0x0F or region != (did & 0xFFFFFF) + 1 or surface >> 24 != 0x41:
        return None
    offsets = (54, 64, 74, 84, 94, 104, 114, 120)
    links = tuple(struct.unpack_from("<I", data, offset)[0] for offset in offsets)
    if tuple(link >> 24 for link in links) != (0x11, 0x12, 0x14, 0x15, 0x16, 0x17, 0x18, 0x19):
        return None
    starts = (48, *(offset + 4 for offset in offsets[:-1]))
    prefixes = tuple(data[start:end] for start, end in zip(starts, offsets))
    return RegionDescription(did, region, surface, links, data[12:48], prefixes, data[124:])


@dataclass(frozen=True)
class EncounterDescription:
    did: int
    name: str
    header_data: bytes
    entry_data: bytes


def parse_encounter_description(data: bytes) -> Optional[EncounterDescription]:
    """Read the name from the observed single-entry 0x14 encounter table."""
    if len(data) < 46:
        return None
    (did,) = struct.unpack_from("<I", data)
    if did >> 24 != 0x14 or data[8:20] != bytes.fromhex("01 01 00 00 01 00 00 00 00 00 00 00"):
        return None
    end = 21 + data[20]
    if end + 25 != len(data):
        return None
    try:
        name = data[21:end].decode("ascii")
    except UnicodeDecodeError:
        return None
    return EncounterDescription(did, name, data[4:20], data[end:])


@dataclass(frozen=True)
class RegionalProperty:
    property_id: int
    descriptor_word: int
    flag: int
    values: tuple[int | float, ...]


def _read_regional_property(data: bytes, offset: int) -> Optional[tuple[RegionalProperty, int]]:
    if offset + 17 > len(data):
        return None
    key, duplicate, descriptor, flag, count = struct.unpack_from("<IIIBI", data, offset)
    start = offset + 17
    end = start + 8 * count
    if key != duplicate or end > len(data):
        return None
    values = []
    # Encounter-Density is a float in the master property definitions.
    fmt = "<If" if key == 59 else "<II"
    for prop, value in struct.iter_unpack(fmt, data[start:end]):
        if prop != key:
            return None
        values.append(value)
    return RegionalProperty(key, descriptor, flag, tuple(values)), end


def _regional_property_count(data: bytes) -> Optional[int]:
    if len(data) < 10:
        return None
    did, reserved, version, count = struct.unpack_from("<IIBB", data)
    if did >> 24 != 0x18 or reserved or version != 1:
        return None
    return count


def parse_regional_properties(data: bytes) -> Optional[list[RegionalProperty]]:
    """Decode the ordered value tables in a 0x18 regional description."""
    count = _regional_property_count(data)
    if count is None:
        return None
    offset = 10
    properties = []
    for _ in range(count):
        decoded = _read_regional_property(data, offset)
        if decoded is None:
            return None
        prop, offset = decoded
        properties.append(prop)
    return properties if offset == len(data) else None


def map_block_area_did(block: MapBlock, area_property: RegionalProperty) -> Optional[int]:
    """Resolve a block's area using its region descriptor's Area_Data table."""
    if area_property.property_id != 1601 or block.area_index >= len(area_property.values):
        return None
    value = area_property.values[block.area_index]
    return value if isinstance(value, int) and value >> 24 == 0x70 else None


@dataclass(frozen=True)
class RegionalLocalSky:
    did: int
    default_sky: int
    sky_values: tuple[int, ...]
    remaining: bytes


def parse_regional_local_sky(data: bytes) -> Optional[RegionalLocalSky]:
    """Read the local-sky table while preserving any subsequent properties."""
    if not _regional_property_count(data):
        return None
    decoded = _read_regional_property(data, 10)
    if decoded is None:
        return None
    prop, end = decoded
    if prop.property_id != 1911 or prop.flag != 1:
        return None
    (did,) = struct.unpack_from("<I", data)
    return RegionalLocalSky(did, prop.descriptor_word, tuple(int(v) for v in prop.values), data[end:])


@dataclass(frozen=True)
class RegionalDayLink:
    sky_key: int
    settings_word: int
    flags: int
    day_record_count: int
    day_did: int
    weight: float


@dataclass(frozen=True)
class RegionalSkyDescription:
    did: int
    default_day_did: int
    default_weight: float
    header_data: bytes
    days: tuple[RegionalDayLink, ...]


def parse_regional_sky_description(data: bytes) -> Optional[RegionalSkyDescription]:
    """Read the default and per-sky day links in a 0x15 regional sky record."""
    row = struct.Struct("<IIBIIf")
    if len(data) < 104:
        return None
    version, did = struct.unpack_from("<II", data)
    default_day, weight, count = struct.unpack_from("<If2xI", data, 90)
    if version != 1 or did >> 24 != 0x15 or len(data) != 104 + count * row.size:
        return None
    if default_day >> 24 != 0x1A:
        return None
    days = tuple(RegionalDayLink(*fields) for fields in row.iter_unpack(data[104:]))
    if any(link.day_record_count != 1 or link.day_did >> 24 != 0x1A for link in days):
        return None
    return RegionalSkyDescription(did, default_day, weight, data[8:90] + data[98:100], days)


@dataclass(frozen=True)
class SkyDayKeyframe:
    phase: float
    environment_words: tuple[int, ...]
    color_entries: tuple[tuple[int, float, float, float, int], ...]
    waveforms: tuple[tuple[int, tuple[float, ...]], ...]
    footer: bytes


@dataclass(frozen=True)
class SkyDayDescription:
    did: int
    keyframes: tuple[SkyDayKeyframe, ...]
    remaining: bytes


def parse_sky_day_description(data: bytes) -> Optional[SkyDayDescription]:
    """Read the time keyframes before the sky-object definitions in a 0x1A record."""
    if len(data) < 12:
        return None
    reserved, did, count = struct.unpack_from("<III", data)
    if reserved or did >> 24 != 0x1A or count > (len(data) - 12) // 128:
        return None
    offset = 12
    last_phase = -1.0
    keyframes = []
    for _ in range(count):
        if offset + 60 > len(data):
            return None
        phase, *words, color_count = struct.unpack_from("<f14I", data, offset)
        if not last_phase <= phase <= 1:
            return None
        start = offset + 60
        offset = start + color_count * 20
        if offset > len(data):
            return None
        colors = tuple(struct.iter_unpack("<I3fI", data[start:offset]))

        waveforms = []
        for _ in range(4):
            if offset + 8 > len(data):
                return None
            (kind,) = struct.unpack_from("<I", data, offset)
            if kind > 9:
                return None
            value_count = 1 if kind <= 1 else 10
            end = offset + 4 + value_count * 4
            if end > len(data):
                return None
            values = struct.unpack_from(f"<{value_count}f", data, offset + 4)
            waveforms.append((kind, values))
            offset = end

        end = offset + 36
        if end > len(data):
            return None
        keyframes.append(SkyDayKeyframe(phase, tuple(words), colors, tuple(waveforms), data[offset:end]))
        last_phase = phase
        offset = end
    return SkyDayDescription(did, tuple(keyframes), data[offset:])


@dataclass(frozen=True)
class SkyDayObject:
    key: int
    entity_did: int
    parameters: tuple[float, ...]
    modifiers: tuple[tuple[float, int, float], ...]
    flags: tuple[int, int]


@dataclass(frozen=True)
class SkyDayObjects:
    objects: tuple[SkyDayObject, ...]
    final_value: float


def parse_sky_day_objects(data: bytes) -> Optional[SkyDayObjects]:
    """Read the object table immediately following the day keyframes."""
    if len(data) < 8:
        return None
    (count,) = struct.unpack_from("<I", data)
    offset = 4
    objects = []
    for _ in range(count):
        if offset + 62 > len(data):
            return None
        key, entity_did, *params, modifier_count = struct.unpack_from("<II12fI", data, offset)
        start = offset + 60
        end = start + modifier_count * 12
        if entity_did >> 24 != 0x47 or end + 2 > len(data):
            return None
        modifiers = tuple(struct.iter_unpack("<fIf", data[start:end]))
        flags = (data[end], data[end + 1])
        objects.append(SkyDayObject(key, entity_did, tuple(params), modifiers, flags))
        offset = end + 2
    if offset + 4 != len(data):
        return None
    (value,) = struct.unpack_from("<f", data, offset)
    return SkyDayObjects(tuple(objects), value)


@dataclass(frozen=True)
class FogProfile:
    key: int
    layer_modes: tuple[int, ...]
    layer_data: tuple[bytes, ...]
    ranges: tuple[float, ...]
    flags: tuple[int, int]
    colors: tuple[int, ...]
    factors: tuple[float, float]
    footer: bytes


def parse_fog_profiles(data: bytes) -> Optional[list[FogProfile]]:
    """Read the default and indexed profiles of an observed 0x17 fog table."""
    profile_size = 123
    if len(data) < 137:
        return None
    (did,) = struct.unpack_from("<I", data)
    count = data[136]
    if did >> 24 != 0x17 or len(data) != 137 + count * profile_size:
        return None
    profiles = []
    offsets = (13, *range(137, len(data), profile_size))
    for key, offset in enumerate(offsets):
        row = data[offset:offset + profile_size]
        if struct.unpack_from("<I", row)[0] != key:
            return None
        layers = tuple(struct.iter_unpack("<I5s", row[4:67]))
        ranges = struct.unpack_from("<4f", row, 67)
        colors = tuple(struct.unpack_from("<I", row, pos)[0] for pos in (84, 92, 96, 104, 108, 113))
        factors = tuple(struct.unpack_from("<f", row, pos)[0] for pos in (88, 100))
        profiles.append(FogProfile(
            key, tuple(mode for mode, _ in layers), tuple(raw for _, raw in layers),
            ranges, (row[83], row[112]), colors, factors, row[117:],
        ))
    return profiles


@dataclass(frozen=True)
class WaterMaterial:
    key: int
    flags: int
    material_did: int
    parameters: bytes
    entity_description_did: Optional[int]
    value: float


@dataclass(frozen=True)
class WaterDescription:
    did: int
    header_data: bytes
    materials: tuple[WaterMaterial, ...]


def map_block_water_material(block: MapBlock, water: WaterDescription) -> Optional[WaterMaterial]:
    """Resolve a map block's water key using the region's water description."""
    key = block.water_key
    if key is None:
        return None
    return next((material for material in water.materials if material.key == key), None)


def parse_water_description(data: bytes) -> Optional[WaterDescription]:
    """Decode the regional 0x16 water material and entity-description links."""
    row = struct.Struct("<IBI16sIf")
    if len(data) < 23:
        return None
    (did,) = struct.unpack_from("<I", data)
    count = data[22]
    if did >> 24 != 0x16 or len(data) != 23 + count * row.size:
        return None
    materials = []
    keys = set()
    for key, flags, material, parameters, entity, value in row.iter_unpack(data[23:]):
        if key in keys or material >> 24 != 0x31 or (entity and entity >> 24 != 0x47):
            return None
        materials.append(WaterMaterial(key, flags, material, parameters, entity or None, value))
        keys.add(key)
    return WaterDescription(did, data[4:22], tuple(materials))


@dataclass(frozen=True)
class TerrainMaterial:
    key: int
    name: str
    texture_did: int
    secondary_key: int
    scale_values: tuple[float, float]
    extra: bytes
    extra_texture_did: Optional[int] = None


def parse_terrain_materials(data: bytes) -> Optional[list[TerrainMaterial]]:
    """Decode the length-prefixed names and fixed-size bodies of a 0x19 table."""
    if len(data) < 8:
        return None
    did, count = struct.unpack_from("<II", data)
    if did >> 24 != 0x19 or count > (len(data) - 8) // 75:
        return None
    offset = 8
    materials = []
    keys = set()
    for _ in range(count):
        if offset + 5 > len(data):
            return None
        key, name_length = struct.unpack_from("<IB", data, offset)
        name_start = offset + 5
        name_end = name_start + name_length
        end = name_end + 70
        if end > len(data) or key >= count or key in keys:
            return None
        secondary, texture, x, y = struct.unpack_from("<IIff", data, name_end)
        if texture >> 24 != 0x40:
            return None
        try:
            name = data[name_start:name_end].decode("ascii")
        except UnicodeDecodeError:
            return None
        extra = data[name_end + 16:end]
        (extra_texture,) = struct.unpack_from("<I", extra, 42)
        if extra_texture and extra_texture >> 24 != 0x40:
            return None
        materials.append(TerrainMaterial(key, name, texture, secondary, (x, y), extra, extra_texture or None))
        keys.add(key)
        offset = end
    return materials if offset == len(data) else None


@dataclass(frozen=True)
class GameCalendar:
    day_seconds: float
    year_days: int
    phase_entries: tuple[tuple[float, int], ...]
    year_entries: tuple[tuple[int, int], ...]
    header_words: tuple[int, ...]
    phase_following_words: tuple[int, int]
    final_word: int


def parse_game_calendar(data: bytes) -> Optional[GameCalendar]:
    """Read the game-time record and its two counted tables."""
    if len(data) < 48:
        return None
    did, day_seconds, year_days = struct.unpack_from("<IfI", data)
    if did != 0x35000000 or not math.isfinite(day_seconds) or day_seconds <= 0 or not year_days:
        return None
    header = struct.unpack_from("<5I", data, 12)
    (phase_count,) = struct.unpack_from("<I", data, 32)
    phase_end = 36 + phase_count * 8
    if phase_end + 16 > len(data):
        return None
    word_a, word_b, year_count = struct.unpack_from("<III", data, phase_end)
    year_start = phase_end + 12
    year_end = year_start + year_count * 8
    if year_end + 4 != len(data):
        return None
    phases = tuple(struct.iter_unpack("<fI", data[36:phase_end]))
    year = tuple(struct.iter_unpack("<II", data[year_start:year_end]))
    if any(not 0 <= fraction < 1 for fraction, _ in phases) or any(day >= year_days for day, _ in year):
        return None
    (final_word,) = struct.unpack_from("<I", data, year_end)
    return GameCalendar(day_seconds, year_days, phases, year, header, (word_a, word_b), final_word)


@dataclass(frozen=True)
class RenderLodRow:
    lod_class: int
    values: tuple[float, ...]


def parse_render_lod_table(data: bytes) -> Optional[list[RenderLodRow]]:
    """Read the fixed-width rows keyed by the Render_LODClass enum."""
    row = struct.Struct("<I8f")
    if len(data) < 8:
        return None
    did, count = struct.unpack_from("<II", data)
    if did != 0x32000000 or len(data) != 8 + count * row.size:
        return None
    return [RenderLodRow(key, tuple(values)) for key, *values in row.iter_unpack(data[8:])]


@dataclass
class ShaderRecord:
    did: int
    chunks: dict[str, bytes]
    shader_model_token: int
    resources: dict[str, tuple[int, ...]]


def parse_shader_record(data: bytes) -> Optional[ShaderRecord]:
    """Read a 0x2D DXBC record with Shader Model 5 resource bindings."""
    if len(data) < 40 or data[8:12] != b"DXBC":
        return None
    did, declared_size = struct.unpack_from("<II", data)
    container = data[8:]
    version, size, count = struct.unpack_from("<III", container, 20)
    directory_end = 32 + count * 4
    if did >> 24 != 0x2D or version != 1 or size != declared_size or size != len(container):
        return None
    if directory_end > size:
        return None
    chunks = {}
    spans = []
    for (offset,) in struct.iter_unpack("<I", container[32:directory_end]):
        if offset < directory_end or offset + 8 > size:
            return None
        tag, length = struct.unpack_from("<4sI", container, offset)
        end = offset + 8 + length
        if end > size or any(offset < stop and start < end for start, stop in spans):
            return None
        spans.append((offset, end))
        try:
            name = tag.decode("ascii")
        except UnicodeDecodeError:
            return None
        if name in chunks:
            return None
        chunks[name] = container[offset + 8:end]

    code = chunks.get("SHEX", b"")
    reflection = chunks.get("RDEF", b"")
    if len(code) < 8 or len(reflection) < 28:
        return None
    token, instruction_words = struct.unpack_from("<II", code)
    if token & 0xF0 != 0x50 or instruction_words * 4 != len(code):
        return None
    count, offset = struct.unpack_from("<II", reflection, 8)
    bindings_end = offset + count * 32
    if offset < 28 or bindings_end > len(reflection):
        return None
    resources = {}
    for name_offset, *binding in struct.iter_unpack("<8I", reflection[offset:bindings_end]):
        end = reflection.find(b"\x00", name_offset)
        if end <= name_offset:
            return None
        try:
            name = reflection[name_offset:end].decode("ascii")
        except UnicodeDecodeError:
            return None
        if name in resources:
            return None
        resources[name] = tuple(binding)
    return ShaderRecord(did, chunks, token, resources)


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


@dataclass(frozen=True)
class MaterialModifierField:
    key: int
    family: int
    value_type: int
    value: int | tuple[float, ...]
    footer: bytes
    component_count: Optional[int] = None
    extra_pairs: tuple[tuple[float, float], ...] = ()
    extra_footer: bytes = b""


def parse_material_modifiers(data: bytes) -> Optional[list[MaterialModifierField]]:
    """Decode the observed scalar, float-vector and float-block modifier entries."""
    if len(data) < 8:
        return None
    did, count = struct.unpack_from("<II", data)
    if did >> 24 != 0x30 or count > (len(data) - 8) // 19:
        return None
    offset = 8
    fields = []
    for _ in range(count):
        if offset + 19 > len(data):
            return None
        key, family, value_type = struct.unpack_from("<IHI", data, offset)
        start = offset + 10
        component_count = None
        extra_pairs = ()
        if value_type == 4:
            (value,) = struct.unpack_from("<I", data, start)
            end = start + 4
        elif value_type == 16:
            end = start + 16
            if end + 5 > len(data):
                return None
            value = struct.unpack_from("<4f", data, start)
        elif value_type == 64:
            (component_count,) = struct.unpack_from("<I", data, start)
            float_count = 1 if component_count == 1 else 10
            end = start + 4 + float_count * 4
            if end + 5 > len(data):
                return None
            value = struct.unpack_from(f"<{float_count}f", data, start + 4)
        else:
            return None
        offset = end + 5
        footer = data[end:offset]
        extra_footer = b""
        if component_count == 10:
            if offset + 4 > len(data):
                return None
            (pair_count,) = struct.unpack_from("<I", data, offset)
            pair_start = offset + 4
            pair_end = pair_start + pair_count * 8
            offset = pair_end + 5
            if offset > len(data):
                return None
            extra_pairs = tuple(struct.iter_unpack("<ff", data[pair_start:pair_end]))
            extra_footer = data[pair_end:offset]
        fields.append(MaterialModifierField(
            key, family, value_type, value, footer, component_count, extra_pairs, extra_footer
        ))
    return fields if offset == len(data) else None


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
    levels: list[int]  # 0x41 surface IDs in file order
    extra: bytes = b""
    level_flags: int = 0
    surfaces_per_level: int = 1


def parse_render_texture(data: bytes) -> Optional[RenderTexture]:
    """Read type 2 single-surface and type 4 six-surface texture levels."""
    if len(data) < 9:
        return None
    did, texture_type, count = struct.unpack_from("<IBB", data)
    if did >> 24 != 0x40 or texture_type not in (2, 4):
        return None
    flags = int.from_bytes(data[6:9], "little")
    surfaces_per_level = 6 if texture_type == 4 else 1
    surface_count = count * surfaces_per_level
    end = 9 + 4 * surface_count
    if end > len(data):
        return None
    levels = list(struct.unpack_from(f"<{surface_count}I", data, 9))
    return RenderTexture(did, texture_type, levels, data[end:], flags, surfaces_per_level)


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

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
    def raw_payload(self) -> bytes:
        """The 16-byte landblock metadata payload (`uint8 data[16]`) loaded as DBType 99 (`0x63`)."""
        return struct.pack("<4I", *self.metadata_words)

    def read_slice(self, descriptor: int) -> Optional[int]:
        """Read a packed 1- or 2-byte slice via `(len_code << 8) | offset` (`FUN_1404aeb90`)."""
        len_code = (descriptor >> 8) & 3
        offset = descriptor & 0xFF
        raw = self.raw_payload
        if len_code == 1 and offset < 16:
            return raw[offset]
        if len_code == 2 and offset + 2 <= 16:
            return struct.unpack_from("<H", raw, offset)[0]
        return None

    @property
    def secondary_layer_flag(self) -> bool:
        """Boolean byte at payload offset +6 (`0x106` slice read in `FUN_1405db070`)."""
        return bool(self.read_slice(0x106))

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
    """Setup ids (0x04XXXXXX) a 0x1f visual description refers to."""
    parsed = parse_visual_description(data)
    if parsed is not None:
        out: list[int] = []
        for grp in parsed.setup_groups:
            for did in grp.dids:
                if (did >> 24) == 0x04 and did not in out:
                    out.append(did)
        return out
    out = []
    for i in range(0, len(data) - 3):
        if data[i + 3] == 0x04 and data[i + 2] == 0x00:
            v = struct.unpack_from("<I", data, i)[0]
            if v & 0xFFFFFF and v not in out:
                out.append(v)
    return out


def _read_packed_u16(data: bytes, offset: int) -> Optional[tuple[int, int]]:
    if offset >= len(data):
        return None
    b = data[offset]
    offset += 1
    if b & 0x80:
        if offset >= len(data):
            return None
        return ((b & 0x7F) << 8) | data[offset], offset + 1
    return b, offset


# --- Regional scene (0x11), terrain (0x12) and recursive scene trees (0x02) ----------------


@dataclass(frozen=True)
class RegionalSceneEntry:
    scene_did: int
    weight: float
    flag: int


@dataclass(frozen=True)
class RegionalSceneGroup:
    key: int
    scenes: tuple[RegionalSceneEntry, ...]


@dataclass(frozen=True)
class RegionalSceneTable:
    did: int
    header_word: int
    groups: tuple[RegionalSceneGroup, ...]


def parse_regional_scene_table(data: bytes) -> Optional[RegionalSceneTable]:
    """Read a 0x11 regional scene lookup table mapping scene keys to weighted 0x02 scene DIDs."""
    if len(data) < 12:
        return None
    header_word, did, count = struct.unpack_from("<III", data, 0)
    if (did >> 24) != 0x11:
        return None
    offset = 12
    groups: list[RegionalSceneGroup] = []
    for _ in range(count):
        if offset + 8 > len(data):
            return None
        key, n_scenes = struct.unpack_from("<II", data, offset)
        offset += 8
        end = offset + n_scenes * 9
        if end > len(data):
            return None
        entries = tuple(
            RegionalSceneEntry(sdid, weight, flag)
            for sdid, weight, flag in struct.iter_unpack("<IfB", data[offset:end])
        )
        groups.append(RegionalSceneGroup(key, entries))
        offset = end
    return RegionalSceneTable(did, header_word, tuple(groups)) if offset == len(data) else None


@dataclass(frozen=True)
class RegionalTerrainEntry:
    name: str
    key: int
    terrain_index: int
    slope_threshold: float
    flag: int
    extra_words: tuple[int, ...]
    scene_links: tuple[tuple[int, int], ...]  # (scene_key in 0x11, sub_index)


@dataclass(frozen=True)
class RegionalTerrainTable:
    did: int
    header_word: int
    default_entry: Optional[RegionalTerrainEntry]
    entries: tuple[RegionalTerrainEntry, ...]


def _parse_regional_terrain_entry(data: bytes, offset: int) -> Optional[tuple[RegionalTerrainEntry, int]]:
    if offset >= len(data):
        return None
    name_len = data[offset]
    offset += 1
    if offset + name_len + 13 > len(data):
        return None
    try:
        name = data[offset : offset + name_len].decode("ascii")
    except UnicodeDecodeError:
        return None
    offset += name_len
    key, terrain_index, slope_threshold, flag = struct.unpack_from("<IIfB", data, offset)
    offset += 13
    extra_words: tuple[int, ...] = ()
    if flag:
        if offset + 8 > len(data):
            return None
        extra_words = struct.unpack_from("<II", data, offset)
        offset += 8
    if offset + 4 > len(data):
        return None
    (link_count,) = struct.unpack_from("<I", data, offset)
    offset += 4
    end = offset + link_count * 8
    if end > len(data):
        return None
    links = tuple(struct.iter_unpack("<II", data[offset:end]))
    return RegionalTerrainEntry(name, key, terrain_index, slope_threshold, flag, extra_words, links), end


def parse_regional_terrain_table(data: bytes) -> Optional[RegionalTerrainTable]:
    """Read a 0x12 regional terrain biome table linking named terrain types to 0x11 scene keys."""
    if len(data) < 9:
        return None
    did, header_word, has_default = struct.unpack_from("<IIB", data, 0)
    if (did >> 24) != 0x12 or has_default not in (0, 1):
        return None
    offset = 9
    default_entry = None
    if has_default:
        parsed = _parse_regional_terrain_entry(data, offset)
        if parsed is None:
            return None
        default_entry, offset = parsed
    if offset + 4 > len(data):
        return None
    (count,) = struct.unpack_from("<I", data, offset)
    offset += 4
    entries: list[RegionalTerrainEntry] = []
    for _ in range(count):
        parsed = _parse_regional_terrain_entry(data, offset)
        if parsed is None:
            return None
        entry, offset = parsed
        entries.append(entry)
    return RegionalTerrainTable(did, header_word, default_entry, tuple(entries)) if offset == len(data) else None


@dataclass(frozen=True)
class SceneNode:
    bounds_min: tuple[float, float, float]
    bounds_max: tuple[float, float, float]
    raw_head: bytes  # full 183-byte placement/parameter block
    children: tuple[tuple[int, int | "SceneNode"], ...]  # (1, 0x47 did) | (3, 0x02 did) | (2, SceneNode)
    tail_value: float


@dataclass(frozen=True)
class SceneRecord:
    did: int
    header_word: int
    version: int
    root: Optional[SceneNode]
    section_header: tuple[int, int]
    nodes: tuple[tuple[int, int | SceneNode], ...]


def _parse_scene_node(data: bytes, offset: int) -> Optional[tuple[SceneNode, int]]:
    if offset + 187 > len(data):
        return None
    head = data[offset : offset + 183]
    bmin = struct.unpack_from("<3f", head, 0)
    bmax = struct.unpack_from("<3f", head, 12)
    (child_count,) = struct.unpack_from("<I", data, offset + 183)
    offset += 187
    children: list[tuple[int, int | SceneNode]] = []
    for _ in range(child_count):
        if offset >= len(data):
            return None
        rtype = data[offset]
        offset += 1
        if rtype in (1, 3):
            if offset + 4 > len(data):
                return None
            (ref_did,) = struct.unpack_from("<I", data, offset)
            offset += 4
            children.append((rtype, ref_did))
        elif rtype == 2:
            sub = _parse_scene_node(data, offset)
            if sub is None:
                return None
            child_node, offset = sub
            children.append((2, child_node))
        else:
            return None
    if offset + 4 > len(data):
        return None
    (tail_val,) = struct.unpack_from("<f", data, offset)
    return SceneNode(bmin, bmax, head, tuple(children), tail_val), offset + 4


def parse_scene_record(data: bytes) -> Optional[SceneRecord]:
    """Read a 0x02 scene tree linking terrain scenes to 0x47 entity descriptions and child 0x02 scenes."""
    if len(data) < 22:
        return None
    header_word, did, version, has_root = struct.unpack_from("<IIBB", data, 0)
    if (did >> 24) != 0x02 or has_root not in (0, 1):
        return None
    offset = 10
    root = None
    if has_root:
        parsed_root = _parse_scene_node(data, offset)
        if parsed_root is None:
            return None
        root, offset = parsed_root
    if offset + 12 > len(data):
        return None
    u1, u2, count = struct.unpack_from("<III", data, offset)
    offset += 12
    nodes: list[tuple[int, int | SceneNode]] = []
    for _ in range(count):
        if offset >= len(data):
            return None
        rtype = data[offset]
        offset += 1
        if rtype == 2:
            parsed_node = _parse_scene_node(data, offset)
            if parsed_node is None:
                return None
            node, offset = parsed_node
            nodes.append((2, node))
        elif rtype in (1, 3):
            if offset + 4 > len(data):
                return None
            (ref_did,) = struct.unpack_from("<I", data, offset)
            offset += 4
            nodes.append((rtype, ref_did))
        else:
            return None
    return SceneRecord(did, header_word, version, root, (u1, u2), tuple(nodes)) if offset == len(data) else None


# --- Setup tails (0x04), Visual descriptions (0x1F) & Appearance tables (0x20) -------------


@dataclass(frozen=True)
class SetupHook:
    slot_id: int
    secondary_id: int
    parent_bone: int
    transform: tuple[float, ...]  # 10 floats (pos3, quat4, scale3)


@dataclass(frozen=True)
class SetupTail:
    flag: int
    bone_slots: tuple[tuple[int, int], ...]  # (slot_enum, bone_index)
    hooks: tuple[SetupHook, ...]
    extra_transforms: tuple[tuple[int, tuple[float, ...]], ...]  # (index, 10f)
    collision_boxes: tuple[tuple[float, ...], ...]  # 16f each
    spheres: tuple[tuple[float, float, float, float], ...]  # (x, y, z, r)
    cylinders: tuple[tuple[float, float, float, float, float], ...]  # (x, y, z, h, r)
    collision_mesh_did: int  # 0 or 0x66xxxxxx
    oriented_boxes: tuple[tuple[float, ...], ...]  # 14f each
    bounds_min: tuple[float, float, float]
    bounds_max: tuple[float, float, float]
    height: float
    radius: float
    mesh_dids: tuple[int, ...]  # 0x06xxxxxx render meshes


def parse_setup_tail(tail: bytes) -> Optional[SetupTail]:
    """Decode the DDO tail following the Havok skeleton in a 0x04 setup record."""
    if len(tail) < 47:
        return None
    flag, n_slots = struct.unpack_from("<BB", tail, 0)
    offset = 2
    end_slots = offset + n_slots * 8
    if end_slots + 4 > len(tail):
        return None
    bone_slots = tuple(struct.iter_unpack("<II", tail[offset:end_slots]))
    offset = end_slots

    (n_hooks,) = struct.unpack_from("<I", tail, offset)
    offset += 4
    hooks: list[SetupHook] = []
    if n_hooks > 0:
        if offset + 2 > len(tail):
            return None
        _h_pad, h_cnt = struct.unpack_from("<BB", tail, offset)
        offset += 2
        end_hooks = offset + h_cnt * 52
        if end_hooks > len(tail):
            return None
        for sid, sid2, bone, *xf in struct.iter_unpack("<IIi10f", tail[offset:end_hooks]):
            hooks.append(SetupHook(sid, sid2, bone, tuple(xf)))
        offset = end_hooks

    if offset + 4 > len(tail):
        return None
    (n_extra_flag,) = struct.unpack_from("<I", tail, offset)
    offset += 4
    extra_transforms: list[tuple[int, tuple[float, ...]]] = []
    if n_extra_flag > 0:
        if offset + 4 > len(tail):
            return None
        (n_extra,) = struct.unpack_from("<I", tail, offset)
        offset += 4
        end_extra = offset + n_extra * 44
        if end_extra > len(tail):
            return None
        for idx, *xf in struct.iter_unpack("<I10f", tail[offset:end_extra]):
            extra_transforms.append((idx, tuple(xf)))
        offset = end_extra

    if offset + 5 > len(tail):
        return None
    (_zero_word,) = struct.unpack_from("<I", tail, offset)
    offset += 4

    n_cboxes = tail[offset]
    offset += 1
    end_cb = offset + n_cboxes * 64
    if end_cb + 1 > len(tail):
        return None
    cboxes = tuple(struct.iter_unpack("<16f", tail[offset:end_cb]))
    offset = end_cb

    n_spheres = tail[offset]
    offset += 1
    end_sp = offset + n_spheres * 16
    if end_sp + 1 > len(tail):
        return None
    spheres = tuple(struct.iter_unpack("<4f", tail[offset:end_sp]))
    offset = end_sp

    n_cyls = tail[offset]
    offset += 1
    end_cy = offset + n_cyls * 20
    if end_cy + 5 > len(tail):
        return None
    cyls = tuple(struct.iter_unpack("<5f", tail[offset:end_cy]))
    offset = end_cy

    (collision_mesh_did,) = struct.unpack_from("<I", tail, offset)
    offset += 4
    if collision_mesh_did != 0 and (collision_mesh_did >> 24) != 0x66:
        return None

    n_obbs = tail[offset]
    offset += 1
    end_ob = offset + n_obbs * 56
    if end_ob + 33 > len(tail):
        return None
    obbs = tuple(struct.iter_unpack("<14f", tail[offset:end_ob]))
    offset = end_ob

    bmin_x, bmin_y, bmin_z, bmax_x, bmax_y, bmax_z, height, radius = struct.unpack_from("<8f", tail, offset)
    offset += 32

    n_meshes = tail[offset]
    offset += 1
    end_m = offset + n_meshes * 4
    if end_m != len(tail):
        return None
    meshes = struct.unpack_from(f"<{n_meshes}I", tail, offset)
    return SetupTail(
        flag=flag,
        bone_slots=bone_slots,
        hooks=tuple(hooks),
        extra_transforms=tuple(extra_transforms),
        collision_boxes=cboxes,
        spheres=spheres,
        cylinders=cyls,
        collision_mesh_did=collision_mesh_did,
        oriented_boxes=obbs,
        bounds_min=(bmin_x, bmin_y, bmin_z),
        bounds_max=(bmax_x, bmax_y, bmax_z),
        height=height,
        radius=radius,
        mesh_dids=meshes,
    )


@dataclass(frozen=True)
class VisualSetupGroup:
    key: int
    kind: int
    dids: tuple[int, ...]


@dataclass(frozen=True)
class VisualAppearanceBlock:
    property_key: int
    value_type: int
    appearance_dids: tuple[int, ...]  # 0x20xxxxxx
    modifier_flag: int
    modifiers: tuple[tuple[int, float], ...]  # (slot_key, float_value)


@dataclass(frozen=True)
class VisualDescription:
    did: int
    flags: int
    parent_did: Optional[int] = None
    scale_xyz: Optional[tuple[float, float, float]] = None
    scale_a: Optional[float] = None
    scale_b: Optional[float] = None
    appearance: Optional[VisualAppearanceBlock] = None
    setup_groups: tuple[VisualSetupGroup, ...] = ()


def parse_visual_description(data: bytes) -> Optional[VisualDescription]:
    """Decode a 0x1F visual description linking entity descriptions to 0x20 appearance tables and 0x04 setups."""
    if len(data) < 8:
        return None
    flags, did = struct.unpack_from("<II", data, 0)
    if (did >> 24) != 0x1F:
        return None
    offset = 8
    parent_did = None
    if flags & 0x0002:
        if offset + 4 > len(data):
            return None
        (parent_did,) = struct.unpack_from("<I", data, offset)
        offset += 4
    scale_xyz = None
    if flags & 0x0020:
        if offset + 12 > len(data):
            return None
        scale_xyz = struct.unpack_from("<3f", data, offset)
        offset += 12
    scale_a = None
    if flags & 0x0040:
        if offset + 4 > len(data):
            return None
        (scale_a,) = struct.unpack_from("<f", data, offset)
        offset += 4
    scale_b = None
    if flags & 0x0400:
        if offset + 4 > len(data):
            return None
        (scale_b,) = struct.unpack_from("<f", data, offset)
        offset += 4
    appearance = None
    if flags & 0x0100:
        if offset + 12 > len(data):
            return None
        p_key, p_type, n_app = struct.unpack_from("<III", data, offset)
        offset += 12
        if offset + n_app * 4 + 2 > len(data):
            return None
        app_dids = struct.unpack_from(f"<{n_app}I", data, offset)
        offset += n_app * 4
        m_flag, n_mod = struct.unpack_from("<BB", data, offset)
        offset += 2
        end_m = offset + n_mod * 8
        if end_m > len(data):
            return None
        mods = tuple(struct.iter_unpack("<If", data[offset:end_m]))
        offset = end_m
        appearance = VisualAppearanceBlock(p_key, p_type, app_dids, m_flag, mods)
    groups: list[VisualSetupGroup] = []
    if flags & 0x0200:
        if offset + 2 > len(data):
            return None
        _s_flag, n_grp = struct.unpack_from("<BB", data, offset)
        offset += 2
        for _ in range(n_grp):
            if offset + 12 > len(data):
                return None
            g_key, g_kind, n_did = struct.unpack_from("<III", data, offset)
            offset += 12
            if offset + n_did * 4 > len(data):
                return None
            dids = struct.unpack_from(f"<{n_did}I", data, offset)
            offset += n_did * 4
            groups.append(VisualSetupGroup(g_key, g_kind, dids))
    if offset != len(data):
        return None
    return VisualDescription(did, flags, parent_did, scale_xyz, scale_a, scale_b, appearance, tuple(groups))


@dataclass(frozen=True)
class AppearanceMaterialOverride:
    weight: float
    material_did: int  # 0 or 0x2Bxxxxxx
    modifier_did: int  # 0 or 0x30xxxxxx
    part_id: int
    slot_id: int


@dataclass(frozen=True)
class AppearanceMeshOverride:
    weight: float
    part_key: int
    mesh_did: int  # 0x06xxxxxx


@dataclass(frozen=True)
class AppearanceVariant:
    weight: float
    materials: tuple[AppearanceMaterialOverride, ...]
    meshes: tuple[AppearanceMeshOverride, ...]
    setups: tuple[tuple[int, tuple[int, ...]], ...]  # (kind, (0x04 dids...))


@dataclass(frozen=True)
class AppearanceSlotGroup:
    slot_id: int
    variants: tuple[AppearanceVariant, ...]


@dataclass(frozen=True)
class AppearanceTable:
    did: int
    flags: int
    groups: tuple[AppearanceSlotGroup, ...]
    defaults: tuple[tuple[int, int], ...]  # (slot_id, default_index)


def parse_appearance_table(data: bytes) -> Optional[AppearanceTable]:
    """Decode a 0x20 appearance table defining per-slot material, mesh, and setup overrides."""
    if len(data) < 12:
        return None
    did, flags = struct.unpack_from("<II", data, 0)
    if (did >> 24) != 0x20:
        return None
    offset = 9  # skip u8 group table tag at offset 8
    packed = _read_packed_u16(data, offset)
    if packed is None:
        return None
    n_groups, offset = packed
    groups: list[AppearanceSlotGroup] = []
    for _ in range(n_groups):
        if offset + 8 > len(data):
            return None
        slot_id, n_variants = struct.unpack_from("<II", data, offset)
        offset += 8
        variants: list[AppearanceVariant] = []
        for _ in range(n_variants):
            if offset + 8 > len(data):
                return None
            weight, n_mat = struct.unpack_from("<fI", data, offset)
            offset += 8
            end_mat = offset + n_mat * 20
            if end_mat + 8 > len(data):
                return None
            mats = tuple(
                AppearanceMaterialOverride(mw, mdid, mod_did, pid, sid)
                for mw, mdid, mod_did, pid, sid in struct.iter_unpack("<fIIII", data[offset:end_mat])
            )
            offset = end_mat
            (n_unused1, n_mesh) = struct.unpack_from("<II", data, offset)
            offset += 8
            if n_unused1 != 0:
                return None
            end_mesh = offset + n_mesh * 12
            if end_mesh + 4 > len(data):
                return None
            meshes = tuple(
                AppearanceMeshOverride(mw, pkey, mdid)
                for mw, pkey, mdid in struct.iter_unpack("<fII", data[offset:end_mesh])
            )
            offset = end_mesh
            (n_setups,) = struct.unpack_from("<I", data, offset)
            offset += 4
            setups: list[tuple[int, tuple[int, ...]]] = []
            for _ in range(n_setups):
                if offset + 8 > len(data):
                    return None
                kind, cnt = struct.unpack_from("<II", data, offset)
                offset += 8
                if offset + cnt * 4 > len(data):
                    return None
                dids = struct.unpack_from(f"<{cnt}I", data, offset)
                offset += cnt * 4
                setups.append((kind, dids))
            if offset + 4 > len(data):
                return None
            (n_unused2,) = struct.unpack_from("<I", data, offset)
            offset += 4
            if n_unused2 != 0:
                return None
            variants.append(AppearanceVariant(weight, mats, meshes, tuple(setups)))
        groups.append(AppearanceSlotGroup(slot_id, tuple(variants)))
    if offset >= len(data):
        return None
    offset += 1  # u8 default table tag
    packed = _read_packed_u16(data, offset)
    if packed is None:
        return None
    n_def, offset = packed
    end_def = offset + n_def * 8
    if end_def != len(data):
        return None
    defaults = tuple(struct.iter_unpack("<II", data[offset:end_def]))
    return AppearanceTable(did, flags, tuple(groups), defaults)


# --- UI layouts (0x33), Bitmap fonts (0x42), Keymaps (0x1D), Action maps (0x51), UI scenes (0x21) ---


@dataclass(frozen=True)
class UiLayoutIconItem:
    slot_id: int
    normal_surface_did: int
    highlight_surface_did: int
    x: int
    y: int
    overrides: tuple[tuple[int, int, int], ...]  # (prop_id, normal_did, highlight_did)


@dataclass(frozen=True)
class UiLayoutGroup:
    property_id: int
    items: tuple[UiLayoutIconItem, ...]


@dataclass(frozen=True)
class UiLayout:
    did: int
    groups: tuple[UiLayoutGroup, ...]
    trailing_byte: int


def parse_ui_layout(data: bytes) -> Optional[UiLayout]:
    """Decode a 0x33 UI icon layout record (grouped x/y icon slots with normal/highlight 0x41 surfaces)."""
    if len(data) < 9:
        return None
    did, n_groups = struct.unpack_from("<II", data, 0)
    if (did >> 24) != 0x33:
        return None
    offset = 8
    groups: list[UiLayoutGroup] = []
    for _ in range(n_groups):
        if offset + 8 > len(data):
            return None
        prop_id, n_items = struct.unpack_from("<II", data, offset)
        offset += 8
        items: list[UiLayoutIconItem] = []
        for _ in range(n_items):
            if offset + 24 > len(data):
                return None
            slot_id, ico1, ico2, x, y, n_sub = struct.unpack_from("<IIIIII", data, offset)
            offset += 24
            end_sub = offset + n_sub * 12
            if end_sub > len(data):
                return None
            overrides = tuple(struct.iter_unpack("<III", data[offset:end_sub]))
            offset = end_sub
            items.append(UiLayoutIconItem(slot_id, ico1, ico2, x, y, overrides))
        groups.append(UiLayoutGroup(prop_id, tuple(items)))
    if offset + 1 != len(data):
        return None
    return UiLayout(did, tuple(groups), data[offset])


@dataclass(frozen=True)
class FontGlyph:
    codepoint: int
    x: int
    y: int
    width: int
    height: int
    x_offset: int
    y_offset: int
    advance: int


@dataclass(frozen=True)
class FontRecord:
    did: int
    height: int
    baseline: int
    header_bytes: bytes  # 5-byte font metrics flags before glyph table
    glyphs: tuple[FontGlyph, ...]
    footer_bytes: bytes  # 7-byte footer before surface DIDs
    primary_surface_did: int  # 0x41xxxxxx
    secondary_surface_did: int  # 0 or 0x41xxxxxx


def parse_font_record(data: bytes) -> Optional[FontRecord]:
    """Decode a 0x42 bitmap font record (glyph atlas coordinates, metrics, and 0x41 surface DIDs)."""
    if len(data) < 36:
        return None
    did, height, baseline, glyph_count = struct.unpack_from("<IIII", data, 0)
    if (did >> 24) != 0x42 or len(data) != 36 + glyph_count * 11:
        return None
    header_bytes = data[16:21]
    glyph_end = 21 + glyph_count * 11
    glyphs = tuple(
        FontGlyph(cp, x, y, w, h, xo, yo, adv)
        for cp, x, y, w, h, xo, yo, adv in struct.iter_unpack("<HHHBBbbB", data[21:glyph_end])
    )
    footer_bytes = data[glyph_end : glyph_end + 7]
    surf1, surf2 = struct.unpack_from("<II", data, glyph_end + 7)
    return FontRecord(did, height, baseline, header_bytes, glyphs, footer_bytes, surf1, surf2)


@dataclass(frozen=True)
class KeymapModifier:
    device_index: int
    scancode: int
    mask: int


@dataclass(frozen=True)
class KeymapBinding:
    device_index: int
    scancode: int
    modifier_mask: int
    flags: int
    action_id: int


@dataclass(frozen=True)
class KeymapContext:
    context_id: int
    bindings: tuple[KeymapBinding, ...]


@dataclass(frozen=True)
class KeymapRecord:
    did: int
    name: str
    guid: bytes  # 16-byte GUID
    devices: tuple[tuple[int, bytes], ...]  # (device_type, 16-byte DirectInput GUID)
    modifiers: tuple[KeymapModifier, ...]
    contexts: tuple[KeymapContext, ...]


def parse_keymap(data: bytes) -> Optional[KeymapRecord]:
    """Decode a 0x1D keymap record (devices, modifier scancodes, and context action bindings)."""
    if len(data) < 25:
        return None
    (did,) = struct.unpack_from("<I", data, 0)
    if (did >> 24) != 0x1D:
        return None
    name_len = data[4]
    offset = 5 + name_len
    if offset + 20 > len(data):
        return None
    try:
        name = data[5:offset].decode("ascii")
    except UnicodeDecodeError:
        return None
    guid = data[offset : offset + 16]
    offset += 16
    (n_dev,) = struct.unpack_from("<I", data, offset)
    offset += 4
    end_dev = offset + n_dev * 17
    if end_dev + 2 > len(data):
        return None
    devices = tuple(
        (data[p], data[p + 1 : p + 17])
        for p in range(offset, end_dev, 17)
    )
    offset = end_dev + 1  # skip u8 modifier table tag
    packed = _read_packed_u16(data, offset)
    if packed is None:
        return None
    n_mod, offset = packed
    end_mod = offset + n_mod * 8
    if end_mod + 2 > len(data):
        return None
    modifiers = tuple(
        KeymapModifier(dev, scan, mask)
        for dev, scan, mask in struct.iter_unpack("<HIH", data[offset:end_mod])
    )
    offset = end_mod + 1  # skip u8 context table tag
    packed = _read_packed_u16(data, offset)
    if packed is None:
        return None
    n_ctx, offset = packed
    contexts: list[KeymapContext] = []
    for _ in range(n_ctx):
        if offset + 6 > len(data):
            return None
        (ctx_id,) = struct.unpack_from("<I", data, offset)
        offset += 5  # u32 ctx_id + u8 binding table tag
        packed = _read_packed_u16(data, offset)
        if packed is None:
            return None
        n_bind, offset = packed
        end_bind = offset + n_bind * 16
        if end_bind > len(data):
            return None
        bindings = tuple(
            KeymapBinding(dev, scan, mask, flags, action_id)
            for dev, scan, mask, flags, action_id in struct.iter_unpack("<HIHII", data[offset:end_bind])
        )
        offset = end_bind
        contexts.append(KeymapContext(ctx_id, bindings))
    return KeymapRecord(did, name, guid, devices, modifiers, tuple(contexts)) if offset == len(data) else None


@dataclass(frozen=True)
class ActionMapRecord:
    did: int
    string_table_did: int
    actions: tuple[tuple[int, int], ...]  # (action_id, flags)
    mappings: tuple[tuple[int, int, int, float], ...]  # (action_id, kind, mapped_id, scale)
    labels: tuple[tuple[int, int, int], ...]  # (action_id, flags_or_token1, token2)


def parse_action_map(data: bytes) -> Optional[ActionMapRecord]:
    """Decode a 0x51 input action map record."""
    if len(data) < 12:
        return None
    did, string_table_did = struct.unpack_from("<II", data, 0)
    if (did >> 24) != 0x51:
        return None
    offset = 9  # skip u8 tag0
    p0 = _read_packed_u16(data, offset)
    if p0 is None:
        return None
    c0, offset = p0
    end0 = offset + c0 * 8
    if end0 + 2 > len(data):
        return None
    actions = tuple(struct.iter_unpack("<II", data[offset:end0]))
    offset = end0 + 1  # skip u8 tag1
    p1 = _read_packed_u16(data, offset)
    if p1 is None:
        return None
    c1, offset = p1
    end1 = offset + c1 * 16
    if end1 + 2 > len(data):
        return None
    mappings = tuple(struct.iter_unpack("<IIIf", data[offset:end1]))
    offset = end1 + 1  # skip u8 tag2
    p2 = _read_packed_u16(data, offset)
    if p2 is None:
        return None
    c2, offset = p2
    end2 = offset + c2 * 12
    if end2 != len(data):
        return None
    labels = tuple(struct.iter_unpack("<III", data[offset:end2]))
    return ActionMapRecord(did, string_table_did, actions, mappings, labels)


@dataclass(frozen=True)
class UiSceneNode:
    flags: int
    node_type: int  # 1=Entity, 5=Camera, 6=Light
    link_id: Optional[int]
    entity_did: Optional[int]
    position: Optional[tuple[float, float, float]]
    rotation: Optional[tuple[float, float, float, float]]
    properties: tuple[tuple[int, Any], ...]
    name: str


@dataclass(frozen=True)
class UiScene:
    did: int
    nodes: tuple[UiSceneNode, ...]
    footer: bytes  # 13-byte scene footer


def _read_ui_scene_prop_value(data: bytes, offset: int, prop_id: int, schema: dict[int, tuple[str, str]]) -> Optional[tuple[Any, int]]:
    pinfo = schema.get(prop_id)
    ptype = pinfo[1] if pinfo else ""
    if ptype == "Bool":
        if offset + 1 > len(data):
            return None
        return bool(data[offset]), offset + 1
    if ptype in ("Vector3", "Vector"):
        if offset + 12 > len(data):
            return None
        return struct.unpack_from("<3f", data, offset), offset + 12
    if ptype in ("Int32", "Float", "Enum", "Color", "DataID", "BitField32"):
        if offset + 4 > len(data):
            return None
        fmt = "<f" if ptype == "Float" else "<I"
        return struct.unpack_from(fmt, data, offset)[0], offset + 4
    if ptype == "Waveform":
        if offset + 4 > len(data):
            return None
        (wtype,) = struct.unpack_from("<I", data, offset)
        offset += 4
        n_f = 1 if wtype == 1 else 10
        if offset + n_f * 4 > len(data):
            return None
        return (wtype, struct.unpack_from(f"<{n_f}f", data, offset)), offset + n_f * 4
    if ptype == "Array":
        if offset + 4 > len(data):
            return None
        (cnt,) = struct.unpack_from("<I", data, offset)
        offset += 4
        items = []
        for _ in range(cnt):
            if offset + 4 > len(data):
                return None
            (epid,) = struct.unpack_from("<I", data, offset)
            offset += 4
            sub = _read_ui_scene_prop_value(data, offset, epid, schema)
            if sub is None:
                return None
            val, offset = sub
            items.append((epid, val))
        return tuple(items), offset
    if ptype == "Struct":
        if offset + 2 > len(data):
            return None
        _pad, cnt = struct.unpack_from("<BB", data, offset)
        offset += 2
        fields = []
        for _ in range(cnt):
            if offset + 8 > len(data):
                return None
            p1, _p2 = struct.unpack_from("<II", data, offset)
            offset += 8
            sub = _read_ui_scene_prop_value(data, offset, p1, schema)
            if sub is None:
                return None
            val, offset = sub
            fields.append((p1, val))
        return tuple(fields), offset
    if ptype in ("String", "ASCIIString"):
        if offset >= len(data):
            return None
        slen = data[offset]
        offset += 1
        if offset + slen > len(data):
            return None
        return data[offset : offset + slen].decode("latin1"), offset + slen
    return None


def parse_ui_scene(data: bytes, schema: Optional[dict[int, tuple[str, str]]] = None) -> Optional[UiScene]:
    """Decode a 0x21 UI 3D scene record (character-select / chargen cameras, entities, and lights)."""
    if len(data) < 21:
        return None
    did, n_nodes = struct.unpack_from("<II", data, 0)
    if (did >> 24) != 0x21:
        return None
    if schema is None:
        from .wire_properties import PropertySchemaCache
        schema = PropertySchemaCache.get()
    offset = 8
    nodes: list[UiSceneNode] = []
    for _ in range(n_nodes):
        if offset + 8 > len(data):
            return None
        n_flags, n_type = struct.unpack_from("<II", data, offset)
        offset += 8
        link_id = None
        if n_flags & 0x04:
            if offset + 8 > len(data):
                return None
            (link_id,) = struct.unpack_from("<Q", data, offset)
            offset += 8
        entity_did = None
        if n_flags & 0x08:
            if offset + 4 > len(data):
                return None
            (entity_did,) = struct.unpack_from("<I", data, offset)
            offset += 4
        position = None
        rotation = None
        if n_flags & 0x10:
            if offset + 28 > len(data):
                return None
            vals = struct.unpack_from("<7f", data, offset)
            position, rotation = vals[:3], vals[3:]
            offset += 28
        if n_flags & 0x20:
            if offset + 4 > len(data):
                return None
            offset += 4
        props: list[tuple[int, Any]] = []
        if n_flags & 0x80:
            if offset + 2 > len(data):
                return None
            _pad, cnt = struct.unpack_from("<BB", data, offset)
            offset += 2
            for _ in range(cnt):
                if offset + 8 > len(data):
                    return None
                pid1, _pid2 = struct.unpack_from("<II", data, offset)
                offset += 8
                sub = _read_ui_scene_prop_value(data, offset, pid1, schema)
                if sub is None:
                    return None
                val, offset = sub
                props.append((pid1, val))
        name = ""
        if n_flags & 0x100:
            if offset >= len(data):
                return None
            slen = data[offset]
            offset += 1
            if offset + slen > len(data):
                return None
            try:
                name = data[offset : offset + slen].decode("ascii")
            except UnicodeDecodeError:
                return None
            offset += slen
        nodes.append(UiSceneNode(n_flags, n_type, link_id, entity_did, position, rotation, tuple(props), name))
    if offset + 13 != len(data):
        return None
    return UiScene(did, tuple(nodes), data[offset:])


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


# --- Camera presets (client_general.dat 0x08xxxxxx) ----------------------------------------


@dataclass(frozen=True)
class CameraPreset:
    entity_did: int
    min_distance: float
    near_clip: float
    far_clip: float
    flags: tuple[int, int, int, int]
    camera_mode: int
    body: bytes


_CAMERA_MODE_BODY_SIZES = {2: 65, 3: 129, 4: 70}


def parse_camera_preset(data: bytes) -> Optional[CameraPreset]:
    """Decode a 0x08 camera preset record (24-byte header + mode-specific body)."""
    if len(data) < 24:
        return None
    entity_did, min_dist, near_clip, far_clip = struct.unpack_from("<I3f", data, 0)
    fl0, fl1, fl2, fl3, mode = struct.unpack_from("<4BI", data, 16)
    expected = _CAMERA_MODE_BODY_SIZES.get(mode)
    if expected is None or len(data) != 24 + expected:
        return None
    return CameraPreset(
        entity_did=entity_did,
        min_distance=min_dist,
        near_clip=near_clip,
        far_clip=far_clip,
        flags=(fl0, fl1, fl2, fl3),
        camera_mode=mode,
        body=data[24:],
    )


# --- Particle systems (client_general.dat 0x39xxxxxx) --------------------------------------


@dataclass(frozen=True)
class ParticleWaveform:
    wave_type: int
    params: tuple[float, ...]
    extra_flag: int = 0
    curve_points: tuple[tuple[float, float], ...] = ()


@dataclass(frozen=True)
class ParticleKeyframe:
    flags: int
    scale_x: float
    scale_y: float
    color: int
    rotation: float
    unk: int
    shape_type: int
    points: tuple[tuple[float, float, float], ...]
    waveforms: tuple[ParticleWaveform, ...]
    time: float


@dataclass(frozen=True)
class ParticleEmitter:
    name: str
    max_particles: int
    keyframes: tuple[ParticleKeyframe, ...]
    waveforms: tuple[ParticleWaveform, ...]


@dataclass(frozen=True)
class ParticleSystem:
    tick_rate: float
    fade_start: float
    fade_end: float
    header_flags: int
    emitters: tuple[ParticleEmitter, ...]
    has_bounds: bool
    bounds: tuple[float, float, float, float, float, float]
    render_type: int
    render_flag: int
    material_did: int


def _read_particle_waveform(data: bytes, offset: int) -> Optional[tuple[ParticleWaveform, int]]:
    if offset + 4 > len(data):
        return None
    (wt,) = struct.unpack_from("<I", data, offset)
    offset += 4
    if wt == 1:
        if offset + 4 > len(data):
            return None
        (val,) = struct.unpack_from("<f", data, offset)
        return ParticleWaveform(wt, (val,)), offset + 4
    if 2 <= wt <= 9:
        if offset + 40 > len(data):
            return None
        params = struct.unpack_from("<10f", data, offset)
        return ParticleWaveform(wt, params), offset + 40
    if wt == 10:
        if offset + 49 > len(data):
            return None
        params = struct.unpack_from("<11f", data, offset)
        extra_flag = data[offset + 44]
        (n_pts,) = struct.unpack_from("<I", data, offset + 45)
        offset += 49
        end = offset + n_pts * 8
        if end > len(data):
            return None
        pts = tuple(struct.iter_unpack("<ff", data[offset:end]))
        return ParticleWaveform(wt, params, extra_flag, pts), end
    return None


def parse_particle_system(data: bytes) -> Optional[ParticleSystem]:
    """Decode a 0x39 particle system record (header, multi-emitter waveforms/keyframes, bounds, material)."""
    if len(data) < 31:
        return None
    tick_rate = struct.unpack_from("<f", data, 0)[0]
    fade_start, fade_end, header_flags = struct.unpack_from("<ffI", data, 0x12)
    n_emit = data[0x1E]
    offset = 0x1F
    emitters: list[ParticleEmitter] = []
    for _ in range(n_emit):
        wfs: list[ParticleWaveform] = []
        for count, skip_bytes in ((9, 12), (4, 4), (8, 0)):
            for _ in range(count):
                res = _read_particle_waveform(data, offset)
                if res is None:
                    return None
                wf, offset = res
                wfs.append(wf)
            if skip_bytes:
                if offset + skip_bytes > len(data):
                    return None
                offset += skip_bytes
        if offset + 6 > len(data):
            return None
        (max_particles,) = struct.unpack_from("<I", data, offset)
        offset += 6
        for _ in range(7):
            res = _read_particle_waveform(data, offset)
            if res is None:
                return None
            wf, offset = res
            wfs.append(wf)
        if offset + 16 > len(data):
            return None
        offset += 16
        res = _read_particle_waveform(data, offset)
        if res is None:
            return None
        wf, offset = res
        wfs.append(wf)
        if offset + 31 > len(data):
            return None
        offset += 26
        (n_kf,) = struct.unpack_from("<I", data, offset)
        offset += 5  # u32 n_kf + u8 pad
        keyframes: list[ParticleKeyframe] = []
        for _ in range(n_kf):
            if offset + 32 > len(data):
                return None
            kf_flags, sx, sy, color, rot, unk, shape_type, n_pts = struct.unpack_from(
                "<IffIfIII", data, offset
            )
            offset += 32
            pts_end = offset + n_pts * 12
            if pts_end > len(data):
                return None
            pts = tuple(struct.iter_unpack("<fff", data[offset:pts_end]))
            offset = pts_end
            kf_wfs: list[ParticleWaveform] = []
            for _ in range(3):
                res = _read_particle_waveform(data, offset)
                if res is None:
                    return None
                kwf, offset = res
                kf_wfs.append(kwf)
            if offset + 4 > len(data):
                return None
            (kf_time,) = struct.unpack_from("<f", data, offset)
            offset += 4
            keyframes.append(
                ParticleKeyframe(
                    kf_flags, sx, sy, color, rot, unk, shape_type, pts, tuple(kf_wfs), kf_time
                )
            )
        if offset + 7 > len(data):
            return None
        offset += 6
        name_len = data[offset]
        offset += 1
        if offset + name_len > len(data):
            return None
        try:
            name = data[offset : offset + name_len].decode("ascii")
        except UnicodeDecodeError:
            name = data[offset : offset + name_len].decode("latin1")
        offset += name_len
        emitters.append(ParticleEmitter(name, max_particles, tuple(keyframes), tuple(wfs)))
    if offset + 38 != len(data):
        return None
    has_bounds = bool(data[offset])
    bounds = struct.unpack_from("<6f", data, offset + 1)
    render_type, render_flag, material_did, _tail0 = struct.unpack_from("<IBII", data, offset + 25)
    return ParticleSystem(
        tick_rate=tick_rate,
        fade_start=fade_start,
        fade_end=fade_end,
        header_flags=header_flags,
        emitters=tuple(emitters),
        has_bounds=has_bounds,
        bounds=bounds,
        render_type=render_type,
        render_flag=render_flag,
        material_did=material_did,
    )


# --- Render materials (client_general.dat 0x2bxxxxxx) --------------------------------------


SHADER_API_NAMES: dict[int, str] = {
    0: "D3D9_SM1",
    1: "D3D9_SM2",
    2: "D3D9_SM3",
    3: "OpenGL_GLSL",
    4: "D3D10_DXBC",
}

_UV_MODIFIER_WAVEFORM_COUNTS: dict[int, int] = {1: 2, 2: 1, 3: 2, 5: 7}


@dataclass(frozen=True)
class GlslConstantVar:
    name: str
    offset: int
    size: int
    flag: int


@dataclass(frozen=True)
class GlslConstantBuffer:
    name: str
    byte_size: int
    register_count: int
    variables: tuple[GlslConstantVar, ...]


@dataclass(frozen=True)
class GlslShaderBlob:
    version: int
    attributes: tuple[int, ...]
    constant_buffers: tuple[GlslConstantBuffer, ...]
    samplers: tuple[str, ...]
    source: str


def parse_glsl_shader_blob(blob: bytes) -> Optional[GlslShaderBlob]:
    """Decode an OpenGL GLSL reflection + source shader blob (API 3 inside 0x2B)."""
    if len(blob) < 20:
        return None
    version, n_attr = struct.unpack_from("<II", blob, 0)
    offset = 8
    if offset + n_attr + 4 > len(blob):
        return None
    attrs = tuple(blob[offset : offset + n_attr])
    offset += n_attr
    (n_cb,) = struct.unpack_from("<I", blob, offset)
    offset += 4
    cbufs: list[GlslConstantBuffer] = []
    for _ in range(n_cb):
        res = _read_packed_u16(blob, offset)
        if res is None:
            return None
        nlen, offset = res
        if offset + nlen + 12 > len(blob):
            return None
        try:
            cname = blob[offset : offset + nlen].decode("ascii")
        except UnicodeDecodeError:
            return None
        offset += nlen
        csize, n_regs, n_vars = struct.unpack_from("<III", blob, offset)
        offset += 12
        vars_: list[GlslConstantVar] = []
        for _ in range(n_vars):
            res = _read_packed_u16(blob, offset)
            if res is None:
                return None
            vlen, offset = res
            if offset + vlen + 9 > len(blob):
                return None
            try:
                vname = blob[offset : offset + vlen].decode("ascii")
            except UnicodeDecodeError:
                return None
            offset += vlen
            voff, vsz = struct.unpack_from("<II", blob, offset)
            vfl = blob[offset + 8]
            offset += 9
            vars_.append(GlslConstantVar(vname, voff, vsz, vfl))
        cbufs.append(GlslConstantBuffer(cname, csize, n_regs, tuple(vars_)))
    if offset + 4 > len(blob):
        return None
    (n_samp,) = struct.unpack_from("<I", blob, offset)
    offset += 4
    samplers: list[str] = []
    for _ in range(n_samp):
        res = _read_packed_u16(blob, offset)
        if res is None:
            return None
        slen, offset = res
        if offset + slen > len(blob):
            return None
        try:
            samplers.append(blob[offset : offset + slen].decode("ascii"))
        except UnicodeDecodeError:
            return None
        offset += slen
    if offset + 4 > len(blob):
        return None
    (src_len,) = struct.unpack_from("<I", blob, offset)
    offset += 4
    if offset + src_len != len(blob):
        return None
    source = blob[offset:].decode("ascii", errors="replace")
    return GlslShaderBlob(version, attrs, tuple(cbufs), tuple(samplers), source)


@dataclass(frozen=True)
class RenderMaterialProperty:
    key: int
    family: int
    value_type: int
    value: int | tuple[float, ...] | ParticleWaveform
    bindings: tuple[tuple[int, int, int, int], ...]
    flag: int


@dataclass(frozen=True)
class RenderMaterialShaderPass:
    api: int
    vertex_shader: bytes
    pixel_shader: bytes


@dataclass(frozen=True)
class RenderMaterialTextureStage:
    name: str
    texture_did: int
    state: bytes


@dataclass(frozen=True)
class RenderMaterialUvModifier:
    mod_type: int
    stage: int
    waveforms: tuple[ParticleWaveform, ...]


@dataclass(frozen=True)
class RenderMaterialTechnique:
    flags: int
    caps_lo: int
    caps_hi: int
    unk: int
    passes: tuple[RenderMaterialShaderPass, ...]
    texture_stages: tuple[RenderMaterialTextureStage, ...]
    uv_modifiers: tuple[RenderMaterialUvModifier, ...]
    render_state: bytes


@dataclass(frozen=True)
class RenderMaterial:
    did: int
    version: int
    properties: tuple[RenderMaterialProperty, ...]
    techniques: tuple[RenderMaterialTechnique, ...]


def parse_render_material(data: bytes) -> Optional[RenderMaterial]:
    """Decode a 0x2B render material record (properties, techniques, multi-API shaders, texture stages, UV modifiers)."""
    if len(data) < 16:
        return None
    did, version, n_props = struct.unpack_from("<III", data, 0)
    if (did >> 24) != 0x2B:
        return None
    offset = 12
    props: list[RenderMaterialProperty] = []
    for _ in range(n_props):
        if offset + 10 > len(data):
            return None
        key, family, vtype = struct.unpack_from("<IHI", data, offset)
        offset += 10
        value: int | tuple[float, ...] | ParticleWaveform
        if vtype == 4:
            if offset + 4 > len(data):
                return None
            (value,) = struct.unpack_from("<I", data, offset)
            offset += 4
        elif vtype == 16:
            if offset + 16 > len(data):
                return None
            value = struct.unpack_from("<4f", data, offset)
            offset += 16
        elif vtype == 64:
            res = _read_particle_waveform(data, offset)
            if res is None:
                return None
            value, offset = res
        else:
            return None
        if offset + 4 > len(data):
            return None
        (n_bind,) = struct.unpack_from("<I", data, offset)
        offset += 4
        bind_end = offset + n_bind * 12
        if bind_end + 1 > len(data):
            return None
        bindings = tuple(struct.iter_unpack("<HHII", data[offset:bind_end]))
        flag = data[bind_end]
        offset = bind_end + 1
        props.append(RenderMaterialProperty(key, family, vtype, value, bindings, flag))

    if offset + 4 > len(data):
        return None
    (n_tech,) = struct.unpack_from("<I", data, offset)
    offset += 4
    techniques: list[RenderMaterialTechnique] = []
    for _ in range(n_tech):
        if offset + 20 > len(data):
            return None
        tflags, caps_lo, caps_hi, unk, n_passes = struct.unpack_from("<5I", data, offset)
        offset += 20
        passes: list[RenderMaterialShaderPass] = []
        for _ in range(n_passes):
            if offset + 8 > len(data):
                return None
            api, vs_len = struct.unpack_from("<II", data, offset)
            offset += 8
            if api not in SHADER_API_NAMES or offset + vs_len + 4 > len(data):
                return None
            vs = data[offset : offset + vs_len]
            offset += vs_len
            (ps_len,) = struct.unpack_from("<I", data, offset)
            offset += 4
            if offset + ps_len > len(data):
                return None
            ps = data[offset : offset + ps_len]
            offset += ps_len
            passes.append(RenderMaterialShaderPass(api, vs, ps))
        if offset + 4 > len(data):
            return None
        (n_stages,) = struct.unpack_from("<I", data, offset)
        offset += 4
        stages: list[RenderMaterialTextureStage] = []
        for _ in range(n_stages):
            res = _read_packed_u16(data, offset)
            if res is None:
                return None
            slen, offset = res
            if offset + slen + 40 > len(data):
                return None
            try:
                sname = data[offset : offset + slen].decode("ascii")
            except UnicodeDecodeError:
                sname = data[offset : offset + slen].decode("latin1")
            offset += slen
            (tex_did,) = struct.unpack_from("<I", data, offset)
            st_bytes = data[offset + 4 : offset + 40]
            offset += 40
            stages.append(RenderMaterialTextureStage(sname, tex_did, st_bytes))
        if offset + 4 > len(data):
            return None
        (n_uv,) = struct.unpack_from("<I", data, offset)
        offset += 4
        uv_mods: list[RenderMaterialUvModifier] = []
        for _ in range(n_uv):
            if offset + 5 > len(data):
                return None
            mtype = data[offset]
            (mstage,) = struct.unpack_from("<I", data, offset + 1)
            offset += 5
            n_wf = _UV_MODIFIER_WAVEFORM_COUNTS.get(mtype)
            if n_wf is None:
                return None
            mwfs: list[ParticleWaveform] = []
            for _ in range(n_wf):
                res = _read_particle_waveform(data, offset)
                if res is None:
                    return None
                mwf, offset = res
                mwfs.append(mwf)
            uv_mods.append(RenderMaterialUvModifier(mtype, mstage, tuple(mwfs)))
        if offset + 47 > len(data):
            return None
        render_state = data[offset : offset + 47]
        offset += 47
        techniques.append(
            RenderMaterialTechnique(
                tflags, caps_lo, caps_hi, unk, tuple(passes), tuple(stages), tuple(uv_mods), render_state
            )
        )
    if offset != len(data):
        return None
    return RenderMaterial(did, version, tuple(props), tuple(techniques))


# --- UI window / panel layouts (client_local_*.dat 0x22xxxxxx) -----------------------------


@dataclass(frozen=True)
class UiWindowSubItem:
    tag: int
    payload: tuple[Any, ...]


@dataclass(frozen=True)
class UiWindowState:
    state_id: int
    header: bytes
    properties: tuple[tuple[int, Any], ...]
    sub_items: tuple[UiWindowSubItem, ...]


@dataclass(frozen=True)
class UiWindowElement:
    element_id: int
    base_element_id: int
    flag: int
    x: int
    y: int
    width: int
    height: int
    z_order: int
    properties: tuple[tuple[int, Any], ...]
    sub_items: tuple[UiWindowSubItem, ...]
    flags: int
    ref_element_id: int
    ref_layout_did: int
    anchors: tuple[int, int, int, int]
    states: tuple[UiWindowState, ...]
    children: tuple["UiWindowElement", ...]


@dataclass(frozen=True)
class UiWindowLayout:
    did: int
    canvas_width: int
    canvas_height: int
    version: int
    roots: tuple[UiWindowElement, ...]


def _read_ui_window_sub_item(
    data: bytes, offset: int, *, tag5_has_path: bool
) -> Optional[tuple[UiWindowSubItem, int]]:
    if offset + 8 > len(data):
        return None
    t1, t2 = struct.unpack_from("<II", data, offset)
    if t1 != t2:
        return None
    offset += 8
    if t1 == 2:
        if offset + 4 > len(data):
            return None
        (did,) = struct.unpack_from("<I", data, offset)
        return UiWindowSubItem(t1, (did,)), offset + 4
    if t1 == 3:
        if offset + 13 > len(data):
            return None
        dur, mode, loop, nf = struct.unpack_from("<fIBI", data, offset)
        offset += 13
        end = offset + nf * 4
        if end > len(data):
            return None
        frames = struct.unpack_from(f"<{nf}I", data, offset)
        return UiWindowSubItem(t1, (dur, mode, loop, frames)), end
    if t1 == 4:
        if offset + 12 > len(data):
            return None
        did, w, h = struct.unpack_from("<III", data, offset)
        return UiWindowSubItem(t1, (did, w, h)), offset + 12
    if t1 == 5:
        if offset + 8 > len(data):
            return None
        did, mode = struct.unpack_from("<II", data, offset)
        offset += 8
        path = ""
        if tag5_has_path:
            res = _read_packed_u16(data, offset)
            if res is None:
                return None
            slen, offset = res
            if offset + slen > len(data):
                return None
            path = data[offset : offset + slen].decode("latin1")
            offset += slen
        return UiWindowSubItem(t1, (did, mode, path)), offset
    if t1 in (6, 7, 10):
        if offset + 8 > len(data):
            return None
        a, b = struct.unpack_from("<If", data, offset)
        return UiWindowSubItem(t1, (a, b)), offset + 8
    if t1 == 8:
        if offset + 8 > len(data):
            return None
        a, b = struct.unpack_from("<ff", data, offset)
        return UiWindowSubItem(t1, (a, b)), offset + 8
    if t1 == 9:
        if offset + 4 > len(data):
            return None
        (did,) = struct.unpack_from("<I", data, offset)
        return UiWindowSubItem(t1, (did,)), offset + 4
    if t1 == 11:
        if offset + 12 > len(data):
            return None
        vals = struct.unpack_from("<3f", data, offset)
        return UiWindowSubItem(t1, vals), offset + 12
    if t1 == 12:
        if offset + 4 > len(data):
            return None
        (u0,) = struct.unpack_from("<I", data, offset)
        offset += 4
        res = _read_packed_u16(data, offset)
        if res is None:
            return None
        slen, offset = res
        if offset + slen + 1 > len(data):
            return None
        path = data[offset : offset + slen].decode("latin1")
        flag = data[offset + slen]
        return UiWindowSubItem(t1, (u0, path, flag)), offset + slen + 1
    if t1 == 14:
        if offset + 12 > len(data):
            return None
        vals = struct.unpack_from("<3I", data, offset)
        return UiWindowSubItem(t1, vals), offset + 12
    return None


def _read_ui_window_props_and_subs(
    data: bytes,
    offset: int,
    prop_defs: dict[int, Any],
    *,
    tag5_has_path: bool,
) -> Optional[tuple[tuple[tuple[int, Any], ...], tuple[UiWindowSubItem, ...], int]]:
    from .weenie_reader import decode_property_value

    res = _read_packed_u16(data, offset)
    if res is None:
        return None
    n_props, offset = res
    props: list[tuple[int, Any]] = []
    for _ in range(n_props):
        if offset + 8 > len(data):
            return None
        p1, p2 = struct.unpack_from("<II", data, offset)
        if p1 != p2:
            return None
        offset += 8
        pdef = prop_defs.get(p1)
        if pdef is None:
            return None
        val, new_offset = decode_property_value(data, offset, pdef, prop_defs)
        if new_offset <= offset and pdef.data_type not in (6, 16, 17):
            return None
        offset = new_offset
        props.append((p1, val))
    res = _read_packed_u16(data, offset)
    if res is None:
        return None
    n_subs, offset = res
    subs: list[UiWindowSubItem] = []
    for _ in range(n_subs):
        sres = _read_ui_window_sub_item(data, offset, tag5_has_path=tag5_has_path)
        if sres is None:
            return None
        item, offset = sres
        subs.append(item)
    return tuple(props), tuple(subs), offset


def _parse_ui_window_element(
    data: bytes,
    offset: int,
    prop_defs: dict[int, Any],
    *,
    tag5_has_path: bool,
    depth: int = 0,
) -> Optional[tuple[UiWindowElement, int]]:
    if depth > 64 or offset + 31 > len(data):
        return None
    elem_id, base_id = struct.unpack_from("<II", data, offset)
    flag = data[offset + 8]
    x, y, w, h, z = struct.unpack_from("<iiiiI", data, offset + 9)
    offset += 31  # 8 + 1 + 20 + 2 (ua, ub)
    ps = _read_ui_window_props_and_subs(data, offset, prop_defs, tag5_has_path=tag5_has_path)
    if ps is None:
        return None
    props, subs, offset = ps
    if offset + 40 > len(data):
        return None
    _unk_after, elem_id2, eflags, ref_elem, ref_layout, _unk2 = struct.unpack_from(
        "<6I", data, offset
    )
    if elem_id2 != elem_id:
        return None
    anchors = struct.unpack_from("<4I", data, offset + 24)
    offset += 40
    if offset + 1 > len(data):
        return None
    offset += 1  # state table version byte
    res = _read_packed_u16(data, offset)
    if res is None:
        return None
    n_states, offset = res
    states: list[UiWindowState] = []
    for _ in range(n_states):
        if offset + 31 > len(data):
            return None
        s1, s2 = struct.unpack_from("<II", data, offset)
        if s1 != s2:
            return None
        st_hdr = data[offset + 8 : offset + 31]
        offset += 31
        sps = _read_ui_window_props_and_subs(data, offset, prop_defs, tag5_has_path=tag5_has_path)
        if sps is None:
            return None
        st_props, st_subs, offset = sps
        states.append(UiWindowState(s1, st_hdr, st_props, st_subs))
    if offset + 1 > len(data):
        return None
    offset += 1  # child list version byte
    res = _read_packed_u16(data, offset)
    if res is None:
        return None
    n_children, offset = res
    children: list[UiWindowElement] = []
    for _ in range(n_children):
        cres = _parse_ui_window_element(
            data, offset, prop_defs, tag5_has_path=tag5_has_path, depth=depth + 1
        )
        if cres is None:
            return None
        child, offset = cres
        children.append(child)
    return (
        UiWindowElement(
            element_id=elem_id,
            base_element_id=base_id,
            flag=flag,
            x=x,
            y=y,
            width=w,
            height=h,
            z_order=z,
            properties=props,
            sub_items=subs,
            flags=eflags,
            ref_element_id=ref_elem,
            ref_layout_did=ref_layout,
            anchors=anchors,
            states=tuple(states),
            children=tuple(children),
        ),
        offset,
    )


def parse_ui_window_layout(
    data: bytes, prop_defs: dict[int, Any]
) -> Optional[UiWindowLayout]:
    """Decode a 0x22 UI window/panel layout record (recursive widgets, properties, states, and sub-items).

    `prop_defs` is the Master PropertyList dict from `property_schema.load_ddo_property_definitions`.
    """
    if len(data) < 14:
        return None
    did, canvas_w, canvas_h = struct.unpack_from("<III", data, 0)
    if (did >> 24) != 0x22:
        return None
    version = data[12]
    for tag5_has_path in (True, False):
        res = _read_packed_u16(data, 13)
        if res is None:
            return None
        n_roots, offset = res
        roots: list[UiWindowElement] = []
        ok = True
        for _ in range(n_roots):
            eres = _parse_ui_window_element(
                data, offset, prop_defs, tag5_has_path=tag5_has_path
            )
            if eres is None:
                ok = False
                break
            elem, offset = eres
            roots.append(elem)
        if ok and offset == len(data):
            return UiWindowLayout(did, canvas_w, canvas_h, version, tuple(roots))
    return None


# --- Localization, taboo filter, name rules, and Huffman tables ----------------------------


@dataclass(frozen=True)
class TabooListMeta:
    name: str
    mode: int
    flags: int


@dataclass(frozen=True)
class TabooFilter:
    did: int
    lists: tuple[TabooListMeta, ...]
    sections: tuple[tuple[str, tuple[str, ...]], ...]


def parse_taboo_filter(data: bytes) -> Optional[TabooFilter]:
    """Decode the 0x0EBADA55 profanity / taboo word filter in client_local_*.dat."""
    if len(data) < 10:
        return None
    did, n_lists = struct.unpack_from("<II", data, 0)
    if did != 0x0EBADA55:
        return None
    offset = 8
    lists: list[TabooListMeta] = []
    for _ in range(n_lists):
        if offset >= len(data):
            return None
        slen = data[offset]
        offset += 1
        if offset + slen + 8 > len(data):
            return None
        try:
            name = data[offset : offset + slen].decode("ascii")
        except UnicodeDecodeError:
            return None
        offset += slen
        mode, flags = struct.unpack_from("<II", data, offset)
        offset += 8
        lists.append(TabooListMeta(name, mode, flags))
    if offset + 2 > len(data):
        return None
    _tag, n_sections = data[offset], data[offset + 1]
    offset += 2
    sections: list[tuple[str, tuple[str, ...]]] = []
    for _ in range(n_sections):
        if offset >= len(data):
            return None
        slen = data[offset]
        offset += 1
        if offset + slen + 4 > len(data):
            return None
        try:
            sec_name = data[offset : offset + slen].decode("ascii")
        except UnicodeDecodeError:
            return None
        offset += slen
        (word_count,) = struct.unpack_from("<I", data, offset)
        offset += 4
        words: list[str] = []
        for _ in range(word_count):
            res = _read_packed_u16(data, offset)
            if res is None:
                return None
            wlen, offset = res
            end = offset + wlen * 2
            if end > len(data):
                return None
            try:
                words.append(data[offset:end].decode("utf-16-le"))
            except UnicodeDecodeError:
                return None
            offset = end
        sections.append((sec_name, tuple(words)))
    if offset != len(data):
        return None
    return TabooFilter(did, tuple(lists), tuple(sections))


@dataclass(frozen=True)
class LocaleRules:
    version: int
    radix: int
    u2: int
    grouping_size: int
    digits: str
    decimal_separator: str
    thousands_separator: str
    negative_format: str
    empty_tag: str
    grammar_flag: int
    grammar_tags: tuple[str, ...]
    font_did: int


def _read_utf16_packed(data: bytes, offset: int) -> Optional[tuple[str, int]]:
    res = _read_packed_u16(data, offset)
    if res is None:
        return None
    clen, offset = res
    end = offset + clen * 2
    if end > len(data):
        return None
    try:
        return data[offset:end].decode("utf-16-le"), end
    except UnicodeDecodeError:
        return None


def parse_locale_rules(data: bytes) -> Optional[LocaleRules]:
    """Decode the 0x58000000 locale number/grammar formatting record in client_local_*.dat."""
    if len(data) < 23:
        return None
    version, radix, u2, _b8, grouping_size, _b10 = struct.unpack_from("<IHHBBB", data, 0)
    offset = 11
    lead: list[str] = []
    for _ in range(5):
        res = _read_utf16_packed(data, offset)
        if res is None:
            return None
        s, offset = res
        lead.append(s)
    if offset + 4 > len(data):
        return None
    (grammar_flag,) = struct.unpack_from("<I", data, offset)
    offset += 4
    grammar_tags: list[str] = []
    for _ in range(5):
        res = _read_utf16_packed(data, offset)
        if res is None:
            return None
        s, offset = res
        grammar_tags.append(s)
    if offset + 12 != len(data):
        return None
    font_did, _z0, _z1 = struct.unpack_from("<III", data, offset)
    return LocaleRules(
        version=version,
        radix=radix,
        u2=u2,
        grouping_size=grouping_size,
        digits=lead[0],
        decimal_separator=lead[1],
        thousands_separator=lead[2],
        negative_format=lead[3],
        empty_tag=lead[4],
        grammar_flag=grammar_flag,
        grammar_tags=tuple(grammar_tags),
        font_did=font_did,
    )


@dataclass(frozen=True)
class NameCharRule:
    mask: int
    allowed_chars: str
    ranges: tuple[tuple[int, ...], ...]


@dataclass(frozen=True)
class NameRuleSection:
    language_id: int
    params: tuple[int, ...]
    digraphs: tuple[str, ...]
    extra_chars_a: str
    extra_chars_b: str
    rules: tuple[NameCharRule, ...]
    property_ids: tuple[int, ...]


@dataclass(frozen=True)
class NameRules:
    did: int
    version: int
    sections: tuple[NameRuleSection, ...]


def parse_name_rules(data: bytes) -> Optional[NameRules]:
    """Decode the 0x0E200000 character-name validation rules record in client_general.dat."""
    if len(data) < 6:
        return None
    did, version, n_sections = struct.unpack_from("<IBB", data, 0)
    if did != 0x0E200000:
        return None
    offset = 6
    sections: list[NameRuleSection] = []
    for _ in range(n_sections):
        if offset + 36 > len(data):
            return None
        vals = struct.unpack_from("<9I", data, offset)
        offset += 36
        n_digraphs = vals[8]
        digraphs: list[str] = []
        for _ in range(n_digraphs):
            res = _read_utf16_packed(data, offset)
            if res is None:
                return None
            s, offset = res
            digraphs.append(s)
        res = _read_utf16_packed(data, offset)
        if res is None:
            return None
        extra_a, offset = res
        res = _read_utf16_packed(data, offset)
        if res is None:
            return None
        extra_b, offset = res
        if offset + 2 > len(data):
            return None
        _tbl_ver, n_rules = data[offset], data[offset + 1]
        offset += 2
        rules: list[NameCharRule] = []
        for _ in range(n_rules):
            if offset + 4 > len(data):
                return None
            (mask,) = struct.unpack_from("<I", data, offset)
            offset += 4
            res = _read_utf16_packed(data, offset)
            if res is None:
                return None
            allowed, offset = res
            if offset + 4 > len(data):
                return None
            (n_ranges,) = struct.unpack_from("<I", data, offset)
            offset += 4
            ranges: list[tuple[int, ...]] = []
            for _ in range(n_ranges):
                rres = _read_packed_u16(data, offset)
                if rres is None:
                    return None
                rlen, offset = rres
                end = offset + rlen * 2
                if end > len(data):
                    return None
                ranges.append(struct.unpack_from(f"<{rlen}H", data, offset))
                offset = end
            rules.append(NameCharRule(mask, allowed, tuple(ranges)))
        if offset + 5 > len(data):
            return None
        offset += 1  # tail version byte
        (n_props,) = struct.unpack_from("<I", data, offset)
        offset += 4
        props_end = offset + n_props * 4
        if props_end + 1 > len(data):
            return None
        prop_ids = struct.unpack_from(f"<{n_props}I", data, offset)
        offset = props_end + 1  # trailing byte
        sections.append(
            NameRuleSection(
                language_id=vals[0],
                params=vals[1:8],
                digraphs=tuple(digraphs),
                extra_chars_a=extra_a,
                extra_chars_b=extra_b,
                rules=tuple(rules),
                property_ids=prop_ids,
            )
        )
    if offset != len(data):
        return None
    return NameRules(did, version, tuple(sections))


@dataclass(frozen=True)
class CompressionTable:
    guid_a: bytes
    guid_b: bytes
    target_did: int
    has_table: bool
    node_count: int
    payload: bytes


def parse_compression_table(data: bytes) -> Optional[CompressionTable]:
    """Decode a 0x0E010000..02 static packet compression table or descriptor in client_general.dat."""
    if len(data) < 44:
        return None
    guid_a = data[0:16]
    guid_b = data[16:32]
    target_did, has_table, table_bytes = struct.unpack_from("<III", data, 32)
    if has_table not in (0, 1):
        return None
    if 44 + table_bytes != len(data):
        return None
    node_count = 0
    if has_table:
        if table_bytes < 4:
            return None
        (node_count,) = struct.unpack_from("<I", data, 44)
    return CompressionTable(
        guid_a=guid_a,
        guid_b=guid_b,
        target_did=target_did,
        has_table=bool(has_table),
        node_count=node_count,
        payload=data[44:],
    )


@dataclass(frozen=True)
class HuffmanLeaf:
    symbol: bytes
    bit_length: int
    code: int


@dataclass(frozen=True)
class HuffmanTree:
    leaves: tuple[HuffmanLeaf, ...]
    internal_nodes: tuple[tuple[int, int], ...]


def parse_huffman_tree(table: CompressionTable) -> Optional[HuffmanTree]:
    """Decode all leaf symbols and internal binary-tree nodes from a 0x0E010000..01 table."""
    if not table.has_table or len(table.payload) < 4:
        return None
    raw = table.payload
    (n_nodes,) = struct.unpack_from("<I", raw, 0)
    pos = 4
    leaves: list[HuffmanLeaf] = []
    internals: list[tuple[int, int]] = []
    for _ in range(n_nodes):
        if pos >= len(raw):
            return None
        kind = raw[pos]
        pos += 1
        if kind == 1:
            if pos >= len(raw):
                return None
            slen = raw[pos]
            pos += 1
            if pos + slen + 1 > len(raw):
                return None
            sym = raw[pos : pos + slen]
            pos += slen
            blen = raw[pos]
            pos += 1
            cbytes = (blen // 8) + 1
            if pos + cbytes > len(raw):
                return None
            code = int.from_bytes(raw[pos : pos + cbytes], "little")
            pos += cbytes
            leaves.append(HuffmanLeaf(sym, blen, code))
        elif kind == 0:
            if pos + 4 > len(raw):
                return None
            left, right = struct.unpack_from("<HH", raw, pos)
            pos += 4
            internals.append((left, right))
        else:
            return None
    if pos != len(raw):
        return None
    return HuffmanTree(tuple(leaves), tuple(internals))


# --- Exact sequential world places table (client_general.dat 0x0e000006) -------------------


@dataclass(frozen=True)
class PlaceEntry:
    flags: int
    region: int
    landblock: tuple[int, int]
    room: int
    position: tuple[float, float, float]
    rotation: tuple[float, float, float, float]
    area: int
    template: int
    place_id: int
    extra_word: int
    label: Any
    icon_did: int
    tail_bytes: bytes


def parse_places_table_exact(data: bytes) -> Optional[tuple[PlaceEntry, ...]]:
    """Sequentially decode all 10,636 entries of 0x0E000006 to exact EOF (977,940/977,940 B)."""
    from .weenie_reader import _decode_string_info

    if len(data) < 8:
        return None
    did, count = struct.unpack_from("<II", data, 0)
    if did != 0x0E000006:
        return None
    pos = 8
    out: list[PlaceEntry] = []
    for _ in range(count):
        if pos + 4 > len(data):
            return None
        flags, region, bx, by = data[pos], data[pos + 1], data[pos + 2], data[pos + 3]
        pos += 4
        room = 0
        if flags & 0x01:
            if pos + 2 > len(data):
                return None
            (room,) = struct.unpack_from("<H", data, pos)
            pos += 2
        position = (0.0, 0.0, 0.0)
        if flags & 0x02:
            if pos + 12 > len(data):
                return None
            position = struct.unpack_from("<3f", data, pos)
            pos += 12
        rotation = (1.0, 0.0, 0.0, 0.0)
        if flags & 0x20:
            if pos + 16 > len(data):
                return None
            rotation = struct.unpack_from("<4f", data, pos)
            pos += 16
        if pos + 20 > len(data):
            return None
        area, _zero, tmpl, place_id, extra_word = struct.unpack_from("<5I", data, pos)
        pos += 20
        label, new_pos = _decode_string_info(data, pos)
        if new_pos <= pos:
            return None
        pos = new_pos
        if pos + 31 > len(data):
            return None
        (icon_did,) = struct.unpack_from("<I", data, pos)
        tail = data[pos + 4 : pos + 31]
        pos += 31
        out.append(
            PlaceEntry(
                flags=flags,
                region=region,
                landblock=(bx, by),
                room=room,
                position=position,
                rotation=rotation,
                area=area,
                template=tmpl,
                place_id=place_id,
                extra_word=extra_word,
                label=label,
                icon_did=icon_did,
                tail_bytes=tail,
            )
        )
    if pos != len(data):
        return None
    return tuple(out)


# --- Complete animation container + per-bone weights (client_anim.dat 0x05xxxxxx) ----------


@dataclass(frozen=True)
class AnimationContainer:
    did: int
    duration: float
    tracks: int
    has_secondary_havok: bool
    primary_havok: bytes
    secondary_havok: bytes
    bone_weights: tuple[float, ...]


def parse_animation_container(data: bytes, did: int = 0) -> Optional[AnimationContainer]:
    """Decode a 0x05 animation record end-to-end (primary Havok blob, optional secondary Havok
    blob when flag == 1, and packed per-bone float blend weight array). 11,088/11,088 exact."""
    if len(data) < 14:
        return None
    duration, tracks, fl, hk1_size = struct.unpack_from("<fIBI", data, 0)
    if fl not in (0, 1):
        return None
    pos = 13 + hk1_size
    if pos > len(data):
        return None
    hk1 = data[13:pos]
    hk2 = b""
    if fl == 1:
        if pos + 4 > len(data):
            return None
        (hk2_size,) = struct.unpack_from("<I", data, pos)
        pos += 4
        if pos + hk2_size > len(data):
            return None
        hk2 = data[pos : pos + hk2_size]
        pos += hk2_size
    res = _read_packed_u16(data, pos)
    if res is None:
        return None
    nw, pos = res
    weights_end = pos + nw * 4
    if weights_end != len(data):
        return None
    weights = struct.unpack_from(f"<{nw}f", data, pos)
    return AnimationContainer(
        did=did,
        duration=duration,
        tracks=tracks,
        has_secondary_havok=bool(fl),
        primary_havok=hk1,
        secondary_havok=hk2,
        bone_weights=weights,
    )


# --- Full room mesh decoder (client_general.dat 0x01xxxxxx) --------------------------------


@dataclass(frozen=True)
class RoomBspNode:
    tag: bytes
    plane: tuple[float, float, float, float]
    children: tuple["RoomBspNode", ...]


@dataclass(frozen=True)
class RoomPortalPolygon:
    portal_type: int
    points: tuple[tuple[float, float, float], ...]


@dataclass(frozen=True)
class RoomMeshFull:
    did: int
    collision_vertices: tuple[tuple[float, float, float], ...]
    collision_triangles: tuple[tuple[int, int, int], ...]
    collision_mopp: bytes
    bsp_root: RoomBspNode
    portals: tuple[RoomPortalPolygon, ...]
    wall_polygons: tuple[tuple[tuple[float, float, float], ...], ...]
    hull_vertices: tuple[tuple[float, float, float], ...]
    properties: tuple[tuple[int, Any], ...]
    render_geometry: MeshGeometry
    render_sections: MeshSections


_ROOM_BSP_LEAF_TAGS = (b"LFPB", b"FAEL")
_ROOM_BSP_ONE_CHILD_TAGS = (b"--PB",)
_ROOM_BSP_TWO_CHILD_TAGS = (b"BPBP", b"nIPB", b"NIPB", b"nOPB", b"BPnI", b"nIpB", b"NnpB")
_ROOM_BSP_ALL_TAGS = _ROOM_BSP_LEAF_TAGS + _ROOM_BSP_ONE_CHILD_TAGS + _ROOM_BSP_TWO_CHILD_TAGS


def _parse_room_bsp(data: bytes, pos: int, depth: int = 0) -> Optional[tuple[RoomBspNode, int]]:
    if depth > 256 or pos + 20 > len(data):
        return None
    tag = data[pos : pos + 4]
    plane = struct.unpack_from("<4f", data, pos + 4)
    pos += 20
    if tag in _ROOM_BSP_LEAF_TAGS:
        return RoomBspNode(tag, plane, ()), pos
    if tag in _ROOM_BSP_ONE_CHILD_TAGS:
        res = _parse_room_bsp(data, pos, depth + 1)
        if res is None:
            return None
        child, pos = res
        return RoomBspNode(tag, plane, (child,)), pos
    if tag in _ROOM_BSP_TWO_CHILD_TAGS:
        r1 = _parse_room_bsp(data, pos, depth + 1)
        if r1 is None:
            return None
        c1, pos = r1
        r2 = _parse_room_bsp(data, pos, depth + 1)
        if r2 is None:
            return None
        c2, pos = r2
        return RoomBspNode(tag, plane, (c1, c2)), pos
    return None


def parse_room_mesh_full(
    data: bytes, prop_defs: dict[int, Any]
) -> Optional[RoomMeshFull]:
    """Decode a 0x01 room record end-to-end: collision shell + MOPP, BSP tree, portals,
    occlusion wall polygons, hull vertices, room PropertyCollection, and embedded 0x06 render
    geometry + welded topology + spatial MOPP sections. 556/556 (100%) in client_general.dat."""
    from .weenie_reader import decode_property_value

    if len(data) < 25:
        return None
    (did,) = struct.unpack_from("<I", data, 0)
    if (did >> 24) != 0x01:
        return None
    has_col = data[4]
    if has_col not in (0, 1):
        return None
    pos = 5
    col_verts: tuple[tuple[float, float, float], ...] = ()
    col_tris: tuple[tuple[int, int, int], ...] = ()
    col_mopp = b""
    if has_col:
        res = _read_packed_u16(data, pos)
        if res is None:
            return None
        nv, pos = res
        vend = pos + nv * 12
        if vend >= len(data):
            return None
        col_verts = tuple(struct.iter_unpack("<3f", data[pos:vend]))
        res = _read_packed_u16(data, vend)
        if res is None:
            return None
        nt, pos = res
        tend = pos + nt * 6
        if tend >= len(data):
            return None
        col_tris = tuple(struct.iter_unpack("<3H", data[pos:tend]))
        pos = tend
        has_mopp = data[pos]
        pos += 1
        if has_mopp not in (0, 1):
            return None
        if has_mopp:
            if pos + 20 > len(data):
                return None
            (mlen,) = struct.unpack_from("<I", data, pos + 16)
            pos += 20
            if pos + mlen > len(data):
                return None
            col_mopp = data[pos : pos + mlen]
            pos += mlen
        if pos + 5 <= len(data) and data[pos] in (0, 1) and data[pos + 1 : pos + 5] in _ROOM_BSP_ALL_TAGS:
            pos += 1

    bsp_res = _parse_room_bsp(data, pos)
    if bsp_res is None:
        return None
    bsp_root, pos = bsp_res

    if pos + 4 > len(data):
        return None
    (n_portals,) = struct.unpack_from("<I", data, pos)
    pos += 4
    portals: list[RoomPortalPolygon] = []
    for _ in range(n_portals):
        if pos + 5 > len(data):
            return None
        ptype = data[pos]
        (n_pts,) = struct.unpack_from("<I", data, pos + 1)
        pos += 5
        pend = pos + n_pts * 12
        if pend > len(data):
            return None
        pts = tuple(struct.iter_unpack("<3f", data[pos:pend]))
        pos = pend
        portals.append(RoomPortalPolygon(ptype, pts))

    if pos + 4 > len(data):
        return None
    (n_walls,) = struct.unpack_from("<I", data, pos)
    pos += 4
    walls: list[tuple[tuple[float, float, float], ...]] = []
    for _ in range(n_walls):
        if pos + 4 > len(data):
            return None
        (n_pts,) = struct.unpack_from("<I", data, pos)
        pos += 4
        wend = pos + n_pts * 12
        if wend > len(data):
            return None
        walls.append(tuple(struct.iter_unpack("<3f", data[pos:wend])))
        pos = wend

    res = _read_packed_u16(data, pos)
    if res is None:
        return None
    nhv, pos = res
    hvend = pos + nhv * 12
    if hvend + 2 > len(data):
        return None
    hull_verts = tuple(struct.iter_unpack("<3f", data[pos:hvend]))
    pos = hvend

    # Room PropertyCollection: u8 version, packed count, (pid, pid, value)...
    pos += 1
    res = _read_packed_u16(data, pos)
    if res is None:
        return None
    n_props, pos = res
    props: list[tuple[int, Any]] = []
    for _ in range(n_props):
        if pos + 8 > len(data):
            return None
        p1, p2 = struct.unpack_from("<II", data, pos)
        if p1 != p2:
            return None
        pos += 8
        pdef = prop_defs.get(p1)
        if pdef is None:
            return None
        val, new_pos = decode_property_value(data, pos, pdef, prop_defs)
        if new_pos <= pos and pdef.data_type not in (6, 16, 17):
            return None
        pos = new_pos
        props.append((p1, val))

    if pos + 5 > len(data):
        return None
    # Prefix before embedded 0x06 render mesh: u32 (1), u8 (0), then u32 header_word (2) + materials...
    synthetic_06 = struct.pack("<I", 0x06000000 | (did & 0x00FFFFFF)) + data[pos + 5 :]
    render_geom = parse_mesh_geometry(synthetic_06)
    if render_geom is None:
        return None
    render_secs = parse_mesh_sections(synthetic_06, render_geom)
    if render_secs is None or render_secs.trailing_bytes not in (b"", b"\x00", b"\x01", b"\x01\x00"):
        return None
    return RoomMeshFull(
        did=did,
        collision_vertices=col_verts,
        collision_triangles=col_tris,
        collision_mopp=col_mopp,
        bsp_root=bsp_root,
        portals=tuple(portals),
        wall_polygons=tuple(walls),
        hull_vertices=hull_verts,
        properties=tuple(props),
        render_geometry=render_geom,
        render_sections=render_secs,
    )

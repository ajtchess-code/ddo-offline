import struct

from ddo_offline import graphics_records as G
from ddo_offline.havok_tagfile import MAGIC, read_tagfile


def _z(v):  # zig-zag LEB128 for small values
    v = (v << 1) ^ (v >> 63)
    out = b""
    while True:
        b = v & 0x7F
        v >>= 7
        out += bytes([b | (0x80 if v else 0)])
        if not v:
            return out


def _s(text):
    return _z(len(text)) + text.encode()


def _skeleton_tagfile():
    t = MAGIC + _z(1) + _z(3)
    t += _z(2) + _s("hkBaseObject") + _z(0) + _z(0) + _z(0)
    t += _z(2) + _s("hkaBone") + _z(0) + _z(0) + _z(2) + _s("name") + _z(10) + _s("lockTranslation") + _z(1)
    t += _z(2) + _s("hkaSkeleton") + _z(3) + _z(1) + _z(2)
    t += _s("name") + _z(10) + _s("bones") + _z(0x19) + _s("hkaBone")
    # object: class 3, members name+bones present, name "Root", bones: 2 x (name present)
    t += _z(4) + _z(3) + bytes([0b11]) + _s("Root") + _z(2) + bytes([0b01]) + _s("pelvis") + _s("spine")
    return t + _z(7)


def test_tagfile_classes_and_objects():
    r = read_tagfile(_skeleton_tagfile())
    assert r.version == 3 and [c.name for c in r.classes[1:]] == ["hkBaseObject", "hkaBone", "hkaSkeleton"]
    sk = r.objects[0]
    assert sk["name"] == "Root" and [b["name"] for b in sk["bones"]] == ["pelvis", "spine"]


def test_setup_and_animation_headers():
    setup = struct.pack("<II", 0x04000205, 0) + _skeleton_tagfile() + b"\x01\x02"
    s = G.parse_setup(setup)
    assert s.did == 0x04000205 and s.bones == ["pelvis", "spine"] and s.tail == b"\x01\x02"
    anim = G.parse_animation(struct.pack("<fIBI", 1.6, 58, 1, 0) + b"\0" * 8, did=0x05000001)
    assert abs(anim.duration - 1.6) < 1e-6 and anim.tracks == 58 and anim.kind == ""


def test_sound_material_texture():
    snd = G.parse_sound_info(struct.pack("<II5fI", 0x2A000000, 1, -1, -1, 1, 75, 50, 0x0A00705F))
    assert snd.min_distance == 75 and snd.max_distance == 50 and snd.wave == 0x0A00705F
    mi = G.parse_material_instance(struct.pack("<IIIII", 0x3100038C, 0x2B00030D, 2, 1, 0x3000044F) + b"\x01\x00")
    assert mi.material == 0x2B00030D and mi.modifiers == [0x3000044F] and mi.flags == 1
    tex = G.parse_render_texture(struct.pack("<IBI", 0x40000755, 2, 2) + struct.pack("<II", 0x4100443B, 0x4100443C)
                                 + struct.pack("<II", 0, 15))
    assert tex.levels == [0x4100443B, 0x4100443C] and tex.extra == struct.pack("<II", 0, 15)


def test_render_texture_flag_and_six_surface_levels():
    footer = struct.pack("<II", 0, 15)
    flagged = struct.pack("<IBI", 0x400010C6, 2, 0x101) + struct.pack("<I", 0x4100A9A4)
    ordinary = G.parse_render_texture(flagged + footer)
    assert ordinary.levels == [0x4100A9A4]
    assert ordinary.level_flags == 1

    ids = tuple(range(0x41000001, 0x4100000D))
    cube = struct.pack("<IBI12I", 0x400000A8, 4, 2, *ids)
    texture = G.parse_render_texture(cube + footer)
    assert texture.levels == list(ids)
    assert texture.surfaces_per_level == 6 and texture.extra == footer
    assert G.parse_render_texture(cube[:-1]) is None


def test_material_modifier_extended_float_block():
    footer = bytes(5)
    data = struct.pack("<IIIHII10f", 0x300035B9, 1, 1043, 1000, 64, 10, *range(10))
    data += footer + struct.pack("<I4f", 2, 1, 100, 2, 200) + footer
    modifier, = G.parse_material_modifiers(data)
    assert modifier.component_count == 10
    assert modifier.value == tuple(range(10))
    assert modifier.extra_pairs == ((1, 100), (2, 200))
    assert G.parse_material_modifiers(data[:-1]) is None


def test_region_description_preserves_table_permutations():
    data = bytearray(124)
    struct.pack_into("<III", data, 0, 0x0F000002, 3, 0x41000000)
    links = (0x11000002, 0x12000003, 0x14000003, 0x15000002,
             0x16000003, 0x17000003, 0x18000003, 0x19000003)
    for offset, link in zip((54, 64, 74, 84, 94, 104, 114, 120), links):
        struct.pack_into("<I", data, offset, link)
    record = G.parse_region_description(bytes(data))
    assert record.region == 3 and record.linked_tables == links
    assert G.parse_region_description(bytes(data[:-1])) is None


def test_regional_sky_table_has_repeated_property_ids():
    data = struct.pack("<IIBBIIIBI", 0x18000000, 0, 1, 5, 1911, 1911, 267, 1, 2)
    data += struct.pack("<4I", 1911, 0x10000010, 1911, 0x10000014)
    record = G.parse_regional_local_sky(data + b"tail")
    assert record.default_sky == 267
    assert record.sky_values == (0x10000010, 0x10000014)
    assert record.remaining == b"tail"
    assert G.parse_regional_local_sky(data[:-1]) is None


def test_regional_properties_decode_density_and_area_templates():
    data = struct.pack("<IIBB", 0x18000000, 0, 1, 2)
    data += struct.pack("<IIIBIIf", 59, 59, 258, 0, 1, 59, 2.5)
    data += struct.pack("<IIIBIII", 1601, 1601, 521, 1, 1, 1601, 0x7000279D)
    density, areas = G.parse_regional_properties(data)
    assert (density.property_id, density.values) == (59, (2.5,))
    assert (areas.property_id, areas.values) == (1601, (0x7000279D,))
    assert G.parse_regional_properties(data + b"tail") is None
    assert G.parse_regional_properties(data[:-1]) is None


def test_water_description_links_material_and_entity():
    header = struct.pack("<I", 0x16000000) + bytes(18) + bytes([1])
    row = struct.pack("<IBI16sIf", 2, 0, 0x31000F77, bytes(16), 0x47001B5D, 24)
    record = G.parse_water_description(header + row)
    entry, = record.materials
    assert (entry.key, entry.material_did, entry.entity_description_did, entry.value) == (
        2, 0x31000F77, 0x47001B5D, 24,
    )
    assert G.parse_water_description(header + row[:-1]) is None


def test_terrain_material_labels_and_texture_links():
    name = b"Vale_Cliff_Top"
    entry = struct.pack("<IB", 0, len(name)) + name
    entry += struct.pack("<IIff", 328, 0x40000CFF, 0.125, 0.25) + b"\0" * 54
    data = struct.pack("<II", 0x19000000, 1) + entry
    material, = G.parse_terrain_materials(data)
    assert (material.key, material.name, material.texture_did) == (0, "Vale_Cliff_Top", 0x40000CFF)
    assert material.scale_values == (0.125, 0.25)
    assert G.parse_terrain_materials(data[:8]) is None


def test_places_table():
    head = struct.pack("<II", 0x0E000006, 2)
    with_rot = bytes([0x7B, 1, 0x01, 0x35]) + struct.pack("<H", 14) + struct.pack("<3f", -38.1, -44.7, -232.1)
    with_rot += struct.pack("<4f", 0.92, 0, 0, 0.38) + struct.pack("<III", 0x70033B68, 0, 0x70005FD0) + b"\x94\x06" + b"\0" * 20
    no_rot = bytes([0x5B, 2, 0x02, 0x93]) + struct.pack("<H", 0) + struct.pack("<3f", 444.98, 100.1, -267.4)
    no_rot += struct.pack("<III", 0x7003DAEA, 0, 0x70005FCD) + b"\0" * 20
    places = G.parse_places_table(head + with_rot + no_rot)
    assert [(p.region, p.landblock, p.room, p.template) for p in places] == [
        (1, (0x01, 0x35), 14, 0x70005FD0), (2, (0x02, 0x93), 0, 0x70005FCD)]
    assert abs(places[0].rotation[0] - 0.92) < 1e-6 and places[1].rotation == (1.0, 0.0, 0.0, 0.0)

def test_korthos_map_block_area_index_uses_two_little_endian_bytes():
    data = bytes.fromhex("8b 67 11 80 10 00 00 00 00 00 00 00 35 02 00 00 00 61 01 06 00 00 15 00")
    block = G.parse_map_block(data)
    assert (block.region, block.landblock, block.area_index) == (1, (0x67, 0x8B), 353)
    assert (block.water_key, block.water_height_byte) == (2, 53)
    assert abs(block.water_height_m - 207.84313725490196) < 1e-8
    water = G.WaterDescription(0x16000000, b"", (
        G.WaterMaterial(2, 0, 0x31000F77, bytes(16), 0x47001B5D, 24.0),
    ))
    assert G.map_block_water_material(block, water).material_did == 0x31000F77
    area = G.RegionalProperty(1601, 521, 1, (0x70000000,) * 353 + (0x7000B568,))
    assert G.map_block_area_did(block, area) == 0x7000B568
    assert G.map_block_area_did(block, G.RegionalProperty(1601, 521, 1, ())) is None

def test_fog_table_default_profile_and_counted_profiles():
    default = bytearray(123)
    struct.pack_into("<4f", default, 67, -50, 200, 0.1, 0.5)
    struct.pack_into("<I", default, 84, 0xFF9B7E63)
    other = bytearray(default)
    struct.pack_into("<I", other, 0, 1)
    data = struct.pack("<I", 0x17000000) + bytes(9) + default + bytes([1]) + other
    first, second = G.parse_fog_profiles(data)
    assert (first.key, second.key) == (0, 1)
    assert first.ranges[:2] == (-50, 200) and first.colors[0] == 0xFF9B7E63
    assert G.parse_fog_profiles(data[:-1]) is None

def test_regional_sky_links_local_sky_to_day_record():
    data = bytearray(104)
    struct.pack_into("<II", data, 0, 1, 0x15000000)
    struct.pack_into("<If2xI", data, 90, 0x1A000003, 10.0, 1)
    data += struct.pack("<IIBIIf", 0x1000002D, 0, 0, 1, 0x1A00002C, 1.0)
    record = G.parse_regional_sky_description(data)
    assert record.default_day_did == 0x1A000003
    assert [(row.sky_key, row.day_did) for row in record.days] == [(0x1000002D, 0x1A00002C)]
    assert G.parse_regional_sky_description(data[:-1]) is None

def test_sky_day_keyframes_decode_variable_waveforms():
    data = struct.pack("<III", 0, 0x1A00002C, 1)
    data += struct.pack("<f14I", 0.5, *([0] * 13), 1)
    data += struct.pack("<I3fI", 27, 0, 0, 0, 0xFF8E9C62)
    data += struct.pack("<I10f", 2, *range(10))
    data += struct.pack("<If", 1, 0.5) * 3 + bytes(36)
    record = G.parse_sky_day_description(data + b"objects")
    frame, = record.keyframes
    assert frame.phase == 0.5 and frame.color_entries[0][-1] == 0xFF8E9C62
    assert frame.waveforms[0] == (2, tuple(range(10)))
    assert record.remaining == b"objects"
    assert G.parse_sky_day_description(data[:-1]) is None

def test_sky_day_object_has_counted_modifiers():
    data = struct.pack("<III12fI", 1, 10, 0x47001D4A, *([0] * 12), 1)
    data += struct.pack("<fIfBBf", -1.0, 0x40000011, 0.5, 1, 1, 0.0)
    record = G.parse_sky_day_objects(data)
    obj, = record.objects
    assert obj.entity_did == 0x47001D4A
    assert obj.modifiers == ((-1.0, 0x40000011, 0.5),)
    assert obj.flags == (1, 1)
    assert G.parse_sky_day_objects(data[:-1]) is None


def test_regional_scene_and_terrain_tables():
    # 0x11 RegionalSceneTable
    sc_data = struct.pack("<IIIII", 0, 0x11000002, 1, 0x77, 1) + struct.pack("<IfB", 0x02000147, 1.0, 1)
    sc = G.parse_regional_scene_table(sc_data)
    assert sc is not None and sc.did == 0x11000002
    assert sc.groups[0].key == 0x77 and sc.groups[0].scenes[0].scene_did == 0x02000147
    assert G.parse_regional_scene_table(sc_data[:-1]) is None

    # 0x12 RegionalTerrainTable (default entry with flag=1 + one named biome with flag=0)
    def_ent = b"\x07Default" + struct.pack("<IIfBIIIII", 1, 0, 0.7071, 1, 1, 0, 1, 1, 0)
    sharn = b"\x05Sharn" + struct.pack("<IIfBIII", 0x26, 1, 0.9877, 0, 1, 0x77, 0)
    tr_data = struct.pack("<IIB", 0x12000003, 0, 1) + def_ent + struct.pack("<I", 1) + sharn
    tr = G.parse_regional_terrain_table(tr_data)
    assert tr is not None and tr.default_entry.name == "Default"
    assert tr.entries[0].name == "Sharn" and tr.entries[0].scene_links == ((0x77, 0),)
    assert G.parse_regional_terrain_table(tr_data[:-1]) is None


def test_recursive_scene_record():
    def _node(children_bytes: bytes, child_count: int) -> bytes:
        head = struct.pack("<6f", -5.0, -5.0, 0.0, 5.0, 5.0, 0.0) + bytes(183 - 24)
        return head + struct.pack("<I", child_count) + children_bytes + struct.pack("<f", 0.0002)

    leaf = _node(b"\x01" + struct.pack("<I", 0x470034B6), 1)
    parent = _node(b"\x02" + leaf, 1)
    data = struct.pack("<IIBBIII", 0, 0x02000209, 1, 0, 1, 3, 1) + b"\x02" + parent
    rec = G.parse_scene_record(data)
    assert rec is not None and rec.did == 0x02000209 and rec.root is None
    top_kind, top_node = rec.nodes[0]
    assert top_kind == 2 and top_node.bounds_min == (-5.0, -5.0, 0.0)
    assert top_node.children[0][0] == 2 and top_node.children[0][1].children == ((1, 0x470034B6),)
    assert G.parse_scene_record(data[:-1]) is None


def test_setup_tail_and_visual_description():
    # 0x04 SetupTail with 1 bone slot, 1 hook, 1 sphere, collision mesh 0x66000001, bounds, 2 render meshes
    tail = bytearray()
    tail += struct.pack("<BBII", 1, 1, 0x10000033, 5)
    tail += struct.pack("<IBB", 1, 0, 1) + struct.pack("<IIi10f", 0x1000002C, 0x1000002C, -1, *([0.0] * 10))
    tail += struct.pack("<II", 0, 0)  # no extra transforms, zero word
    tail += bytes([0, 1]) + struct.pack("<4f", 0.0, 0.0, 0.0, 0.5)  # 0 cboxes, 1 sphere
    tail += bytes([0]) + struct.pack("<I", 0x66000001) + bytes([0])  # 0 cyls, coll_mesh, 0 obbs
    tail += struct.pack("<8f", -0.5, -0.5, 0.0, 0.5, 0.5, 2.0, 2.0, 0.5)
    tail += struct.pack("<BII", 2, 0x0600000C, 0x0600000D)
    parsed = G.parse_setup_tail(bytes(tail))
    assert parsed is not None
    assert parsed.bone_slots == ((0x10000033, 5),)
    assert len(parsed.hooks) == 1 and parsed.hooks[0].slot_id == 0x1000002C
    assert parsed.collision_mesh_did == 0x66000001
    assert parsed.mesh_dids == (0x0600000C, 0x0600000D) and parsed.height == 2.0
    assert G.parse_setup_tail(bytes(tail[:-1])) is None

    # 0x1F VisualDescription with parent, scale_xyz, appearance table, and setup group
    vd = struct.pack("<III3f", 0x0323, 0x1F00003C, 0x1F000001, 1.2, 1.2, 1.2)
    vd += struct.pack("<IIIIBBIf", 0x21, 2, 1, 0x2000000C, 1, 1, 0x10000012, 1.0)
    vd += struct.pack("<BBIIII", 1, 1, 1, 9, 1, 0x04000034)
    vis = G.parse_visual_description(vd)
    assert vis is not None and vis.parent_did == 0x1F000001
    assert vis.appearance.appearance_dids == (0x2000000C,)
    assert G.visual_desc_setups(vd) == [0x04000034]
    assert G.parse_visual_description(vd[:-1]) is None


def test_appearance_table_ui_layout_font_keymap_action_map_and_ui_scene():
    # 0x20 AppearanceTable
    app = struct.pack("<IIBBII", 0x20000006, 0, 0, 1, 0x10000007, 1)
    app += struct.pack("<fIfIIII", 1.0, 1, 1.0, 0x2B000325, 0x3000005F, 1, 0x1000001C)
    app += struct.pack("<IIfII", 0, 1, 1.0, 0x1000000C, 0x06000036)
    app += struct.pack("<IIBBII", 0, 0, 1, 1, 0x10000007, 0)
    parsed_app = G.parse_appearance_table(app)
    assert parsed_app is not None and parsed_app.groups[0].variants[0].meshes[0].mesh_did == 0x06000036
    assert G.parse_appearance_table(app[:-1]) is None

    # 0x33 UiLayout
    ui = struct.pack("<IIIIIIIIIIIIII", 0x33000001, 1, 0x10000004, 1, 1, 0x4100367D, 0x41005412,
                     166, 103, 1, 0x10000005, 0x410037EF, 0x41005413, 0)[:52] + b"\x00"
    parsed_ui = G.parse_ui_layout(ui)
    assert parsed_ui is not None and parsed_ui.groups[0].items[0].x == 166
    assert G.parse_ui_layout(ui[:-1]) is None

    # 0x42 FontRecord
    fnt = struct.pack("<IIII5s", 0x42000000, 12, 10, 1, b"\x03\x0c\x00\x01\x00")
    fnt += struct.pack("<HHHBBbbB", 0x41, 10, 2, 7, 9, 0, 1, 8)
    fnt += bytes(7) + struct.pack("<II", 0x41003AA5, 0x4100A12B)
    parsed_fnt = G.parse_font_record(fnt)
    assert parsed_fnt is not None and parsed_fnt.glyphs[0].codepoint == ord("A")
    assert parsed_fnt.primary_surface_did == 0x41003AA5
    assert G.parse_font_record(fnt[:-1]) is None

    # 0x1D KeymapRecord
    km = struct.pack("<IB", 0x1D000010, 4) + b"Test" + bytes(16) + struct.pack("<I", 1) + b"\x01" + bytes(16)
    km += struct.pack("<BBHIH", 0x0B, 1, 0, 0x2A, 0x8000)
    km += struct.pack("<BBIBBHIHII", 0x0B, 1, 0x10000004, 0x0B, 1, 1, 0x0C, 0, 3, 0x10000144)
    parsed_km = G.parse_keymap(km)
    assert parsed_km is not None and parsed_km.name == "Test"
    assert parsed_km.contexts[0].bindings[0].action_id == 0x10000144
    assert G.parse_keymap(km[:-1]) is None

    # 0x51 ActionMapRecord
    am = struct.pack("<IIBBIIBBIIIfBBIII", 0x51000000, 0x250000BA, 5, 1, 0x100001B3, 1,
                     5, 1, 0x100001B3, 6, 0x100001B3, 1.0, 2, 1, 0xBE, 0x077A2DA9, 0x0A2DBB64)
    parsed_am = G.parse_action_map(am)
    assert parsed_am is not None and parsed_am.string_table_did == 0x250000BA
    assert len(parsed_am.actions) == 1 and len(parsed_am.labels) == 1
    assert G.parse_action_map(am[:-1]) is None

    # 0x21 UiScene
    mini_schema = {2: ("CameraFOV", "Float"), 0x0A: ("LightDiffuseIntensity", "Waveform")}
    cam = struct.pack("<II7fBBIIfB", 0x192, 5, *([0.0] * 7), 0, 1, 2, 2, 35.0, 3) + b"Cam"
    lgt = struct.pack("<IIQI7fBBIIIfB", 0x19E, 6, 2, 0x470003E6, *([0.0] * 7), 0, 1, 0x0A, 0x0A, 1, 0.7, 5) + b"Light"
    scene_bytes = struct.pack("<II", 0x21000014, 2) + cam + lgt + bytes(13)
    parsed_sc = G.parse_ui_scene(scene_bytes, schema=mini_schema)
    assert parsed_sc is not None and [n.name for n in parsed_sc.nodes] == ["Cam", "Light"]
    assert parsed_sc.nodes[0].properties == ((2, 35.0),)
    assert parsed_sc.nodes[1].link_id == 2 and parsed_sc.nodes[1].entity_did == 0x470003E6
    assert G.parse_ui_scene(scene_bytes[:-1], schema=mini_schema) is None


def test_camera_particles_materials_ui_and_locale():
    # 0x08 CameraPreset (mode 2 = 24 + 65B)
    cam_data = struct.pack("<I3f4BI", 0x47000376, 1.0, 0.1, 2000.0, 0, 0, 1, 0, 2) + bytes(65)
    cam = G.parse_camera_preset(cam_data)
    assert cam is not None and cam.camera_mode == 2 and cam.entity_did == 0x47000376
    assert G.parse_camera_preset(cam_data[:-1]) is None

    # 0x39 ParticleSystem (1 emitter, 1 keyframe with 1 vec3 point + curve waveform wt=10)
    wf1 = struct.pack("<If", 1, 0.5)
    wf10 = struct.pack("<I11fBI2f", 10, *([0.0] * 11), 1, 1, 1.5, 100.0)
    ps = struct.pack("<f14sffIB", 0.1, bytes(14), 40.0, 60.0, 1, 1)
    ps += wf1 * 9 + bytes(12)
    ps += wf1 * 4 + bytes(4)
    ps += wf1 * 8 + struct.pack("<IH", 500, 0)
    ps += wf1 * 7 + bytes(16)
    ps += wf10 + bytes(26)
    ps += struct.pack("<IB", 1, 0)  # 1 keyframe
    ps += struct.pack("<IffIfIII3f", 0x770, 1.0, 1.0, 0xFFFFFFFF, 0.0, 2, 1, 1, 1.0, 2.0, 3.0)
    ps += wf1 * 3 + struct.pack("<f", 0.25)
    ps += bytes(6) + struct.pack("<B", 4) + b"Fire"
    ps += struct.pack("<B6fIBII", 1, -1.0, -1.0, -1.0, 1.0, 1.0, 1.0, 5, 1, 0x3100000F, 0)
    parsed_ps = G.parse_particle_system(ps)
    assert parsed_ps is not None and len(parsed_ps.emitters) == 1
    assert parsed_ps.emitters[0].name == "Fire" and parsed_ps.emitters[0].max_particles == 500
    assert parsed_ps.emitters[0].keyframes[0].points == ((1.0, 2.0, 3.0),)
    assert parsed_ps.material_did == 0x3100000F
    assert G.parse_particle_system(ps[:-1]) is None

    # 0x2B RenderMaterial + GLSL shader blob
    glsl_src = b"#version 110\nvoid main(){}"
    glsl_blob = (
        struct.pack("<II", 2, 1) + b"\x01"
        + struct.pack("<IB", 1, 11) + b"VSConstants" + struct.pack("<III", 64, 4, 1)
        + struct.pack("<B", 4) + b"c_M0" + struct.pack("<IIB", 0, 64, 1)
        + struct.pack("<IB", 1, 6) + b"Samp_0"
        + struct.pack("<I", len(glsl_src)) + glsl_src
    )
    parsed_glsl = G.parse_glsl_shader_blob(glsl_blob)
    assert parsed_glsl is not None and parsed_glsl.samplers == ("Samp_0",)
    assert parsed_glsl.constant_buffers[0].variables[0].name == "c_M0"
    assert parsed_glsl.source == "#version 110\nvoid main(){}"
    assert G.parse_glsl_shader_blob(glsl_blob[:-1]) is None

    mat = struct.pack("<III", 0x2B000001, 0, 1)
    mat += struct.pack("<IHII", 0x0BB8, 0x0BB8, 4, 0x4000000F) + struct.pack("<IHHIIB", 1, 0, 0x0BB8, 0, 0, 0)
    mat += struct.pack("<I", 1)  # 1 technique
    mat += struct.pack("<5I", 0, 0x20000, 0, 0, 1)  # 1 pass
    mat += struct.pack("<II", 3, len(glsl_blob)) + glsl_blob + struct.pack("<I", 0)
    mat += struct.pack("<IB", 1, 4) + b"Diff" + struct.pack("<I", 0x40000049) + bytes(36)
    mat += struct.pack("<IBI", 1, 2, 0) + wf1  # 1 UV modifier (type 2 = 1 wf)
    mat += bytes(47)
    parsed_mat = G.parse_render_material(mat)
    assert parsed_mat is not None and len(parsed_mat.properties) == 1
    assert parsed_mat.techniques[0].passes[0].api == 3
    assert parsed_mat.techniques[0].texture_stages[0].name == "Diff"
    assert len(parsed_mat.techniques[0].uv_modifiers) == 1
    assert G.parse_render_material(mat[:-1]) is None

    # 0x22 UiWindowLayout (root with 1 prop, tag-5 sub-item with path, 1 state, 0 children)
    from ddo_offline.property_schema import PropertyDefinition
    pdefs = {0x1B4: PropertyDefinition(0x1B4, "UICore_Element_hide", 1, 0, 0, 0, 0, [])}
    ui = struct.pack("<IIIBB", 0x22000001, 1024, 768, 1, 1)
    ui += struct.pack("<IIBiiiiIBB", 0x10000100, 0, 0, 10, 20, 300, 200, 5, 1, 0)
    ui += struct.pack("<BIIB", 1, 0x1B4, 0x1B4, 1)  # 1 Bool prop
    ui += struct.pack("<BIIIIB", 1, 5, 5, 0x41000001, 3, 4) + b"test"  # 1 sub-item (tag 5)
    ui += struct.pack("<6I4I", 0, 0x10000100, 3, 0, 0, 0, 1, 1, 1, 1)
    ui += struct.pack("<BBII", 1, 1, 1, 1) + bytes(23) + b"\x00\x00"  # 1 state
    ui += b"\x01\x00"  # 0 children
    parsed_ui = G.parse_ui_window_layout(ui, pdefs)
    assert parsed_ui is not None and parsed_ui.canvas_width == 1024
    assert parsed_ui.roots[0].properties == ((0x1B4, True),)
    assert parsed_ui.roots[0].sub_items[0].payload == (0x41000001, 3, "test")
    assert len(parsed_ui.roots[0].states) == 1
    assert G.parse_ui_window_layout(ui[:-1], pdefs) is None

    # 0x0EBADA55 TabooFilter
    tab = struct.pack("<IIB", 0x0EBADA55, 1, 4) + b"chat" + struct.pack("<IIBB", 1, 2, 1, 1)
    tab += struct.pack("<B", 5) + b"w.txt" + struct.pack("<IB", 1, 3) + "bad".encode("utf-16-le")
    parsed_tab = G.parse_taboo_filter(tab)
    assert parsed_tab is not None and parsed_tab.sections == (("w.txt", ("bad",)),)
    assert G.parse_taboo_filter(tab[:-1]) is None

    # 0x58000000 LocaleRules
    def w16(s: str) -> bytes:
        return struct.pack("<B", len(s)) + s.encode("utf-16-le")

    loc = struct.pack("<IHHBBB", 1, 10, 5, 0, 3, 0)
    loc += w16("0123456789") + w16(".") + w16(",") + w16("-%s") + w16("")
    loc += struct.pack("<I", 1) + w16("v") + w16("mfnp") + w16("s") + w16("mn") + w16("fn")
    loc += struct.pack("<III", 0x42000010, 0, 0)
    parsed_loc = G.parse_locale_rules(loc)
    assert parsed_loc is not None and parsed_loc.decimal_separator == "." and parsed_loc.font_did == 0x42000010
    assert G.parse_locale_rules(loc[:-1]) is None

    # 0x0E200000 NameRules
    nr = struct.pack("<IBB9I", 0x0E200000, 1, 1, 1, 23, 0, 104, 2, 3, 4, 5, 1)
    nr += w16("th") + w16("") + w16("") + struct.pack("<BB", 1, 1)
    nr += struct.pack("<I", 1) + w16("'") + struct.pack("<IBHH", 1, 2, 0x0080, 0xFFFF)
    nr += struct.pack("<BIIB", 1, 1, 0x10000008, 0)
    parsed_nr = G.parse_name_rules(nr)
    assert parsed_nr is not None and parsed_nr.sections[0].digraphs == ("th",)
    assert parsed_nr.sections[0].rules[0].allowed_chars == "'"
    assert G.parse_name_rules(nr[:-1]) is None

    # 0x0E010000..02 CompressionTable
    ct_desc = b"\x01" * 16 + b"\x02" * 16 + struct.pack("<III", 0x0E010001, 0, 0)
    parsed_ct = G.parse_compression_table(ct_desc)
    assert parsed_ct is not None and not parsed_ct.has_table and parsed_ct.target_did == 0x0E010001
    ct_full = b"\x01" * 16 + b"\x02" * 16 + struct.pack("<IIII", 0x0E010001, 1, 8, 65000) + b"\xAA\xBB\xCC\xDD"
    parsed_ct2 = G.parse_compression_table(ct_full)
    assert parsed_ct2 is not None and parsed_ct2.has_table and parsed_ct2.node_count == 65000
    assert G.parse_compression_table(ct_full[:-1]) is None


def test_huffman_places_animation_physics_and_room_full():
    from ddo_offline.cellmesh import parse_physics_mesh_full

    # Huffman tree (2 leaves + 1 internal node)
    hbody = (
        struct.pack("<I", 3)
        + b"\x01\x01\x41\x01\x00"          # leaf 'A', 1 bit, code 0
        + b"\x01\x02\x42\x43\x08\xFF\x00"  # leaf 'BC', 8 bits -> 2 code bytes
        + struct.pack("<BHH", 0, 0, 1)     # internal node (0, 1)
    )
    ct = G.parse_compression_table(b"\x01" * 16 + b"\x02" * 16 + struct.pack("<III", 0x0E010000, 1, len(hbody)) + hbody)
    assert ct is not None
    tree = G.parse_huffman_tree(ct)
    assert tree is not None and len(tree.leaves) == 2 and tree.internal_nodes == ((0, 1),)
    assert tree.leaves[1].symbol == b"BC" and tree.leaves[1].bit_length == 8

    # 0x0E000006 Places Table Exact (1 entry with room, xyz, quat, StringInfo, icon, 27B tail)
    pl = struct.pack("<II", 0x0E000006, 1)
    pl += struct.pack("<BBBBH3f4f5I", 0x7B, 1, 1, 0x35, 14, 1.0, 2.0, 3.0, 0.0, 0.0, 0.0, 1.0,
                      0x70033B68, 0, 0x70005FD0, 0x694, 0)
    pl += b"\x00" + struct.pack("<II", 0x0DA44875, 0x25004211) + b"\x00\x01\x00"
    pl += struct.pack("<I", 0x41003407) + bytes(27)
    parsed_pl = G.parse_places_table_exact(pl)
    assert parsed_pl is not None and len(parsed_pl) == 1
    assert parsed_pl[0].area == 0x70033B68 and parsed_pl[0].icon_did == 0x41003407
    assert G.parse_places_table_exact(pl[:-1]) is None

    # 0x05 AnimationContainer (dual Havok + 2 bone weights)
    an = struct.pack("<fIBI", 1.5, 2, 1, 4) + b"HK1!" + struct.pack("<I", 4) + b"HK2!"
    an += struct.pack("<Bff", 2, 0.5, 1.0)
    parsed_an = G.parse_animation_container(an, 0x0500000A)
    assert parsed_an is not None and parsed_an.has_secondary_havok
    assert parsed_an.primary_havok == b"HK1!" and parsed_an.secondary_havok == b"HK2!"
    assert parsed_an.bone_weights == (0.5, 1.0)
    assert G.parse_animation_container(an[:-1]) is None

    # 0x66 PhysicsMeshFull (3 verts, 1 tri, MOPP code + trailing 0x01)
    pm = struct.pack("<B9fB3HB4fI", 3, 0, 0, 0, 1, 0, 0, 0, 1, 0, 1, 0, 1, 2, 1, 0, 0, 0, 1.0, 3) + b"\x26\x00\xff" + b"\x01"
    parsed_pm = parse_physics_mesh_full(pm)
    assert parsed_pm is not None and len(parsed_pm.vertices) == 3 and parsed_pm.mopp_code == b"\x26\x00\xff"
    assert parsed_pm.trailing_marker == 1
    assert parse_physics_mesh_full(pm[:-2]) is None

    # 0x01 RoomMeshFull (no collision shell, 2-node BSP, 1 portal, 1 wall, 1 hull vert, 0 props, embedded 0x06)
    rm = struct.pack("<IB", 0x01000175, 0)
    rm += b"--PB" + struct.pack("<4f", 0, 1, 0, 15.0) + b"LFPB" + struct.pack("<4f", 0, 0, 1, 0.0)
    rm += struct.pack("<IBI9f", 1, 1, 3, 0, 0, 0, 1, 0, 0, 0, 1, 0)  # 1 portal
    rm += struct.pack("<II9f", 1, 3, 0, 0, 0, 1, 0, 0, 0, 1, 0)      # 1 wall
    rm += struct.pack("<B3fBB", 1, 0, 0, 0, 0, 0)                     # 1 hull vert + 0 props
    rm += struct.pack("<IBII", 1, 0, 2, 1) + struct.pack("<I", 0x31000030)  # mesh hdr + 1 mat
    rm += struct.pack("<III", 1, 0x00000112, 3)  # 1 vgroup, stride 32, 3 verts
    rm += struct.pack("<8f", 0, 0, 0, 0, 0, 1, 0, 0)
    rm += struct.pack("<8f", 1, 0, 0, 0, 0, 1, 1, 0)
    rm += struct.pack("<8f", 0, 1, 0, 0, 0, 1, 0, 1)
    rm += struct.pack("<6fI", 0, 0, 0, 1, 1, 0, 0)  # bounds + 0 extra words
    rm += struct.pack("<II3H", 1, 3, 0, 1, 2)       # 1 index group
    rm += struct.pack("<IIIBIIIBB", 1, 1, 1, 4, 0, 0, 0, 0, 0)  # 1 mesh section (no topo, no spatial)
    parsed_rm = G.parse_room_mesh_full(rm, {})
    assert parsed_rm is not None and len(parsed_rm.portals) == 1 and len(parsed_rm.wall_polygons) == 1
    assert len(parsed_rm.render_geometry.groups) == 1 and len(parsed_rm.render_sections.sections) == 1
    assert G.parse_room_mesh_full(rm[:-1], {}) is None

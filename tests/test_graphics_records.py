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

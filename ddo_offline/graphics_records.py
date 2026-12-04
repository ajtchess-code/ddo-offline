"""Graphics, animation and sound records (client_general.dat, client_anim.dat).

| Range      | What                         | Reader                     | Checked on            |
|------------|------------------------------|----------------------------|-----------------------|
| 0x2aXXXXXX | sound info                   | parse_sound_info           | all 28,519            |
| 0x31XXXXXX | material instance            | parse_material_instance    | 6,498 of 6,509        |
| 0x40XXXXXX | render texture (mip levels)  | parse_render_texture       | 25,492 of 25,666      |
| 0x04XXXXXX | setup: Havok skeleton + tail | parse_setup                | all 14,734            |
| 0x05XXXXXX | animation: header + Havok    | parse_animation            | 1,752 of 1,848 sample |
| 0x1fXXXXXX | visual description           | visual_desc_setups (links) | layout differs from AC2 |

Setups and animations embed Havok 2011 tagfiles (`havok_tagfile.py`): skeletons are
`hkaSkeleton` (bone names, reference pose), animations `hkaSplineCompressedAnimation` or
`hkaInterleavedUncompressedAnimation` (duration, tracks, frames at 60 fps).
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Any, Optional

from . import havok_tagfile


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

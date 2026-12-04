"""The other record types in client_gamelogic.dat and client_general.dat.

| Range       | What                                    | Decoder                          |
|-------------|-----------------------------------------|----------------------------------|
| 0x70XXXXXX  | template header: script package, links  | parse_template_header            |
| 0x79XXXXXX  | template properties                     | weenie_reader.parse_weenie_properties |
| 0x47XXXXXX  | entity description (how a thing looks)  | parse_entity_desc                |
| 0x78XXXXXX  | movement / controller presets           | parse_property_record            |
| 0x23XXXXXX  | enum name tables (client_general.dat)   | enum_reader.parse_enum_mapper_bytes |
| 0x34000000  | property definitions                    | property_schema                  |
| 0x56000000  | WLIB, the compiled script library       | parse_wlib (container + text)    |
| 0x07XXXXXX  | node-graph scripts (effects, sound)     | script_graph_text (text only)    |
| 0x0cXXXXXX  | node-graph dialogue and logic           | script_graph_text (text only)    |
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Any, Optional

from .weenie_reader import _read_varint, parse_weenie_properties

# Script package id in a template header -> what kind of template it is (named from the
# properties the templates of each package carry; DDO 2026).
PACKAGE_KINDS: dict[int, str] = {
    1177: "agent",  # creatures, NPCs, pets
    376: "item",  # weapons, armour, ingredients, augments ...
    1254: "effect",
    2108: "recipe",
    1440: "feat",
    551: "treasure",
    2114: "ingredient_rule",
    1207: "spell_action",
    1251: "effect_damage",
    2494: "web_store_item",
    359: "quest",
    1941: "effect_damage_2",
    2624: "achievement",
    2235: "path_directory",
    2879: "monster_manual",
    1726: "mod",
    1524: "creation_effect",
    2050: "feat_2",
    976: "ui_area",
    1450: "spell_action_2",
    2109: "eldritch_device",
    1378: "alert",
    1526: "advancement",
    1686: "benefit",
    488: "henchman",
}


@dataclass
class TemplateHeader:
    did: int
    package: int
    links: list[int] = field(default_factory=list)  # other templates this one depends on

    @property
    def kind(self) -> str:
        return PACKAGE_KINDS.get(self.package, f"package_{self.package}")


def parse_template_header(data: bytes) -> Optional[TemplateHeader]:
    """0x70 record: u32 did, u32 script package, u8 2, u8 n, then n links. Only links to other
    templates (kind 67, a 0x70 id) are read; the rest of the record isn't decoded."""
    if len(data) < 10:
        return None
    did, package = struct.unpack_from("<II", data, 0)
    links = []
    n = data[9]
    pos = 10
    for _ in range(n):
        if pos + 8 > len(data):
            break
        kind, ref = struct.unpack_from("<II", data, pos)
        if kind == 67 and ref >> 24 == 0x70:
            links.append(ref)
        pos += 8
    return TemplateHeader(did, package, links)


def parse_property_record(data: bytes, prop_defs: dict, string_lookup=None, enum_lookup=None) -> dict[str, Any]:
    """Any record that is `u32 did, u8 version, packed count, properties` (0x78, 0x79)."""
    return parse_weenie_properties(data, prop_defs, string_lookup, enum_lookup)


@dataclass
class EntityDesc:
    did: int
    kind: int
    visual_desc: int
    properties: dict[str, Any]
    controller: Optional[int] = None  # 0x78 movement preset


def parse_entity_desc(data: bytes, prop_defs: dict, string_lookup=None, enum_lookup=None) -> Optional[EntityDesc]:
    """0x47 record: u32 kind (139 or 651), u32 did, u32 1, u32 visual description (0x1f id),
    properties (version byte, count, entries), then for kind 651 `u8 1, u32 0x78 preset`."""
    if len(data) < 18:
        return None
    kind, did, _one, visual = struct.unpack_from("<IIII", data, 0)
    r = parse_weenie_properties(struct.pack("<I", did) + data[16:], prop_defs, string_lookup, enum_lookup)
    used = 16 + r.get("bytes_consumed", 4) - 4
    controller = None
    if used + 5 <= len(data) and data[used] == 1:
        controller = struct.unpack_from("<I", data, used + 1)[0]
    return EntityDesc(did, kind, visual, r.get("properties", {}), controller)


WLIB_MARKER = 0xFEDC1234
WLIB_SECTIONS = {1: "bytecode", 2: "string_literals", 16: "functions", 64: "version", 512: "debug_1", 1024: "debug_2"}


@dataclass
class WLib:
    version: int
    sections: dict[str, tuple[int, int]]  # name -> (offset, size) in the record
    strings: list[str]


def parse_wlib(data: bytes) -> Optional[WLib]:
    """0x56000000: u32 did, "BS", 2 bytes, u32 version (38), u32 checksum, then sections, each
    `u32 0xFEDC1234, u32 type, u32 size, data`. The bytecode is stripped of names and uses a
    DDO-specific instruction set (opcodes up to 0xAE); the string literals are UTF-16."""
    if len(data) < 16 or data[4:6] != b"BS":
        return None
    (version,) = struct.unpack_from("<I", data, 8)
    pos = 16
    sections: dict[str, tuple[int, int]] = {}
    strings: list[str] = []
    while pos + 12 <= len(data):
        marker, kind, size = struct.unpack_from("<III", data, pos)
        if marker != WLIB_MARKER:
            break
        body = pos + 12
        name = WLIB_SECTIONS.get(kind, f"section_{kind}")
        sections[name] = (body, size)
        if kind == 2:
            (count,) = struct.unpack_from("<I", data, body)
            p = body + 4
            for _ in range(count):
                n, p = _read_varint(data, p)
                strings.append(data[p : p + 2 * n].decode("utf-16-le", errors="replace"))
                p += 2 * n
        pos = body + size
    return WLib(version, sections, strings)


def script_graph_text(data: bytes, min_len: int = 6) -> list[str]:
    """Designer comments and node names in a 0x07/0x0c node-graph script: length-prefixed
    (packed length) ASCII strings. The graph itself isn't decoded."""
    out = []
    i = 0
    n = len(data)
    while i < n:
        length, p = _read_varint(data, i) if i + 1 < n else (0, i + 1)
        if length >= min_len and p + length <= n and all(32 <= c < 127 or c in (9, 10, 13) for c in data[p : p + length]):
            out.append(data[p : p + length].decode("ascii"))
            i = p + length
        else:
            i += 1
    return out


def dialogue_flow(data: bytes, text_lookup: dict) -> list[tuple[str, str]]:
    """Readable flow of a node-graph script, in order: ("label"|"goto"|"call", name) and
    ("npc"|"option"|"text", English text). Node layouts aren't fully decoded; this follows the
    recognisable pieces: text references `<u32 token><u32 table 0x25......> 00 01 00`, and
    `01 <type> <len> <name>` for Label (0x30), Goto (0x31) and named calls (0x1b).
    `text_lookup` maps (table, token) -> text."""
    out: list[tuple[str, str]] = []
    i, n = 0, len(data)
    while i < n - 12:
        if data[i + 7] == 0x25 and data[i + 8 : i + 11] == b"\x00\x01\x00":
            tok, tab = struct.unpack_from("<II", data, i)
            text = text_lookup.get((tab, tok))
            if text:
                if data[i - 2 : i] == b"\x1a\x00":
                    kind = "option"
                elif data[i - 5 : i - 1] == b"\xff\xff\xff\xff":
                    kind = "npc"
                else:
                    kind = "text"
                out.append((kind, text))
                i += 11
                continue
        if data[i] == 1 and data[i + 1] in (0x30, 0x31, 0x1B) and 3 <= data[i + 2] <= 60:
            ln = data[i + 2]
            name = data[i + 3 : i + 3 + ln]
            if len(name) == ln and all(32 <= c < 127 for c in name):
                out.append(({0x30: "label", 0x31: "goto", 0x1B: "call"}[data[i + 1]], name.decode()))
                i += 3 + ln
                continue
        i += 1
    return out


# Node types of the node-graph scripts (enum 0x230000d7 in client_general.dat).
SCRIPT_NODE_TYPES = {
    1: "Particle", 2: "Sound", 3: "Random", 4: "Timer", 5: "Collection", 6: "Appearance", 7: "Run",
    8: "StreakInfo", 9: "Streak", 10: "Color", 11: "Decal", 12: "Light", 13: "MeshFX", 14: "CameraShake",
    15: "Switch", 16: "ScalarBlend", 17: "WaveformBlend", 18: "Animation", 19: "PhysicsImpulse",
    20: "GameCallback", 21: "CinematicCamera", 22: "StoryHook", 23: "PlayerPhysics", 24: "SetProperty",
    25: "Sequence", 26: "Scriptlet", 27: "ScriptletParameter", 28: "Listener", 29: "ListenerEvent",
    30: "Detect", 31: "MoveTo", 32: "OnStop", 34: "When", 35: "DistanceCheck", 37: "FireMissile",
    38: "MonitorObjects", 39: "HeadingCheck", 40: "Execute", 41: "OverlayAfterEffect",
    42: "MotionBlurAfterEffect", 43: "BloomAfterEffect", 44: "While", 45: "WhenRunning",
    46: "RemoveObjects", 47: "AddObjects", 48: "Label", 49: "Goto", 51: "EntityVFX", 52: "Conversation",
    53: "Beam", 56: "SoundEnvironment", 57: "Raycast", 58: "ModifyCompositorColor",
    59: "ModifyCompositorLayer", 60: "TextureCompositor", 61: "EditMaterial", 62: "DepthFogAfterEffect",
    63: "SetResult", 64: "RemoveProperty", 65: "WhileResident", 66: "Math", 67: "MeshDeformer",
    69: "CustomLightingAfterEffect", 72: "TestCrash",
}

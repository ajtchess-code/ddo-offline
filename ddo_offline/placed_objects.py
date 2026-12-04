"""Objects placed in a landblock or dungeon block (the tail of the 0x802N XXYY cell records).

After the rooms, each block lists the entities the level designers placed in it: decorations,
lights, effects, doorways, quest props, and AI patrol nodes. Each entry is

    u32 flags                       0x19e / 0x59e seen
    u32 group                       1 static scenery, 6 / 23 lights and effects, 20 patrol nodes ...
    u32 id                          object number within the block
    u32 block word                  0x01000000 | region << 20 | XXYY << 4
    u32 entity desc                 0x47xxxxxx (appearance and physics, see gamelogic_records)
    f32 x, y, z                     block-local metres
    f32 w, x, y, z                  rotation
    u8 version, packed count, properties   (same PropertyCollection encoding as templates)
    packed length, name             e.g. "st_in_doorway_20m_a.entity", "BossPatrol_002", "Light"

The name comes last: the string just before an entry's flags belongs to the entry before it.
The properties carry scale, light settings and, for patrol nodes, an instance script whose node
targets name the next node (`Link_to_BossPatrol_003`), so the patrol routes monsters walk can be
rebuilt from the client data. Entries are found by their block word and entity-desc id, a unit-quaternion rotation, and
checked by decoding their properties, which end exactly where the next entry begins (99% of the
entries in the samples checked).
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field
from typing import Any, Optional

from .weenie_reader import parse_weenie_properties

GROUP_STATIC = 1
GROUP_PATROL = 20


def block_word(did: int) -> int:
    """The block word stored in each placed object of cell record `did` (0x802N XXYY)."""
    region = (did >> 16) & 0xF
    return 0x01000000 | (region << 20) | ((did & 0xFFFF) << 4)


@dataclass
class PlacedObject:
    name: str
    flags: int
    group: int
    id: int
    entity_desc: int
    position: tuple[float, float, float]
    rotation: tuple[float, float, float, float]
    properties: dict[str, Any] = field(default_factory=dict)
    offset: int = 0

    def links(self) -> list[str]:
        """Names this object's instance script points at (patrol node -> next node)."""
        out: list[str] = []

        def walk(v: Any) -> None:
            if isinstance(v, dict):
                for k, x in v.items():
                    if k == "ScriptTable_NodeProperties" and isinstance(x, list):
                        out.extend(s for s in x if isinstance(s, str))
                    else:
                        walk(x)
            elif isinstance(v, list):
                for x in v:
                    walk(x)

        walk(self.properties.get("Entity_InstanceScriptTable"))
        return out


def _name_before(data: bytes, end: int) -> Optional[str]:
    for length in range(1, min(128, end)):
        if data[end - length - 1] == length and all(32 <= c < 127 for c in data[end - length:end]):
            return data[end - length:end].decode("ascii")
    return None


def parse_placed_objects(data: bytes, did: int, prop_defs: Optional[dict] = None) -> list[PlacedObject]:
    word = struct.pack("<I", block_word(did))
    found: list[PlacedObject] = []
    for m in re.finditer(re.escape(word) + rb"...\x47", data, re.S):
        p = m.start()
        if p < 14:
            continue
        flags, group, oid = struct.unpack_from("<III", data, p - 12)
        edesc = struct.unpack_from("<I", data, p + 4)[0]
        if p + 36 > len(data):
            continue
        vals = struct.unpack_from("<7f", data, p + 8)
        if abs(sum(v * v for v in vals[3:]) - 1.0) > 0.01:  # rotation must be a unit quaternion
            continue
        found.append(PlacedObject("", flags, group, oid, edesc, vals[:3], vals[3:], offset=p))
    for obj, nxt in zip(found, found[1:] + [None]):
        if nxt is not None:
            obj.name = _name_before(data, nxt.offset - 12) or ""
        if prop_defs:
            stop = (nxt.offset - 13 - len(obj.name)) if nxt is not None else len(data)
            body = b"\0\0\0\0" + data[obj.offset + 36:stop]
            parsed = parse_weenie_properties(body, prop_defs)
            obj.properties = parsed.get("properties", {})
            if nxt is None:  # the last entry's name follows its properties
                end = obj.offset + 36 + parsed.get("bytes_consumed", 4) - 4
                if end < len(data):
                    length = data[end]
                    raw = data[end + 1:end + 1 + length]
                    if len(raw) == length and all(32 <= c < 127 for c in raw):
                        obj.name = raw.decode("ascii")
    return found


def patrol_routes(objects: list[PlacedObject]) -> list[list[PlacedObject]]:
    """Chains of patrol nodes, from each `*_start` node following `Link_to_<next>` targets."""
    by_name: dict[str, list[PlacedObject]] = {}
    for o in objects:
        by_name.setdefault(o.name, []).append(o)
    routes = []
    for start in objects:
        if not start.name.endswith("_start") or not start.links():
            continue
        route, seen, cur = [start], {id(start)}, start
        while True:
            targets = [t[len("Link_to_"):] if t.startswith("Link_to_") else t for t in cur.links()]
            nxt = None
            for t in targets:
                cands = [o for o in by_name.get(t, []) if id(o) not in seen]
                if cands:  # nearest candidate with that name (names repeat across routes)
                    nxt = min(cands, key=lambda o: sum((a - b) ** 2 for a, b in zip(o.position, cur.position)))
                    break
            if nxt is None:
                break
            route.append(nxt)
            seen.add(id(nxt))
            cur = nxt
        routes.append(route)
    return routes

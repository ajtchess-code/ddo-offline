"""Parser for DDO's Master PropertyList (DID 0x34000000 in client_gamelogic.dat).

Extracts all 51,000+ Turbine Engine property definitions (name, data type,
group, usage scope, enum DID, flags, and struct/array child property IDs)
used across DDO's network protocol, UI, character state, items, and quests.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

from .dat_reader import TurbineDatArchive

MASTER_PROPERTY_LIST_DID = 0x34000000

PROPERTY_TYPE_NAMES: dict[int, str] = {
    1: "Bool",
    2: "Int32",
    3: "Float",
    4: "Vector3",
    5: "Color",
    6: "String",
    7: "StringInfo",
    8: "Enum",
    9: "DataID",
    10: "Waveform",
    11: "InstanceID",
    12: "Position",
    13: "Timestamp",
    14: "BitField32",
    15: "EnumMapper",
    16: "Array",
    17: "Struct",
    18: "StringToken",
    19: "PropertyID",
    20: "Int64",
    21: "TriState",
    22: "BitField64",
}


@dataclass(slots=True)
class PropertyDefinition:
    prop_id: int
    name: str
    data_type: int = 0
    group_id: int = 0
    usage_scope: int = 0
    enum_did: int = 0
    flags: int = 0
    children: list[int] = field(default_factory=list)

    @property
    def type_name(self) -> str:
        return PROPERTY_TYPE_NAMES.get(self.data_type, f"Type{self.data_type}")


def parse_property_list_bytes(data: bytes) -> dict[int, str]:
    """Parse (prop_id -> name) pairs from a decompressed DID 0x34000000 payload."""
    defs = parse_property_definitions_bytes(data)
    return {pid: d.name for pid, d in defs.items()}


def parse_property_definitions_bytes(data: bytes) -> dict[int, PropertyDefinition]:
    """Parse both property names AND full BasePropertyDesc metadata from DID 0x34000000."""
    if len(data) < 0x16:
        return {}
    pos = 0x11
    names: dict[int, str] = {}
    end = len(data)

    while pos + 5 <= end:
        pid = struct.unpack_from("<I", data, pos)[0]
        slen = data[pos + 4]
        p = pos + 5
        if slen & 0x80:
            if p >= end:
                break
            slen = ((slen & 0x7F) << 8) | data[p]
            p += 1
        if slen == 0 or slen > 256 or p + slen > end:
            break
        raw_name = data[p : p + slen]
        if not all(32 <= b < 127 for b in raw_name):
            break
        names[pid] = raw_name.decode("ascii")
        pos = p + slen

    defs: dict[int, PropertyDefinition] = {
        pid: PropertyDefinition(prop_id=pid, name=name) for pid, name in names.items()
    }

    # Parse BasePropertyDesc metadata table following the name table
    if pos + 7 >= end:
        return defs

    meta_count = struct.unpack_from("<H", data, pos + 5)[0]
    cur = pos + 7
    marker = b"\x00\x00\xc0\x3f"

    for _ in range(meta_count):
        if cur + 32 > end:
            break
        pid1, pid2, dtype, grp, usage, enum_did, _extra, flags = struct.unpack_from(
            "<8I", data, cur
        )
        if pid1 != pid2 or dtype == 0 or dtype > 40:
            break

        m = cur + 32
        found_next = False
        next_cur = cur
        children: list[int] = []

        while True:
            m = data.find(marker, m, min(end, cur + 4096))
            if m == -1 or m + 18 > end:
                break
            sub_cnt = data[m + 9]
            sub_pos = m + 10
            if sub_cnt & 0x80:
                if sub_pos >= end:
                    break
                sub_cnt = ((sub_cnt & 0x7F) << 8) | data[sub_pos]
                sub_pos += 1
            cand_children: list[int] = []
            valid = True
            for _c in range(sub_cnt):
                if sub_pos + 8 > end:
                    valid = False
                    break
                c1, c2 = struct.unpack_from("<II", data, sub_pos)
                if c1 != c2:
                    valid = False
                    break
                cand_children.append(c1)
                sub_pos += 8
            if not valid or sub_pos + 8 > end:
                m += 1
                continue
            cand = sub_pos + 8
            if cand == end:
                next_cur = cand
                children = cand_children
                found_next = True
                break
            if cand + 12 <= end:
                np1, np2, ndt = struct.unpack_from("<3I", data, cand)
                if np1 == np2 and 1 <= ndt <= 40 and np1 in names:
                    next_cur = cand
                    children = cand_children
                    found_next = True
                    break
            m += 1

        if not found_next:
            break

        if pid1 in defs:
            d = defs[pid1]
            d.data_type = dtype
            d.group_id = grp
            d.usage_scope = usage
            d.enum_did = enum_did
            d.flags = flags
            d.children = children
        else:
            defs[pid1] = PropertyDefinition(
                prop_id=pid1,
                name=f"Prop_0x{pid1:08X}",
                data_type=dtype,
                group_id=grp,
                usage_scope=usage,
                enum_did=enum_did,
                flags=flags,
                children=children,
            )
        cur = next_cur

    return defs


def load_ddo_properties(gamelogic_dat_path: str | Path) -> dict[int, str]:
    """Read DID 0x34000000 from `client_gamelogic.dat` and return `{prop_id: name}`."""
    defs = load_ddo_property_definitions(gamelogic_dat_path)
    return {pid: d.name for pid, d in defs.items()}


def load_ddo_property_definitions(
    gamelogic_dat_path: str | Path,
) -> dict[int, PropertyDefinition]:
    """Read DID 0x34000000 from `client_gamelogic.dat` with full type/group/enum metadata."""
    with TurbineDatArchive(gamelogic_dat_path) as archive:
        entry = archive.find_entry(MASTER_PROPERTY_LIST_DID)
        if entry is None:
            raise FileNotFoundError(
                f"DID 0x{MASTER_PROPERTY_LIST_DID:08X} not found in {gamelogic_dat_path}"
            )
        payload = archive.read_entry_data(entry, decompress=True)
    return parse_property_definitions_bytes(payload)


def iter_matching_properties(
    props: dict[int, str], query: str
) -> Iterator[tuple[int, str]]:
    """Yield `(prop_id, name)` entries matching `query` (case-insensitive substring)."""
    q = query.lower()
    for pid, name in sorted(props.items()):
        if q in name.lower():
            yield pid, name

"""Decoder for DDO's 0x79xxxxxx PropertyCollection game object templates in client_gamelogic.dat.

Each 0x79xxxxxx entry (206,593 objects in DDO 2026) stores a serialized Turbine
PropertyCollection whose property IDs and wire types come from DID 0x34000000
(`ddo_properties` table) and whose localized names resolve against `client_local_English.dat`
(`localized_strings` table).
"""

from __future__ import annotations

import struct
from pathlib import Path
from typing import Any, Optional

from .dat_reader import TurbineDatArchive
from .property_schema import PropertyDefinition


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    val = buf[pos]
    pos += 1
    if val & 0x80:
        if pos >= len(buf):
            return val & 0x7F, pos
        val = ((val & 0x7F) << 8) | buf[pos]
        pos += 1
    return val, pos


# Value sizes of StringInfo substitution variables, by the variable's type code in the data files.
STRING_VAR_SIZES = {4: 8}
STRING_VAR_NESTED = 1
UNKNOWN_STRING_VAR_TYPES: dict[int, int] = {}


def _decode_string_info(buf: bytes, pos: int, string_lookup=None) -> tuple[Any, int]:
    """StringInfo: flag 0 = table string (token, table, u8 0, u8 1, u8 variable count, variables);
    flag 1 = literal UTF-16 text. A variable is u32 name hash, u16 type, u16 type, u32 name hash,
    then its value (a nested StringInfo for type 1)."""
    end = len(buf)
    if pos + 1 > end:
        return None, end
    flag = buf[pos]
    pos += 1
    if flag == 0:
        if pos + 9 > end:
            return None, end
        token_id, table_did = struct.unpack_from("<II", buf, pos)
        pos += 8
        out: dict[str, Any] = {"table_did": f"0x{table_did:08X}", "token_id": f"0x{token_id:08X}"}
        if string_lookup is not None:
            resolved = string_lookup.get((table_did, token_id))
            if resolved is not None:
                out["text"] = resolved
        if buf[pos] != 0:  # older single-byte form: variable count only
            return out, pos + 1
        pos += 1
        if pos + 2 > end or buf[pos] != 1:
            return out, pos
        nvars = buf[pos + 1]
        pos += 2
        variables = {}
        for _ in range(nvars):
            if pos + 12 > end:
                return out, end
            name, vtype, _vtype2, _name2 = struct.unpack_from("<IHHI", buf, pos)
            pos += 12
            if vtype == STRING_VAR_NESTED:
                val, pos = _decode_string_info(buf, pos, string_lookup)
            elif vtype in STRING_VAR_SIZES:
                size = STRING_VAR_SIZES[vtype]
                val = struct.unpack_from("<q" if size == 8 else "<i", buf, pos)[0]
                pos += size
            else:
                UNKNOWN_STRING_VAR_TYPES[vtype] = UNKNOWN_STRING_VAR_TYPES.get(vtype, 0) + 1
                return out, end
            variables[f"0x{name:08X}"] = val
        if variables:
            out["variables"] = variables
        return out, pos
    if flag == 1:
        if pos >= end:
            return None, end
        clen, pos = _read_varint(buf, pos)
        blen = clen * 2
        if pos + blen > end:
            return None, end
        txt = buf[pos : pos + blen].decode("utf-16-le", errors="replace")
        pos += blen
        # Literal StringInfo footer in .dat files: 00 01 00 (3 bytes)
        if pos + 3 <= end and buf[pos : pos + 3] == b"\x00\x01\x00":
            pos += 3
        return txt, pos
    return None, end


def decode_property_value(
    buf: bytes,
    pos: int,
    prop_def: Optional[PropertyDefinition],
    prop_defs: dict[int, PropertyDefinition],
    string_lookup: Optional[dict[tuple[int, int], str]] = None,
) -> tuple[Any, int]:
    """Decode a single Turbine BaseProperty value from a 0x79xxxxxx payload."""
    end = len(buf)
    if prop_def is None:
        return None, end
    dt = prop_def.data_type

    if dt == 1:  # Bool
        if pos + 1 > end:
            return None, end
        return bool(buf[pos]), pos + 1

    if dt == 21:  # TriState
        if pos + 1 > end:
            return None, end
        return buf[pos], pos + 1

    if dt in (2, 8):  # Int32 / Enum
        if pos + 4 > end:
            return None, end
        return struct.unpack_from("<i", buf, pos)[0], pos + 4

    if dt == 13:  # Timestamp
        if pos + 8 > end:
            return None, end
        return round(struct.unpack_from("<d", buf, pos)[0], 6), pos + 8

    if dt in (5, 9, 14, 18):  # Color / DataID / BitField32 / StringToken
        if pos + 4 > end:
            return None, end
        val = struct.unpack_from("<I", buf, pos)[0]
        return f"0x{val:08X}", pos + 4

    if dt == 3:  # Float
        if pos + 4 > end:
            return None, end
        return round(struct.unpack_from("<f", buf, pos)[0], 6), pos + 4

    if dt == 4:  # Vector3
        if pos + 12 > end:
            return None, end
        x, y, z = struct.unpack_from("<3f", buf, pos)
        return [round(x, 4), round(y, 4), round(z, 4)], pos + 12

    if dt == 6:  # ASCII String
        if pos >= end:
            return "", end
        slen, pos = _read_varint(buf, pos)
        if pos + slen > end:
            return None, end
        return buf[pos : pos + slen].decode("ascii", errors="replace"), pos + slen

    if dt == 7:  # StringInfo
        return _decode_string_info(buf, pos, string_lookup)

    if dt == 16:  # Array: uint32 count + count x (uint32 elem_pid, value)
        if pos + 4 > end:
            return None, end
        count = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        if count > 4096:
            return None, end
        items: list[Any] = []
        for _ in range(count):
            if pos + 4 > end:
                return items, end
            elem_pid = struct.unpack_from("<I", buf, pos)[0]
            pos += 4
            edef = prop_defs.get(elem_pid)
            val, pos = decode_property_value(buf, pos, edef, prop_defs, string_lookup)
            # Arrays of one element type keep bare values; mixed arrays (quest triggers, rules) name
            # each element by its property.
            if edef is not None and prop_def.children and elem_pid not in prop_def.children[:1]:
                val = {edef.name: val}
            items.append(val)
        return items, pos

    if dt == 17:  # Struct: a nested PropertyCollection: u8 version + varint count + (pid, pid, value)
        if pos + 1 >= end:
            return None, end
        count, pos = _read_varint(buf, pos + 1)
        if count > 512:
            return None, end
        fields: dict[str, Any] = {}
        for _ in range(count):
            if pos + 8 > end:
                return fields, end
            f1, f2 = struct.unpack_from("<II", buf, pos)
            if f1 != f2:
                return fields, end
            pos += 8
            fdef = prop_defs.get(f1)
            val, pos = decode_property_value(buf, pos, fdef, prop_defs, string_lookup)
            fields[fdef.name if fdef else f"0x{f1:08X}"] = val
        return fields, pos

    if dt == 19:  # PropertyID (references another property ID in 0x34000000)
        if pos + 4 > end:
            return None, end
        ref = struct.unpack_from("<I", buf, pos)[0]
        rdef = prop_defs.get(ref)
        return (rdef.name if rdef else f"0x{ref:08X}"), pos + 4

    if dt in (11, 15, 20, 22):  # InstanceID / EnumMapper (8 bytes, as on the wire) / Int64 / BitField64
        if pos + 8 > end:
            return None, end
        val = struct.unpack_from("<Q", buf, pos)[0]
        return f"0x{val:016X}", pos + 8

    if dt == 10:  # Waveform: u32 type; type 1 (None) = base value, others = 10 floats
        if pos + 8 > end:
            return None, end
        wtype, wval = struct.unpack_from("<If", buf, pos)
        if wtype <= 1 or wtype > 9 or pos + 44 > end:
            return {"waveform_type": wtype, "value": round(wval, 6)}, pos + 8
        vals = struct.unpack_from("<10f", buf, pos + 4)
        return {"waveform_type": wtype, "value": round(wval, 6), "params": [round(v, 6) for v in vals]}, pos + 44

    return None, end


def name_enum_value(value: Any, prop_def: Optional[PropertyDefinition], enum_lookup: Optional[dict]) -> Any:
    """Enum value -> its name; flag fields (BitField32/64, EnumMapper) -> list of set flag names
    (bit n-1 is enum value n). Unchanged when there's no name table."""
    if not enum_lookup or prop_def is None or not prop_def.enum_did:
        return value
    names = enum_lookup.get(prop_def.enum_did)
    if not names:
        return value
    if prop_def.data_type == 8 and isinstance(value, int):
        return names.get(value, value)
    if prop_def.data_type in (14, 15, 22) and isinstance(value, str) and value.startswith("0x"):
        bits = int(value, 16)
        return [names.get(i + 1, f"bit{i}") for i in range(64) if bits >> i & 1]
    return value


def parse_weenie_properties(
    data: bytes,
    prop_defs: dict[int, PropertyDefinition],
    string_lookup: Optional[dict[tuple[int, int], str]] = None,
    enum_lookup: Optional[dict[int, dict[int, str]]] = None,
) -> dict[str, Any]:
    """Parse a `0x79xxxxxx` PropertyCollection binary record into a JSON-serializable dict."""
    if len(data) < 8:
        return {"error": "Payload too short", "properties": {}}
    did = struct.unpack_from("<I", data, 0)[0]
    version = data[4]
    pos = 5
    prop_count, pos = _read_varint(data, pos)
    end = len(data)

    decoded: dict[str, Any] = {}
    parsed_count = 0
    for _ in range(prop_count):
        if pos + 8 > end:
            break
        p1, p2 = struct.unpack_from("<II", data, pos)
        if p1 != p2:
            break
        pos += 8
        pdef = prop_defs.get(p1)
        val, new_pos = decode_property_value(data, pos, pdef, prop_defs, string_lookup)
        if new_pos == end and pdef is None:
            break
        key = pdef.name if pdef else f"0x{p1:08X}"
        decoded[key] = name_enum_value(val, pdef, enum_lookup)
        parsed_count += 1
        pos = new_pos
        if pos >= end:
            break

    return {
        "did": f"0x{did:08X}",
        "version": version,
        "declared_properties": prop_count,
        "decoded_properties": parsed_count,
        "bytes_consumed": pos,
        "total_bytes": end,
        "properties": decoded,
    }


def load_weenie_from_dat(
    gamelogic_dat_path: str | Path,
    did: int,
    prop_defs: dict[int, PropertyDefinition],
    string_lookup: Optional[dict[tuple[int, int], str]] = None,
) -> dict[str, Any]:
    with TurbineDatArchive(gamelogic_dat_path) as archive:
        entry = archive.find_entry(did)
        if entry is None:
            raise FileNotFoundError(f"DID 0x{did:08X} not found in {gamelogic_dat_path}")
        raw = archive.read_entry_data(entry, decompress=True)
    return parse_weenie_properties(raw, prop_defs, string_lookup)

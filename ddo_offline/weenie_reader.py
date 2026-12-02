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

    if dt in (2, 8, 13):  # Int32 / Enum / TriState
        if pos + 4 > end:
            return None, end
        return struct.unpack_from("<i", buf, pos)[0], pos + 4

    if dt in (5, 9, 14, 15):  # Color / DataID / BitField32 / EnumMapper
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

    if dt == 7:  # StringInfo (flags + table_did + token_id OR literal UTF-16)
        if pos + 1 > end:
            return None, end
        flag = buf[pos]
        pos += 1
        if flag == 0:
            # Token reference: token_id (4B) + table_did (4B) + 1B var count
            if pos + 9 > end:
                return None, end
            token_id, table_did = struct.unpack_from("<II", buf, pos)
            pos += 8
            var_cnt = buf[pos]
            pos += 1
            if var_cnt == 0 and pos + 2 <= end and buf[pos : pos + 2] == b"\x01\x00":
                pos += 2
            resolved = None
            if string_lookup is not None:
                resolved = string_lookup.get((table_did, token_id))
            if resolved is not None:
                return {"table_did": f"0x{table_did:08X}", "token_id": f"0x{token_id:08X}", "text": resolved}, pos
            return {"table_did": f"0x{table_did:08X}", "token_id": f"0x{token_id:08X}"}, pos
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
            items.append(val)
        return items, pos

    if dt == 17:  # Struct: uint8/varint count + count x (uint32 pid, uint32 pid, value)
        if pos >= end:
            return None, end
        count, pos = _read_varint(buf, pos)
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

    if dt in (11, 19, 20, 22):  # InstanceID / Timestamp / Int64 / BitField64
        if pos + 8 > end:
            return None, end
        val = struct.unpack_from("<Q", buf, pos)[0]
        return f"0x{val:016X}", pos + 8

    if dt == 10:  # Waveform (type + float? usually 8 bytes)
        if pos + 8 > end:
            return None, end
        wtype, wval = struct.unpack_from("<If", buf, pos)
        return {"waveform_type": wtype, "value": round(wval, 6)}, pos + 8

    return None, end


def parse_weenie_properties(
    data: bytes,
    prop_defs: dict[int, PropertyDefinition],
    string_lookup: Optional[dict[tuple[int, int], str]] = None,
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
        decoded[key] = val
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

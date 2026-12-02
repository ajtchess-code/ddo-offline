"""Parser for DDO's Turbine v2 EnumMapper tables (0x23xxxxxx in client_general.dat).

Extracts all 548+ engine enum tables (~50,855 enum values) covering Ability Scores,
Weapon Types, Spell Schools, Races, Classes, Creature Types, Alignments,
BillingRoles, and ResourceSets.
"""

from __future__ import annotations

import struct
from pathlib import Path
from typing import Iterator

from .dat_reader import TurbineDatArchive


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    val = buf[pos]
    pos += 1
    if val & 0x80:
        if pos >= len(buf):
            return val & 0x7F, pos
        val = ((val & 0x7F) << 8) | buf[pos]
        pos += 1
    return val, pos


def parse_enum_mapper_bytes(data: bytes) -> tuple[int, list[tuple[int, str]]]:
    """Parse `(enum_did, [(value_id, name), ...])` from a `0x23xxxxxx` payload."""
    end = len(data)
    if end < 10:
        return 0, []
    did, _related = struct.unpack_from("<II", data, 0)
    pos = 9  # skip 8B header + 1B bucket/hash flag
    if pos >= end:
        return did, []
    count, pos = _read_varint(data, pos)
    items: list[tuple[int, str]] = []
    for _ in range(count):
        if pos + 5 > end:
            break
        val = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        slen, pos = _read_varint(data, pos)
        if pos + slen > end:
            break
        name = data[pos : pos + slen].decode("ascii", errors="replace")
        pos += slen
        items.append((val, name))
    return did, items


def iter_enum_entries(general_dat_path: str | Path) -> Iterator[tuple[int, int, str]]:
    """Yield `(enum_did, value_id, name)` across all `0x23xxxxxx` entries in `client_general.dat`."""
    with TurbineDatArchive(general_dat_path) as archive:
        for entry in archive.iter_entries():
            if (entry.did >> 24) != 0x23:
                continue
            try:
                raw = archive.read_entry_data(entry, decompress=True)
            except Exception:
                continue
            did, items = parse_enum_mapper_bytes(raw)
            if did == 0:
                did = entry.did
            for val, name in items:
                yield did, val, name

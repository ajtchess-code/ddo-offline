"""Parser for DDO's Turbine v2 StringTables (0x25xxxxxx in client_local_English.dat).

Each 0x25xxxxxx entry contains localized UTF-16LE strings keyed by `(table_did, token_id)`
used for UI messages, quest objectives, item names, spell descriptions, feats, and dialogue.
"""

from __future__ import annotations

import struct
from pathlib import Path
from typing import Iterator, Optional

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


def parse_string_table_bytes(data: bytes) -> list[tuple[int, str]]:
    """Parse `(token_id, text)` entries from a decompressed `0x25xxxxxx` StringTable."""
    end = len(data)
    if end < 10:
        return []
    # Layout: <u32 table_did> <u32 version> <u8 unknown> <varint entry_count> entries...
    # The byte at offset 8 is NOT an "empty table" flag: it is 0 in ~98% of tables (e.g. every NPC
    # name table such as 0x25007e48 "Cellimas Villuhne"), which used to make them all import as empty.
    pos = 9
    if pos >= end:
        return []

    entry_count, pos = _read_varint(data, pos)
    results: list[tuple[int, str]] = []

    for _ in range(entry_count):
        if pos + 12 > end:
            break
        token_id, _flags, num_frags = struct.unpack_from("<3I", data, pos)
        pos += 12
        if num_frags > 128:
            break

        frags: list[str] = []
        ok = True
        for _f in range(num_frags):
            if pos >= end:
                ok = False
                break
            char_len, pos = _read_varint(data, pos)
            byte_len = char_len * 2
            if pos + byte_len > end:
                ok = False
                break
            frags.append(data[pos : pos + byte_len].decode("utf-16-le", errors="replace"))
            pos += byte_len
        if not ok or pos + 4 > end:
            break

        num_vars = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        if num_vars > 128 or pos + num_vars * 4 > end:
            break
        pos += num_vars * 4

        if pos < end:
            # Optional variable-order flag / map
            vf = data[pos]
            pos += 1
            if vf != 0 and pos < end:
                # Some entries store a variable-order list when vf != 0; skip safely if bounded
                if pos + vf * 4 <= end and num_vars > 0:
                    pos += vf * 4

        text = "".join(frags)
        if text:
            results.append((token_id, text))

    return results


def iter_localized_strings(
    local_dat_path: str | Path,
    limit_tables: Optional[int] = None,
) -> Iterator[tuple[int, int, str]]:
    """Yield `(table_did, token_id, text)` across all `0x25xxxxxx` entries in `client_local_*.dat`."""
    tables_done = 0
    with TurbineDatArchive(local_dat_path) as archive:
        for entry in archive.iter_entries():
            if (entry.did >> 24) != 0x25:
                continue
            try:
                raw = archive.read_entry_data(entry, decompress=True)
            except Exception:
                continue
            for token_id, text in parse_string_table_bytes(raw):
                yield entry.did, token_id, text
            tables_done += 1
            if limit_tables is not None and tables_done >= limit_tables:
                break

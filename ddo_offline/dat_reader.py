"""Turbine Engine v2 .dat / .datx archive reader for DDO & LOTRO client data files.

Matches the real Turbine v2 binary archive layout verified against live DDO
`client_gamelogic.dat` / `client_local_English.dat` files:
- SuperBlock header at 0x100..0x180 (PL magic at 0x101, BT magic 0x5442 at 0x140).
- Contiguous block records prefixed by an 8-byte block header (or 16-byte in 64-bit).
- 2460-byte (0x099C) B-Tree directory nodes:
    8-byte block header
    + 62 x (subdir_size, subdir_offset) pointers
    + uint32 entry_count
    + entry_count x 32-byte FileEntry records sorted by Data ID (DID).
"""

from __future__ import annotations

import os
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Iterator, Optional

TURBINE_BT_MAGIC = 0x00005442  # "BT\x00\x00" little-endian at 0x140
TURBINE_PL_MAGIC = 0x4C50      # "PL" at 0x101

BTREE_MAX_SUBDIRS = 62
BTREE_DIR_NODE_SIZE_32 = 8 + BTREE_MAX_SUBDIRS * 8 + 4 + (BTREE_MAX_SUBDIRS - 1) * 32  # 2460 (0x099C)
BTREE_ENTRY_SIZE_32 = 32


@dataclass(frozen=True)
class SuperBlock:
    """Parsed header metadata from a Turbine .dat archive."""

    filepath: Path
    actual_file_size: int
    is_64bit: bool
    pl_magic: int
    bt_magic: int
    block_size: int
    declared_file_size: int
    version: int
    data_version: int
    free_head: int
    free_tail: int
    free_count: int
    root_offset: int

    @property
    def is_valid_bt(self) -> bool:
        return (self.bt_magic & 0xFFFF) == (TURBINE_BT_MAGIC & 0xFFFF)

    def summary(self) -> dict:
        return {
            "file": str(self.filepath),
            "actual_file_size": self.actual_file_size,
            "layout": "64-bit" if self.is_64bit else "32-bit",
            "pl_magic": f"0x{self.pl_magic:04X}",
            "bt_magic": f"0x{self.bt_magic:08X}",
            "valid_bt_signature": self.is_valid_bt,
            "block_size": self.block_size,
            "declared_file_size": self.declared_file_size,
            "version": self.version,
            "data_version": self.data_version,
            "free_head": f"0x{self.free_head:X}",
            "free_tail": f"0x{self.free_tail:X}",
            "free_count": self.free_count,
            "root_offset": f"0x{self.root_offset:X}",
        }


@dataclass(frozen=True)
class DatFileEntry:
    """Single asset entry (Data ID -> block offset & size) inside a Turbine .dat file."""

    did: int
    offset: int
    size: int
    flags: int = 0
    timestamp: int = 0
    iteration: int = 0
    allocated_size: int = 0

    @property
    def is_compressed(self) -> bool:
        return bool(self.flags & 0x00000001)

    @property
    def did_hex(self) -> str:
        return f"0x{self.did:08X}"


@dataclass(frozen=True)
class DatVolume:
    guid: str
    index: int
    count: int


def parse_dat_volume(data: bytes) -> Optional[DatVolume]:
    """Decode the shared archive GUID and volume numbering in DID 0xFFFF0005."""
    from uuid import UUID

    if len(data) != 24:
        return None
    guid, index, count = struct.unpack("<16sII", data)
    if index >= count:
        return None
    return DatVolume(str(UUID(bytes_le=guid)), index, count)


@dataclass(frozen=True)
class DatIterationHistory:
    iteration: int
    entries: tuple[tuple[int, bytes], ...]


@dataclass(frozen=True)
class DatAuxIterationHistory:
    header_words: tuple[int, int, int]
    unlisted_ranges: tuple[range, ...]
    entries: tuple[tuple[int, bytes], ...]


def parse_dat_aux_iteration_history(data: bytes) -> Optional[DatAuxIterationHistory]:
    """Decode the observed auxiliary form of DID 0xFFFF0001."""
    count = 11
    history_offset = len(data) - 4 - 12 * count
    if history_offset < 12 or history_offset % 4:
        return None
    header = struct.unpack_from("<iiI", data)
    if header[1] >= 0 or header[2] != 1 or struct.unpack_from("<I", data, history_offset)[0] != count:
        return None
    words = iter(word for word, in struct.iter_unpack("<i", memoryview(data)[12:history_offset]))
    ranges = []
    for word in words:
        size = -word if word < 0 else 1
        start = next(words, -1) if word < 0 else word
        if start < 0 or (ranges and start < ranges[-1].stop):
            return None
        ranges.append(range(start, start + size))
    entries = tuple(struct.iter_unpack("<I8s", memoryview(data)[history_offset + 4:]))
    if any(a[0] >= b[0] for a, b in zip(entries, entries[1:])):
        return None
    return DatAuxIterationHistory(header, tuple(ranges), entries)


def parse_dat_iteration_history(data: bytes) -> Optional[DatIterationHistory]:
    """Decode the primary-volume iteration history in DID 0xFFFF0001."""
    if len(data) < 16:
        return None
    iteration, negated, marker, count = struct.unpack_from("<iiII", data)
    if iteration < 0 or negated != -iteration or marker != 1 or len(data) != 16 + 12 * count:
        return None
    entries = tuple(struct.iter_unpack("<I8s", memoryview(data)[16:]))
    if entries and (entries[-1][0] != iteration
                    or any(a[0] >= b[0] for a, b in zip(entries, entries[1:]))):
        return None
    return DatIterationHistory(iteration, entries)


class DatFormatError(ValueError):
    """Raised when a .dat file does not match expected Turbine binary structures."""


class TurbineDatArchive:
    """Read-only reader for Turbine Engine v2 .dat / .datx archives (DDO & LOTRO)."""

    def __init__(self, filepath: str | Path) -> None:
        self.filepath = Path(filepath)
        self._fp: Optional[BinaryIO] = None
        self.superblock: Optional[SuperBlock] = None

    def __enter__(self) -> "TurbineDatArchive":
        self.open()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def open(self) -> SuperBlock:
        if self._fp is None:
            self._fp = open(self.filepath, "rb")
        self.superblock = self._read_superblock()
        return self.superblock

    def close(self) -> None:
        if self._fp is not None:
            self._fp.close()
            self._fp = None

    def _require_open(self) -> tuple[BinaryIO, SuperBlock]:
        if self._fp is None or self.superblock is None:
            raise RuntimeError("Archive is not open. Call open() or use a context manager.")
        return self._fp, self.superblock

    def _read_superblock(self) -> SuperBlock:
        assert self._fp is not None
        actual_size = os.path.getsize(self.filepath)
        if actual_size < 0x180:
            raise DatFormatError(
                f"File {self.filepath} is too small ({actual_size} bytes) to contain a Turbine SuperBlock."
            )

        self._fp.seek(0)
        header = self._fp.read(0x200)

        pl_magic = struct.unpack_from("<H", header, 0x101)[0]
        bt_magic = struct.unpack_from("<I", header, 0x140)[0]
        block_size = struct.unpack_from("<I", header, 0x144)[0]

        # Classic 32-bit Turbine v2 layout
        size_32, ver_32, dver_32, fhead_32, ftail_32, fcnt_32, root_32 = struct.unpack_from(
            "<7I", header, 0x148
        )

        # 64-bit Turbine layout. Some auxiliary .datx files use the 32-bit header.
        size_64 = struct.unpack_from("<Q", header, 0x148)[0]
        ver_64, dver_64 = struct.unpack_from("<2I", header, 0x150)
        fhead_64, ftail_64, fcnt_64, root_64 = struct.unpack_from("<4Q", header, 0x158)

        is_64bit = False
        if size_32 == actual_size and 0 < root_32 < actual_size:
            is_64bit = False
        elif self.filepath.suffix.lower() == ".datx" or actual_size > 0xFFFFFFFF:
            is_64bit = True
        elif size_64 == actual_size and size_32 != actual_size and 0 < root_64 < actual_size:
            is_64bit = True

        if is_64bit:
            return SuperBlock(
                filepath=self.filepath,
                actual_file_size=actual_size,
                is_64bit=True,
                pl_magic=pl_magic,
                bt_magic=bt_magic,
                block_size=block_size,
                declared_file_size=size_64,
                version=ver_64,
                data_version=dver_64,
                free_head=fhead_64,
                free_tail=ftail_64,
                free_count=fcnt_64,
                root_offset=root_64,
            )

        return SuperBlock(
            filepath=self.filepath,
            actual_file_size=actual_size,
            is_64bit=False,
            pl_magic=pl_magic,
            bt_magic=bt_magic,
            block_size=block_size,
            declared_file_size=size_32,
            version=ver_32,
            data_version=dver_32,
            free_head=fhead_32,
            free_tail=ftail_32,
            free_count=fcnt_32,
            root_offset=root_32,
        )

    def read_header_hexdump(self, start: int = 0x100, length: int = 0x90) -> str:
        """Return a formatted hex/ASCII dump of the SuperBlock region for diagnostics."""
        fp, sb = self._require_open()
        fp.seek(start)
        data = fp.read(min(length, max(0, sb.actual_file_size - start)))
        lines = []
        for off in range(0, len(data), 16):
            chunk = data[off : off + 16]
            hex_part = " ".join(f"{b:02X}" for b in chunk)
            ascii_part = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
            lines.append(f"{start + off:08X}  {hex_part:<47}  |{ascii_part}|")
        return "\n".join(lines)

    # In the "table" layout (client_gamelogic.dat) the extra pieces have no header of their own:
    # checked with `tools/dat_probe.py --fragments` on a real install (7 of 7 split templates read
    # completely this way, 0 of 7 with headers).
    FRAGMENT_HEADERS = False

    def read_contiguous_record(self, offset: int, payload_size: int, allocated: int = 0) -> bytes:
        """Read a record stored at `offset` (the directory entry's piece).

        Every piece starts with an 8-byte header (u32 a, u32 b). Records stored in one piece have
        b = 0 and the payload follows. Larger records use one of two layouts:

        * chain (client_local_*.dat): the directory points at the LAST piece; each header is
          (allocation of the previous piece, offset of the previous piece), back to a first piece
          whose header is (0, 0). Later pieces are full (allocation - 8 bytes, the last piece's
          allocation being the directory's); the first piece holds the rest.
        * table (client_gamelogic.dat): the directory points at the first piece, whose header is
          (N, 0); its last N x (u32 size, u32 offset) pairs list the extra pieces in order, each
          plain data (no header).
        """
        fp, sb = self._require_open()
        hdr_size = 16 if sb.is_64bit else 8
        if offset + hdr_size > sb.actual_file_size:
            raise DatFormatError(
                f"Record offset 0x{offset:X} exceeds file size 0x{sb.actual_file_size:X}"
            )
        fp.seek(offset)
        hdr = fp.read(hdr_size)
        if sb.is_64bit:
            first_word, second_word = struct.unpack("<QQ", hdr)
        else:
            first_word, second_word = struct.unpack("<II", hdr)

        if sb.is_64bit or not allocated or payload_size <= allocated - hdr_size:
            return fp.read(payload_size)

        if second_word != 0:
            return self._read_chain(offset, payload_size, allocated, hdr_size)
        if 0 < first_word <= 4096:
            return self._read_table(offset, payload_size, allocated, hdr_size, first_word)
        return fp.read(payload_size)

    def _read_chain(self, offset: int, payload_size: int, allocated: int, hdr_size: int) -> bytes:
        fp, sb = self._require_open()
        chain: list[tuple[int, int]] = []  # (piece offset, allocation of the piece before it)
        seen: set[int] = set()
        off = offset
        while off and off not in seen and off + hdr_size <= sb.actual_file_size:
            seen.add(off)
            fp.seek(off)
            prev_alloc, prev_off = struct.unpack("<II", fp.read(hdr_size))
            chain.append((off, prev_alloc))
            off = prev_off
        chain.reverse()  # first piece first
        allocs = [chain[k + 1][1] for k in range(len(chain) - 1)] + [allocated]
        first_len = payload_size - sum(max(0, a - hdr_size) for a in allocs[1:])
        if first_len < 0:
            fp.seek(offset + hdr_size)
            return fp.read(payload_size)
        out = bytearray()
        for k, (piece, _a) in enumerate(chain):
            fp.seek(piece + hdr_size)
            out.extend(fp.read(first_len if k == 0 else allocs[k] - hdr_size))
        return bytes(out[:payload_size])

    def _read_table(self, offset: int, payload_size: int, allocated: int, hdr_size: int, n_frag: int) -> bytes:
        fp, sb = self._require_open()
        fp.seek(offset + hdr_size)
        first = fp.read(allocated - hdr_size)
        table_len = 8 * n_frag
        if table_len > len(first):
            return first[:payload_size]
        pieces = [struct.unpack_from("<II", first, len(first) - table_len + 8 * i) for i in range(n_frag)]
        out = bytearray(first[: len(first) - table_len])
        skip = hdr_size if self.FRAGMENT_HEADERS else 0
        for size, off in pieces:
            if len(out) >= payload_size or off == 0 or off + size > sb.actual_file_size:
                break
            fp.seek(off + skip)
            out.extend(fp.read(size - skip))
        return bytes(out[:payload_size])

    def _parse_directory_node(
        self, node_offset: int, node_size: int = BTREE_DIR_NODE_SIZE_32
    ) -> tuple[list[tuple[int, int]], list[DatFileEntry]]:
        """Parse a Turbine v2 B-Tree directory node.

        Returns:
            (subdirs, entries) where `subdirs` is a list of `(size, offset)` child nodes
            and `entries` is the sorted list of `DatFileEntry` records in this node.
        """
        fp, sb = self._require_open()
        if node_offset == 0 or node_offset >= sb.actual_file_size:
            return [], []

        if sb.is_64bit:
            # 64-bit nodes: 16-byte header + 62 x (uint32 sz, uint64 off) + entries
            raw_len = max(node_size, 16 + BTREE_MAX_SUBDIRS * 12 + 4 + (BTREE_MAX_SUBDIRS - 1) * 40)
            fp.seek(node_offset)
            raw = fp.read(min(raw_len, sb.actual_file_size - node_offset))
            entry_count = struct.unpack_from("<I", raw, 16 + BTREE_MAX_SUBDIRS * 12)[0]
            if entry_count > BTREE_MAX_SUBDIRS - 1:
                return [], []
            subdirs: list[tuple[int, int]] = []
            first_sz, first_off = struct.unpack_from("<IQ", raw, 16)
            if first_off != 0 and first_off < sb.actual_file_size:
                cursor = 16
                for _ in range(min(entry_count + 1, BTREE_MAX_SUBDIRS)):
                    s_sz, s_off = struct.unpack_from("<IQ", raw, cursor)
                    cursor += 12
                    if s_off == 0 or s_off >= sb.actual_file_size:
                        break
                    subdirs.append((s_sz, s_off))
            cursor = 16 + BTREE_MAX_SUBDIRS * 12 + 4
            entries: list[DatFileEntry] = []
            max_e = min(entry_count, (len(raw) - cursor) // 40)
            for _ in range(max_e):
                flags, did, offset, size, ts, it, alloc = struct.unpack_from("<IIQIIII", raw, cursor)
                cursor += 40
                if did != 0 and offset < sb.actual_file_size and size <= sb.actual_file_size:
                    entries.append(
                        DatFileEntry(
                            did=did,
                            offset=offset,
                            size=size,
                            flags=flags,
                            timestamp=ts,
                            iteration=it,
                            allocated_size=alloc,
                        )
                    )
            return subdirs, entries

        # 32-bit Turbine v2 directory node (verified against live DDO client_gamelogic.dat):
        #   0x0000..0x0007 : 8-byte block header
        #   0x0008..0x01F7 : 62 x (uint32 subdir_size, uint32 subdir_offset)
        #   0x01F8..0x01FB : uint32 entry_count (<= 61)
        #   0x01FC..       : entry_count x 32-byte FileEntry
        read_len = BTREE_DIR_NODE_SIZE_32
        fp.seek(node_offset)
        raw = fp.read(min(read_len, sb.actual_file_size - node_offset))
        if len(raw) < 0x1FC:
            return [], []

        entry_count = struct.unpack_from("<I", raw, 0x1F8)[0]
        if entry_count > BTREE_MAX_SUBDIRS - 1:
            return [], []

        subdirs = []
        first_sz, first_off = struct.unpack_from("<II", raw, 8)
        if first_off != 0 and first_off < sb.actual_file_size and first_sz <= max(BTREE_DIR_NODE_SIZE_32 * 4, sb.block_size):
            cursor = 8
            for _ in range(min(entry_count + 1, BTREE_MAX_SUBDIRS)):
                s_sz, s_off = struct.unpack_from("<II", raw, cursor)
                cursor += 8
                if s_off == 0 or s_off >= sb.actual_file_size or s_sz > max(BTREE_DIR_NODE_SIZE_32 * 4, sb.block_size):
                    break
                subdirs.append((s_sz, s_off))

        cursor = 0x1FC
        entries = []
        max_e = min(entry_count, (len(raw) - cursor) // BTREE_ENTRY_SIZE_32)
        for _ in range(max_e):
            flags, did, offset, size, ts, it, alloc, _res = struct.unpack_from("<8I", raw, cursor)
            cursor += BTREE_ENTRY_SIZE_32
            if did != 0 and offset < sb.actual_file_size and size <= sb.actual_file_size:
                entries.append(
                    DatFileEntry(
                        did=did,
                        offset=offset,
                        size=size,
                        flags=flags,
                        timestamp=ts,
                        iteration=it,
                        allocated_size=alloc,
                    )
                )
        return subdirs, entries

    def iter_entries(self, limit: Optional[int] = None) -> Iterator[DatFileEntry]:
        """Walk the B-Tree from `root_offset` in-order and yield DatFileEntry items."""
        _, sb = self._require_open()
        if not sb.is_valid_bt:
            raise DatFormatError(
                f"Expected Turbine BT magic 0x5442 at 0x140, got 0x{sb.bt_magic:08X}"
            )
        if sb.root_offset == 0 or sb.root_offset >= sb.actual_file_size:
            return

        visited: set[int] = set()
        yielded = 0

        def _walk(node_offset: int, node_size: int) -> Iterator[DatFileEntry]:
            nonlocal yielded
            if node_offset in visited or (limit is not None and yielded >= limit):
                return
            visited.add(node_offset)

            subdirs, entries = self._parse_directory_node(node_offset, node_size)
            for idx, entry in enumerate(entries):
                if idx < len(subdirs):
                    yield from _walk(subdirs[idx][1], subdirs[idx][0])
                    if limit is not None and yielded >= limit:
                        return
                yield entry
                yielded += 1
                if limit is not None and yielded >= limit:
                    return
            if len(subdirs) > len(entries):
                for c_sz, c_off in subdirs[len(entries) :]:
                    yield from _walk(c_off, c_sz)
                    if limit is not None and yielded >= limit:
                        return

        yield from _walk(sb.root_offset, BTREE_DIR_NODE_SIZE_32)

    def find_entry(self, target_did: int) -> Optional[DatFileEntry]:
        """Binary-search the B-Tree for a specific Data ID (DID)."""
        _, sb = self._require_open()
        if not sb.is_valid_bt or sb.root_offset == 0:
            return None

        node_offset = sb.root_offset
        node_size = BTREE_DIR_NODE_SIZE_32
        visited: set[int] = set()

        while node_offset and node_offset not in visited:
            visited.add(node_offset)
            subdirs, entries = self._parse_directory_node(node_offset, node_size)

            lo, hi = 0, len(entries) - 1
            while lo <= hi:
                mid = (lo + hi) // 2
                did = entries[mid].did
                if did == target_did:
                    return entries[mid]
                if did < target_did:
                    lo = mid + 1
                else:
                    hi = mid - 1

            if lo < len(subdirs):
                node_size, node_offset = subdirs[lo]
            else:
                break

        return None

    def read_entry_data(self, entry: DatFileEntry, decompress: bool = True) -> bytes:
        """Read an entry's payload bytes, transparently decompressing zlib if present."""
        raw = self.read_contiguous_record(entry.offset, entry.size, entry.allocated_size)
        if not decompress:
            return raw

        # Turbine compressed entries often begin with a 4-byte uncompressed length
        # followed by a standard zlib stream (0x78 0x9C / 0x78 0xDA / 0x78 0x01).
        if len(raw) >= 6 and raw[4] == 0x78 and raw[5] in (0x01, 0x5E, 0x9C, 0xDA):
            try:
                return zlib.decompress(raw[4:])
            except zlib.error:
                pass
        if len(raw) >= 2 and raw[0] == 0x78 and raw[1] in (0x01, 0x5E, 0x9C, 0xDA):
            try:
                return zlib.decompress(raw)
            except zlib.error:
                pass
        return raw


def extract_printable_strings(data: bytes, min_len: int = 4) -> list[str]:
    """Extract ASCII and UTF-16LE printable strings from a raw binary entry."""
    found: list[str] = []

    buf: list[str] = []
    for b in data:
        if 32 <= b < 127:
            buf.append(chr(b))
        else:
            if len(buf) >= min_len:
                found.append("".join(buf))
            buf.clear()
    if len(buf) >= min_len:
        found.append("".join(buf))

    u16_buf: list[str] = []
    i = 0
    while i + 1 < len(data):
        lo, hi = data[i], data[i + 1]
        if hi == 0 and 32 <= lo < 127:
            u16_buf.append(chr(lo))
            i += 2
        else:
            if len(u16_buf) >= min_len:
                s = "".join(u16_buf)
                if s not in found:
                    found.append(s)
            u16_buf.clear()
            i += 2
    if len(u16_buf) >= min_len:
        s = "".join(u16_buf)
        if s not in found:
            found.append(s)

    return found

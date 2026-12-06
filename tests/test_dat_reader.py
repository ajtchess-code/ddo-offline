"""Tests for Turbine v2 .dat archive reader (SuperBlock, B-Tree, contiguous blocks, zlib)."""

from __future__ import annotations

import struct
import tempfile
import unittest
import zlib
from pathlib import Path

from ddo_offline.dat_reader import (
    BTREE_DIR_NODE_SIZE_32,
    TURBINE_BT_MAGIC,
    TURBINE_PL_MAGIC,
    TurbineDatArchive,
    extract_printable_strings,
    parse_dat_volume,
    parse_dat_iteration_history,
    parse_dat_aux_iteration_history,
)


def _build_synthetic_turbine_dat(path: Path) -> None:
    """Create a minimal valid Turbine v2 32-bit .dat file matching live DDO layout."""
    block_size = 512
    # Layout:
    #   0x0000..0x01FF : SuperBlock header
    #   0x0200..0x0B9B : Root B-Tree directory node (2460 = 0x099C bytes)
    #   0x0C00..       : Entry 1 (8-byte header + UTF-16LE / ASCII payload)
    #   0x0E00..       : Entry 2 (8-byte header + zlib payload)
    total_size = 0x1200
    buf = bytearray(total_size)

    # SuperBlock
    struct.pack_into("<H", buf, 0x101, TURBINE_PL_MAGIC)
    struct.pack_into("<I", buf, 0x140, TURBINE_BT_MAGIC)
    struct.pack_into("<I", buf, 0x144, block_size)
    struct.pack_into("<I", buf, 0x148, total_size)
    struct.pack_into("<I", buf, 0x14C, 1)
    struct.pack_into("<I", buf, 0x150, 42)
    struct.pack_into("<I", buf, 0x160, 0x0200)  # root_offset

    # Entry 1 payload at 0x0C00 (8-byte zero header + payload)
    payload1 = "Korthos Village".encode("utf-16le") + b"\x00\x00" + b"Stormreach Harbor"
    buf[0x0C08 : 0x0C08 + len(payload1)] = payload1

    # Entry 2 payload at 0x0E00 (8-byte zero header + 4-byte len + zlib stream)
    plain2 = b"Fireball: 1d6 fire damage per caster level."
    comp2 = struct.pack("<I", len(plain2)) + zlib.compress(plain2)
    buf[0x0E08 : 0x0E08 + len(comp2)] = comp2

    # Root B-Tree directory node at 0x0200 (2460 bytes):
    #   +0x0000..0x0007 : 8-byte header (0, 0)
    #   +0x0008..0x01F7 : 62 x (0, 0) subdir pointers (leaf root)
    #   +0x01F8         : entry_count = 2
    #   +0x01FC         : 2 x 32-byte FileEntry structs
    assert BTREE_DIR_NODE_SIZE_32 == 0x099C
    struct.pack_into("<I", buf, 0x0200 + 0x01F8, 2)
    struct.pack_into(
        "<8I", buf, 0x0200 + 0x01FC, 0x00060000, 0x47001401, 0x0C00, len(payload1), 0, 1, 512, 0
    )
    struct.pack_into(
        "<8I", buf, 0x0200 + 0x021C, 0x000E0002, 0x7000D488, 0x0E00, len(comp2), 0, 1, 512, 0
    )

    path.write_bytes(buf)


class TestTurbineDatArchive(unittest.TestCase):
    def test_auxiliary_iteration_history_decodes_singletons_and_runs(self) -> None:
        tail = b"".join(struct.pack("<I8s", i, bytes(8)) for i in range(40, 51))
        data = struct.pack("<iiIiiiI", 10, -9, 1, 12, -3, 15, 11) + tail
        result = parse_dat_aux_iteration_history(data)
        self.assertEqual(result.unlisted_ranges, (range(12, 13), range(15, 18)))
        self.assertEqual(result.entries[-1][0], 50)
        self.assertIsNone(parse_dat_aux_iteration_history(data[:-1]))

    def test_primary_iteration_history_preserves_entry_tokens(self) -> None:
        history = struct.pack("<iiIII8sI8s", 100, -100, 1, 2, 99, b"previous", 100, b"current!")
        result = parse_dat_iteration_history(history)
        self.assertEqual(result.iteration, 100)
        self.assertEqual(result.entries, ((99, b"previous"), (100, b"current!")))
        self.assertIsNone(parse_dat_iteration_history(history[:-1]))
        self.assertIsNone(parse_dat_iteration_history(history[:28] + struct.pack("<I", 98) + history[32:]))

    def test_split_archive_volume_descriptor(self) -> None:
        guid = bytes.fromhex("e053ba3dabc2f645b055750560c049b8")
        volumes = [parse_dat_volume(guid + struct.pack("<II", i, 2)) for i in (0, 1)]
        self.assertEqual([v.index for v in volumes], [0, 1])
        self.assertEqual(volumes[0].guid, "3dba53e0-c2ab-45f6-b055-750560c049b8")
        self.assertEqual(volumes[0].guid, volumes[1].guid)
        self.assertIsNone(parse_dat_volume(guid + struct.pack("<II", 2, 2)))

    def test_auxiliary_datx_can_have_32_bit_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "client_sound_aux_1.datx"
            _build_synthetic_turbine_dat(path)
            with TurbineDatArchive(path) as archive:
                self.assertFalse(archive.superblock.is_64bit)
                entries = list(archive.iter_entries())
                self.assertEqual([e.did for e in entries], [0x47001401, 0x7000D488])
                self.assertIn(b"Stormreach Harbor", archive.read_entry_data(entries[0]))

    def test_superblock_btree_and_extraction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dat_path = Path(tmp) / "client_gamelogic.dat"
            _build_synthetic_turbine_dat(dat_path)

            with TurbineDatArchive(dat_path) as archive:
                sb = archive.superblock
                self.assertIsNotNone(sb)
                assert sb is not None
                self.assertTrue(sb.is_valid_bt)
                self.assertFalse(sb.is_64bit)
                self.assertEqual(sb.block_size, 512)
                self.assertEqual(sb.root_offset, 0x0200)

                entries = list(archive.iter_entries())
                self.assertEqual([e.did for e in entries], [0x47001401, 0x7000D488])

                e1 = archive.find_entry(0x47001401)
                self.assertIsNotNone(e1)
                assert e1 is not None
                raw1 = archive.read_entry_data(e1)
                strings = extract_printable_strings(raw1)
                self.assertIn("Korthos Village", strings)
                self.assertIn("Stormreach Harbor", strings)

                e2 = archive.find_entry(0x7000D488)
                self.assertIsNotNone(e2)
                assert e2 is not None
                plain2 = archive.read_entry_data(e2, decompress=True)
                self.assertEqual(plain2, b"Fireball: 1d6 fire damage per caster level.")

                self.assertIsNone(archive.find_entry(0xDEADBEEF))


if __name__ == "__main__":
    unittest.main()

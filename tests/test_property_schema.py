"""Tests for DDO Master PropertyList parsing and SQLite property catalog storage."""

from __future__ import annotations

import struct
import tempfile
import unittest
from pathlib import Path

from ddo_offline.property_schema import (
    MASTER_PROPERTY_LIST_DID,
    iter_matching_properties,
    parse_property_list_bytes,
)
from ddo_offline.rules_db import OfflineRulesDB


def _build_synthetic_property_blob(entries: list[tuple[int, str]], trailing: bytes = b"") -> bytes:
    header = struct.pack("<I", MASTER_PROPERTY_LIST_DID) + b"\x00" * 10 + b"\x00" + struct.pack("<H", len(entries))
    body = bytearray()
    for pid, name in entries:
        raw = name.encode("ascii")
        body += struct.pack("<I", pid)
        if len(raw) >= 0x80:
            body += bytes([0x80 | (len(raw) >> 8), len(raw) & 0xFF])
        else:
            body += bytes([len(raw)])
        body += raw
    return header + bytes(body) + trailing


class PropertySchemaTests(unittest.TestCase):
    def test_parse_property_list_bytes_short_and_long_names(self) -> None:
        long_name = "Account_" + ("LongPropertyName" * 9)  # 152 bytes (>= 0x80)
        blob = _build_synthetic_property_blob(
            [
                (0x00000919, "Account_IPAddr"),
                (0x00000802, "Account_GameAccountName"),
                (0x100041BB, "CharSelect@Account_AvailableCharacters_Array"),
                (0x10009999, long_name),
            ],
            trailing=b"\x00\x00\x00\x00\x00\xFF\xFE",  # non-ASCII metadata trailer
        )
        parsed = parse_property_list_bytes(blob)
        self.assertEqual(len(parsed), 4)
        self.assertEqual(parsed[0x00000919], "Account_IPAddr")
        self.assertEqual(parsed[0x00000802], "Account_GameAccountName")
        self.assertEqual(parsed[0x100041BB], "CharSelect@Account_AvailableCharacters_Array")
        self.assertEqual(parsed[0x10009999], long_name)

        matches = list(iter_matching_properties(parsed, "charselect"))
        self.assertEqual(matches, [(0x100041BB, "CharSelect@Account_AvailableCharacters_Array")])

    def test_rules_db_property_storage_and_search(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "props.db"
            with OfflineRulesDB(db_path) as db:
                count = db.bulk_upsert_properties(
                    {
                        0x00000919: "Account_IPAddr",
                        0x00000802: "Account_GameAccountName",
                        0x100041BB: "CharSelect@Account_AvailableCharacters_Array",
                    }
                )
                self.assertEqual(count, 3)
                self.assertEqual(db.property_count(), 3)

                by_name = db.search_properties("GameAccount")
                self.assertEqual(len(by_name), 1)
                self.assertEqual(by_name[0]["prop_id"], 0x00000802)

                by_hex = db.search_properties("0x100041BB")
                self.assertEqual(len(by_hex), 1)
                self.assertEqual(by_hex[0]["name"], "CharSelect@Account_AvailableCharacters_Array")


if __name__ == "__main__":
    unittest.main()

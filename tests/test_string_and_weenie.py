"""Tests for Turbine StringTable (0x25xxxxxx) and Weenie PropertyCollection (0x79xxxxxx) decoders."""

from __future__ import annotations

import struct
import tempfile
import unittest
from pathlib import Path

from ddo_offline.property_schema import PropertyDefinition
from ddo_offline.rules_db import OfflineRulesDB
from ddo_offline.string_table import parse_string_table_bytes
from ddo_offline.weenie_reader import parse_weenie_properties


class StringTableAndWeenieTests(unittest.TestCase):
    def test_parse_string_table_bytes(self) -> None:
        s1 = "Korthos Island".encode("utf-16-le")
        s2 = "Welcome, adventurer!".encode("utf-16-le")
        payload = (
            struct.pack("<II", 0x25000002, 1)
            + bytes([4, 2])  # hdr_flag=4, count=2
            + struct.pack("<3I", 0x0046E7B4, 0, 1)
            + bytes([len("Korthos Island")])
            + s1
            + struct.pack("<I", 0)
            + b"\x00"
            + struct.pack("<3I", 0x0046E7B5, 0, 1)
            + bytes([len("Welcome, adventurer!")])
            + s2
            + struct.pack("<I", 0)
            + b"\x00"
        )
        rows = parse_string_table_bytes(payload)
        self.assertEqual(
            rows,
            [(0x0046E7B4, "Korthos Island"), (0x0046E7B5, "Welcome, adventurer!")],
        )

    def test_parse_weenie_properties_and_arrays(self) -> None:
        prop_defs = {
            0x10000659: PropertyDefinition(0x10000659, "SaveTable_Name", data_type=6),
            0x1000065A: PropertyDefinition(0x1000065A, "SaveTable_List", data_type=16),
            0x10000657: PropertyDefinition(0x10000657, "SaveTable_Entry", data_type=2),
        }
        payload = (
            struct.pack("<I", 0x79000010)
            + bytes([0, 2])
            + struct.pack("<II", 0x10000659, 0x10000659)
            + bytes([4])
            + b"Poor"
            + struct.pack("<II", 0x1000065A, 0x1000065A)
            + struct.pack("<I", 3)
            + struct.pack("<Ii", 0x10000657, 0)
            + struct.pack("<Ii", 0x10000657, 0)
            + struct.pack("<Ii", 0x10000657, 1)
        )
        res = parse_weenie_properties(payload, prop_defs)
        self.assertEqual(res["did"], "0x79000010")
        self.assertEqual(res["decoded_properties"], 2)
        self.assertEqual(res["properties"]["SaveTable_Name"], "Poor")
        self.assertEqual(res["properties"]["SaveTable_List"], [0, 0, 1])

    def test_rules_db_localized_strings_and_typed_properties(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.db"
            with OfflineRulesDB(db_path) as db:
                db.bulk_upsert_property_definitions(
                    {
                        0x000007F9: PropertyDefinition(
                            prop_id=0x000007F9,
                            name="Account_NumCharactersAllowedForType",
                            data_type=16,
                            group_id=0x5D,
                            usage_scope=10,
                            children=[0x000007FA],
                        )
                    }
                )
                db.bulk_upsert_strings([(0x25000014, 0x0046E7B4, "Korthos Island")])
                self.assertEqual(db.string_count(), 1)
                p = db.search_properties("0x07F9")
                self.assertEqual(p[0]["type_name"], "Array")
                s = db.search_strings("Korthos")
                self.assertEqual(s[0]["text"], "Korthos Island")


if __name__ == "__main__":
    unittest.main()

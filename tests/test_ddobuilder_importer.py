"""Tests for Maetrim/DDOBuilderV2 XML importer and OfflineRulesDB."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from ddo_offline.ddobuilder_importer import import_ddobuilder_directory
from ddo_offline.rules_db import OfflineRulesDB


class TestDDOBuilderImporter(unittest.TestCase):
    def test_import_xml_and_search(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "DataFiles"
            (data_dir / "Items").mkdir(parents=True)

            (data_dir / "Feats.xml").write_text(
                """<?xml version="1.0" encoding="utf-8"?>
                <Feats>
                  <Feat>
                    <Name>Power Attack</Name>
                    <Description>Trade -5 attack for +5 melee damage (+10 two-handed).</Description>
                    <Group>Standard</Group>
                  </Feat>
                </Feats>""",
                encoding="utf-8",
            )
            (data_dir / "Spells.xml").write_text(
                """<?xml version="1.0" encoding="utf-8"?>
                <Spells>
                  <Spell>
                    <Name>Fireball</Name>
                    <Description>Deals 1d6+3 fire damage per caster level.</Description>
                    <School>Evocation</School>
                  </Spell>
                </Spells>""",
                encoding="utf-8",
            )
            (data_dir / "Items" / "SwordOfShadow.item").write_text(
                """<?xml version="1.0" encoding="utf-8"?>
                <Items>
                  <Item>
                    <Name>Sword of Shadow</Name>
                    <Description>A legendary greatsword from the Vault of Night.</Description>
                    <MinLevel>10</MinLevel>
                  </Item>
                </Items>""",
                encoding="utf-8",
            )

            db_path = root / "ddo_offline.db"
            with OfflineRulesDB(db_path) as db:
                report = import_ddobuilder_directory(data_dir, db)
                self.assertEqual(report.files_scanned, 3)
                self.assertEqual(report.files_failed, 0)
                self.assertEqual(report.entities_imported, 3)
                self.assertEqual(
                    db.category_counts(),
                    {"feat": 1, "item": 1, "spell": 1},
                )

                matches = db.search_entities("Fireball")
                self.assertEqual(len(matches), 1)
                self.assertEqual(matches[0]["category"], "spell")

                cid = db.create_character("offline_hero", "Coyle", race="Human", primary_class="Fighter")
                self.assertGreater(cid, 0)
                chars = db.list_characters("offline_hero")
                self.assertEqual(len(chars), 1)
                self.assertEqual(chars[0]["name"], "Coyle")


if __name__ == "__main__":
    unittest.main()

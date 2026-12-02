"""Tests for EnumMapper, CharacterService, D&D 3.5e CombatEngine, WebUI router, and DataObject parser."""

from __future__ import annotations

import json
import struct
import tempfile
import unittest
from pathlib import Path

from ddo_offline.character_service import CharacterService, point_buy_cost
from ddo_offline.combat_engine import (
    KORTHOS_ENCOUNTERS,
    cast_spell_at_enemy,
    roll_weapon_attack,
    simulate_full_encounter,
)
from ddo_offline.enum_reader import parse_enum_mapper_bytes
from ddo_offline.rules_db import OfflineRulesDB
from ddo_offline.turbine_protocol import build_data_object, parse_data_objects
from ddo_offline.web_ui import OfflineWebRouter


def _seed_rules_db(db: OfflineRulesDB) -> None:
    db.upsert_entity(
        "race",
        "Dwarf",
        "Dwarf.race.xml",
        "Stout mountain folk",
        {"Name": "Dwarf", "Constitution": "+2", "Charisma": "-2", "GrantedFeat": ["Dwarven Stability"]},
    )
    db.upsert_entity(
        "class",
        "Wizard",
        "Wizard.class.xml",
        "Arcane spellcaster",
        {
            "Name": "Wizard",
            "HitPoints": "6",
            "Fortitude": "Type1",
            "Reflex": "Type1",
            "Will": "Type2",
            "CastingStat": "Intelligence",
            "BAB": "0 0.5 1.0 1.5 2.0 2.5 3.0 3.5 4.0 4.5 5.0",
            "SpellPointsPerLevel": "0 50 75 100 125 150 180 215 255 300 350",
            "AutomaticFeats": [{"Level": "1", "Feats": ["Arcane Lore", "Magical Training"]}],
            "ClassSpell": [{"Name": "Fireball", "Level": "3", "Cost": "20", "MaxCasterLevel": "10"}],
        },
    )
    db.upsert_entity(
        "spell",
        "Fireball",
        "Spells.xml",
        "Hurls an explosive ball of flame.",
        {
            "Name": "Fireball",
            "School": "Evocation",
            "MaxCasterLevel": "10",
            "SpellDamage": {"SpellDice": {"BonusDice": {"Number": "1", "Sides": "6", "Bonus": "3"}}, "Damage": "Fire"},
            "SpellDC": {"DCType": "Half Damage", "DCVersus": "Reflex", "School": "Evocation"},
        },
    )
    db.upsert_entity(
        "item",
        "+1 Ember Longsword",
        "Items.xml",
        "Starter blade",
        {
            "Name": "+1 Ember Longsword",
            "Weapon": "Longsword",
            "AttackModifier": "Strength",
            "WeaponDamage": "1.0",
            "BaseDice": {"Number": "1", "Sides": "8"},
            "CriticalThreatRange": "2",
            "CriticalMultiplier": "2",
            "DRBypass": ["Magic", "Slash"],
            "Buff": {"Type": "WeaponEnchantment", "Value1": "1"},
        },
    )
    db.commit()


class GameEngineTests(unittest.TestCase):
    def test_enum_mapper_parser(self) -> None:
        raw = (
            struct.pack("<II", 0x2300020E, 0x23000216)
            + bytes([0, 2])
            + struct.pack("<I", 2)
            + bytes([7])
            + b"CharGen"
            + struct.pack("<I", 3)
            + bytes([5])
            + b"Beach"
        )
        did, items = parse_enum_mapper_bytes(raw)
        self.assertEqual(did, 0x2300020E)
        self.assertEqual(items, [(2, "CharGen"), (3, "Beach")])

    def test_point_buy_and_character_progression_and_combat(self) -> None:
        self.assertEqual(
            point_buy_cost(
                {"Strength": 14, "Dexterity": 10, "Constitution": 14, "Intelligence": 18, "Wisdom": 8, "Charisma": 8}
            ),
            30,
        )
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "game.db"
            with OfflineRulesDB(db_path) as db:
                _seed_rules_db(db)
                svc = CharacterService(db)
                sheet = svc.create_character(
                    name="Elminster",
                    race="Dwarf",
                    primary_class="Wizard",
                    base_abilities={
                        "Strength": 10,
                        "Dexterity": 12,
                        "Constitution": 14,
                        "Intelligence": 18,
                        "Wisdom": 10,
                        "Charisma": 8,
                    },
                )
                # Dwarf +2 CON -> 16 (+3), -2 CHA -> 6 (-2); L1 Wizard HP = 20 + 1*(6+3) = 29
                self.assertEqual(sheet.abilities["Constitution"], 16)
                self.assertEqual(sheet.abilities["Charisma"], 6)
                self.assertEqual(sheet.max_hp, 29)
                self.assertGreater(sheet.max_sp, 50)
                self.assertIn("Dwarven Stability", sheet.feats)
                self.assertIn("Arcane Lore", sheet.feats)

                # Equip real weapon & level up to L5 to unlock Fireball (spell tier 3)
                sheet = svc.equip_item(sheet.id, "+1 Ember Longsword")
                assert sheet is not None
                for _ in range(4):
                    sheet = svc.level_up(sheet.id)
                    assert sheet is not None
                self.assertEqual(sheet.level, 5)
                self.assertTrue(any(s["name"] == "Fireball" for s in sheet.spells))

                # Weapon attack + Spell cast + Full encounter
                enemy = KORTHOS_ENCOUNTERS["sahuagin_warrior"]
                atk = roll_weapon_attack(sheet, enemy)
                self.assertIn("d20(", atk["log"])
                spell = cast_spell_at_enemy(db, sheet, "Fireball", enemy)
                self.assertEqual(spell["spell"], "Fireball")
                self.assertEqual(spell["damage_type"], "Fire")
                self.assertGreater(spell["damage"], 0)

                enc = simulate_full_encounter(db, sheet, "sahuagin_warrior", spell_name="Fireball", seed=42)
                self.assertTrue(enc["victory"])
                self.assertGreater(enc["xp_awarded"], 0)

    def test_web_ui_router_and_data_object_parser(self) -> None:
        # DataObject round-trip
        b1, _ = build_data_object(b"\x81\x49", b"\x00\x09\x19\x01\x01a\x00")
        b2, _ = build_data_object(b"\x43", b"\x00\x01\x02hi", len_bytes=1)
        frags = parse_data_objects(b1 + b2)
        self.assertEqual(len(frags), 2)
        self.assertEqual(frags[0]["ident_hex"], "8149")
        self.assertEqual(frags[1]["ident_hex"], "43")

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "web.db"
            with OfflineRulesDB(db_path) as db:
                _seed_rules_db(db)
            router = OfflineWebRouter(db_path=db_path, world_name="Offline Eberron")
            code, ctype, html = router.handle_get("/ui")  # type: ignore[misc]
            self.assertEqual(code, 200)
            self.assertIn("text/html", ctype)
            self.assertIn("DDO Offline", html)

            code, _, body = router.handle_post(
                "/api/characters",
                json.dumps({"name": "Jeets", "race": "Dwarf", "primary_class": "Wizard"}).encode("utf-8"),
            )  # type: ignore[misc]
            self.assertEqual(code, 201)
            created = json.loads(body)
            self.assertEqual(created["name"], "Jeets")

            code, _, body = router.handle_post(
                "/api/combat/run",
                json.dumps({"character_id": created["id"], "enemy_id": "sahuagin_warrior"}).encode("utf-8"),
            )  # type: ignore[misc]
            self.assertEqual(code, 200)
            combat = json.loads(body)
            self.assertIn("logs", combat)


if __name__ == "__main__":
    unittest.main()

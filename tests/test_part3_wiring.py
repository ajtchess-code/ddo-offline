import struct
import unittest
from pathlib import Path

from ddo_offline.graphics_records import NameCharRule, NameRules, NameRuleSection, TabooFilter, TabooListMeta
from ddo_offline.name_validation import NameValidator
from ddo_offline.npc_places import npc_places_from_table, world_places_from_table


class TestPart3Wiring(unittest.TestCase):
    def test_name_validator_and_chat_filter(self) -> None:
        nr = NameRules(
            did=0x0E200000,
            version=1,
            sections=(
                NameRuleSection(
                    language_id=1,
                    params=(23, 0, 104, 2, 3, 4, 5),
                    digraphs=("th", "ch"),
                    extra_chars_a="",
                    extra_chars_b="",
                    rules=(NameCharRule(mask=2, allowed_chars=" '", ranges=((0x0080, 0xFFFF),)),),
                    property_ids=(),
                ),
            ),
        )
        tf = TabooFilter(
            did=0x0EBADA55,
            lists=(TabooListMeta("chat", 1, 0),),
            sections=(
                ("vulgar_all.txt", ("*badword*",)),
                ("vulgar_chargen.txt", ("gmadmin*", "exactonly")),
                ("vulgar_chat.txt", ("curseword",)),
            ),
        )
        v = NameValidator(name_rules=nr, taboo_filter=tf)
        self.assertTrue(v.validate_character_name("Aelindra").valid)
        self.assertTrue(v.validate_character_name("O'Malley").valid)
        self.assertTrue(v.validate_character_name("MyExactOnlyOne").valid)
        self.assertFalse(v.validate_character_name("ExactOnly").valid)
        self.assertFalse(v.validate_character_name("Ab").valid)
        self.assertFalse(v.validate_character_name("123Hero").valid)
        self.assertFalse(v.validate_character_name("SuperBadword").valid)
        self.assertFalse(v.validate_character_name("GmAdminOne").valid)
        self.assertEqual(v.filter_chat_text("Hello curseword world!"), "Hello ********* world!")
        self.assertEqual(v.filter_chat_text("Clean chat"), "Clean chat")

    def test_exact_world_places_and_npc_places(self) -> None:
        # Synthetic 0x0E000006 record with 2 entries: 1 NPC agent + 1 POI waypoint
        pl = bytearray(struct.pack("<II", 0x0E000006, 2))
        for tmpl, tok, icon in [(0x70005FD0, 0x0DA44875, 0x41003407), (0x70009999, 0x00000002, 0x41003408)]:
            pl += struct.pack(
                "<BBBBH3f4f5I",
                0x7B, 1, 1, 0x35, 14,
                48.0, 125.9, 208.0,
                0.0, 0.0, 0.0, 1.0,
                0x70033B68, 0, tmpl, 0x694, 0,
            )
            pl += b"\x00" + struct.pack("<II", tok, 0x25004211) + b"\x00\x01\x00"
            pl += struct.pack("<I", icon) + bytes(27)

        lookup = lambda tab, tok: "Jeets Shimis [NPC]" if tok == 0x0DA44875 else "Shrine of Rest"
        all_places = world_places_from_table(bytes(pl), lookup)
        self.assertEqual(len(all_places), 2)
        self.assertEqual(all_places[0].name, "Jeets Shimis")
        self.assertEqual(all_places[0].icon_did, 0x41003407)
        self.assertEqual(all_places[1].name, "Shrine of Rest")

        npcs = npc_places_from_table(bytes(pl), lambda t: t == 0x70005FD0, lookup)
        self.assertEqual(len(npcs), 1)
        self.assertEqual(npcs[0].name, "Jeets Shimis")

    def test_live_dat_wiring_if_installed(self) -> None:
        ddo_dir = Path(r"C:\Program Files (x86)\StandingStoneGames\Dungeons & Dragons Online")
        if not (ddo_dir / "client_general.dat").exists():
            self.skipTest("DDO install not present")

        from ddo_offline.huffman import DDO_WORLD_C2S_GUID, DDO_WORLD_S2C_GUID, TurbineHuffmanDecoder
        from ddo_offline import templates

        c2s = TurbineHuffmanDecoder.from_client_general_dat(ddo_dir / "client_general.dat", DDO_WORLD_C2S_GUID)
        s2c = TurbineHuffmanDecoder.from_client_general_dat(ddo_dir / "client_general.dat", DDO_WORLD_S2C_GUID)
        self.assertIsNotNone(c2s)
        self.assertIsNotNone(s2c)
        assert c2s is not None and s2c is not None
        self.assertEqual(c2s.leaf_count, 32496)
        self.assertEqual(s2c.leaf_count, 32628)

        nv = NameValidator.from_ddo_dir(ddo_dir)
        self.assertIsNotNone(nv.name_rules)
        self.assertIsNotNone(nv.taboo_filter)
        self.assertTrue(nv.validate_character_name("Aelindra").valid)

        templates.configure(ddo_dir)
        try:
            conts = templates.template_containers(0x700001FD)
            self.assertEqual(len(conts), 5)
            self.assertEqual(conts[0].capacity, 99)
        finally:
            templates.configure(None)


if __name__ == "__main__":
    unittest.main()

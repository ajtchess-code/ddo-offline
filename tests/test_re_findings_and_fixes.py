"""Tests for offline RE findings and capture-driven fixes."""

from __future__ import annotations

import random
import struct
import unittest
from types import SimpleNamespace

from ddo_offline import capture_decode, client_rpc, ddo_world_flow, effect_bar, graphics_records, property_schema, weenie_reader, wire_properties, wlib_disasm
from ddo_offline.property_schema import PROPERTY_TYPE_NAMES, PropertyDefinition
from ddo_offline.turbine_protocol import TurbineHandshakeHandler, TurbineSession
from ddo_offline.world_combat import _SAFE_HUB_ZONES, LiveMonster, LiveZoneCombatState, build_physics_ack_75_sub_object


def _encode_varint_u32(val: int) -> bytes:
    if val < 0x80:
        return bytes([val])
    return bytes([0x80 | ((val >> 8) & 0x7F), val & 0xFF])


class TestPropertySchemaAndWireFixes(unittest.TestCase):
    def test_property_type_names_fixed(self) -> None:
        self.assertEqual(PROPERTY_TYPE_NAMES[13], "Timestamp")
        self.assertEqual(PROPERTY_TYPE_NAMES[18], "StringToken")
        self.assertEqual(PROPERTY_TYPE_NAMES[19], "PropertyID")
        self.assertEqual(PROPERTY_TYPE_NAMES[21], "TriState")

    def test_wire_prop_roundtrips(self) -> None:
        schema = {
            0x1000091A: ("Effect_ApplicationTimestamp", "Timestamp"),
            0x10001001: ("RefProp", "PropertyID"),
            0x10001002: ("TokProp", "StringToken"),
            0x10001003: ("VecProp", "Vector3"),
            0x10001004: ("MapProp", "EnumMapper"),
        }
        cases = [
            (0x1000091A, "Timestamp", 123456.5),
            (0x10001001, "PropertyID", 0x1000090E),
            (0x10001002, "StringToken", 0x0A1B2C3D),
            (0x10001003, "Vector3", (1.25, -2.5, 3.75)),
            (0x10001004, "EnumMapper", 0x0102030405060708),
        ]
        for pid, tname, expected in cases:
            raw = wire_properties.encode_prop(pid, tname, expected)
            dec_pid, pos = wire_properties.read_prop_id(raw, 0)
            self.assertEqual(dec_pid, pid)
            val, end = wire_properties.read_prop_value(raw, pos, tname, schema)
            self.assertEqual(end, len(raw))
            self.assertEqual(val, expected)

    def test_weenie_reader_timestamp_and_tristate(self) -> None:
        pdefs = {
            1: PropertyDefinition(prop_id=1, name="TsProp", data_type=13),
            2: PropertyDefinition(prop_id=2, name="TriProp", data_type=21),
            3: PropertyDefinition(prop_id=3, name="TokProp", data_type=18),
        }
        ts_val, pos = weenie_reader.decode_property_value(struct.pack("<d", 987.25), 0, pdefs[1], pdefs)
        self.assertEqual((ts_val, pos), (987.25, 8))
        tri_val, pos = weenie_reader.decode_property_value(b"\x02", 0, pdefs[2], pdefs)
        self.assertEqual((tri_val, pos), (2, 1))
        tok_val, pos = weenie_reader.decode_property_value(struct.pack("<I", 0x1234ABCD), 0, pdefs[3], pdefs)
        self.assertEqual((tok_val, pos), ("0x1234ABCD", 4))


class TestMultiRpcAndEffectBar(unittest.TestCase):
    def test_find_all_rpcs_and_dispatch_past_hover(self) -> None:
        hover = b"\x02\x40\x01\x00\x01\x00\x80\xbd\x11\x00\x00\x01\x00\x53\x86\x08\x00\x00\x00" + b"\xff" * 8
        bank_req = b"\x02\x40\x01\x00\x02\x00\x80\xbd\x15\x00\x00\x3c\x00\x5a\x89\x0c\x00\x00\x00" + struct.pack("<I", 2) + b"\xe2\x14\x08\x00\x00\x00\x55\x02"
        combined = hover + bank_req
        calls = client_rpc.find_all_rpcs(combined)
        self.assertEqual([(c.interface, c.method) for c in calls], [(0x8653, 0x01), (0x895A, 0x3C)])

        handler = TurbineHandshakeHandler(quiet=True)
        sess = TurbineSession(channel="zone", endpoint=("127.0.0.1", 50000), session_id=0x4444)
        sess.seq_server = 40
        sess.zone_spawn_done = True
        sess.zone_transfer = SimpleNamespace(
            char_iid=b"\xe2\x14\x08\x00\x00\x00\x55\x02",
            char_name="VaultTester",
            entity_did=0x70000212,
            gender_enum=0x1000,
            subscription="OFFLINE",
            class_did=0x70000004,
            roster_34_blob=None,
            zone_slug="korthos_village",
        )
        cs = LiveZoneCombatState(zone_slug="korthos_village", player_name="VaultTester", class_name="Fighter", level=1)
        sess.combat_state = cs
        # Build synthetic decrypted world packet (`action=ACTION_DATA`, body=`combined`) through bank_rpc dispatch path
        from ddo_offline.bank_rpc import handle_bank_rpc
        replies = handle_bank_rpc(handler, sess, cs, calls[1])
        self.assertTrue(any(b"\x00\x39\x00\x5a\x89" in r for r in replies))

    def test_add_effect_payload_matches_live_capture_exact(self) -> None:
        live_hex = (
            "031da919009144010021a91900000000008e01914401000100000021a9190001000000000000"
            "20503c0070000000106d000880e5540010016dec00490e03491a000000000000000049070000"
            "80bf6dea0080b742001000499101"
        )
        built = effect_bar.build_add_effect_payload(0x70003C50, 3, duration_sec=-1.0, applied_at=0.0)
        self.assertEqual(built.hex(), live_hex)
        parsed = effect_bar.parse_add_effect_payload(built)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed["effect_did"], 0x70003C50)
        self.assertEqual(parsed["effect_id"], 3)
        self.assertEqual(parsed["duration"], -1.0)
        self.assertEqual(effect_bar.effect_did_for_buff("Shield of Faith"), 0x700002C4)

    def test_combat_emits_effect_bar_add_and_remove(self) -> None:
        sess = TurbineSession(channel="zone", endpoint=("127.0.0.1", 50000), session_id=0x5556)
        sess.seq_server = 20
        piid = b"\xe2\x14\x08\x00\x00\x00\x55\x02"
        cs = LiveZoneCombatState(
            zone_slug="korthos_village",
            player_name="Caster",
            class_name="Sorcerer",
            level=2,
            sp=100,
            max_sp=100,
            class_did=0x7000000B,
        )
        # Toggle stealth adds Sneaking icon, sneak attack removes it
        s_on = cs.toggle_stealth(sess, piid, enabled=True)
        self.assertIn(b"\x00\x41\x00\xfa\x84", s_on[0])
        mob_iid = b"\xaa\x02\x00\x00\x00\x00\x29\x03"
        cs.monsters[mob_iid] = LiveMonster(
            iid=mob_iid, entity_did=0x70001001, name="Rat", max_hp=20, hp=20, ac=5,
            attack_bonus=1, damage_max=4, xp_reward=10, gold_reward=1,
        )
        atk = cs.handle_attack(sess, piid, mob_iid, rng=random.Random(1))
        self.assertIn(b"\x00\x3f\x00\xfa\x84", atk[0])

        # Buff expiry emits 0x84FA/0x3F
        eid = cs.alloc_effect_id()
        cs.apply_buff("Mage Armor", "ac", 4, 5.0, now=100.0, effect_id=eid, effect_did=0x700002CC)
        exp_pkts = cs.tick(sess, now=200.0)
        self.assertTrue(any(b"\x00\x3f\x00\xfa\x84" in p for p in exp_pkts))


class TestPhysicsCaptureWlibAndMapBlock(unittest.TestCase):
    def test_hub_zones_and_physics_75(self) -> None:
        for slug in ("the_harbor", "the_marketplace", "hall_of_heroes_eberron", "house_kundarak_enclave"):
            self.assertIn(slug, _SAFE_HUB_ZONES)

        sub = build_physics_ack_75_sub_object(
            1, 10, 0x01E3A45F, 1.0, 2.0, 3.0, 0,
            pos_flags=0x08, room=5, vz=-2.0, swim_vz=1.5,
        )
        parsed = ddo_world_flow.parse_physics_75(sub[8:])
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed["room"], 5)
        self.assertAlmostEqual(float(parsed["vz"]), -2.0, places=4)

        # 17-byte stance trailer (`00 02 08 ...`)
        stance = (
            b"\x00\x00"
            + struct.pack("<II", 42, 0x0302C45F)
            + b"\x08"
            + struct.pack("<H", 7)
            + struct.pack("<fff", 1.0, 2.0, 3.0)
            + b"\x10\x01"
            + bytes.fromhex("00020800000000000003040c0400000000")
        )
        ph_stance = ddo_world_flow.parse_physics_75(stance)
        self.assertIsNotNone(ph_stance)
        assert ph_stance is not None
        self.assertTrue(ph_stance["airborne"])

        # 25-byte ladder trailer (`00 03 02 ...`)
        ladder = (
            b"\x00\x08"
            + struct.pack("<II", 43, 0x01E3A45F)
            + b"\x08"
            + struct.pack("<H", 6)
            + struct.pack("<fff", 1.0, 2.0, 4.0)
            + b"\x10\x01"
            + struct.pack("<f", 2.5)
            + bytes.fromhex("000302000000000000010405" + "00" * 13)
        )
        ph_lad = ddo_world_flow.parse_physics_75(ladder)
        self.assertIsNotNone(ph_lad)
        assert ph_lad is not None
        self.assertFalse(ph_lad["airborne"])
        self.assertAlmostEqual(float(ph_lad["climb_vz"]), 2.5, places=4)

    def test_capture_decode_ui_rpc_and_resplit(self) -> None:
        self.assertEqual(capture_decode.OBJECT_OPS["80ab"], "listener_bitfields")
        hdr = bytes.fromhex("02400100010080bd5a00")
        eff_body = b"\x00\x41\x00\xfa\x84" + struct.pack("<I", 90) + effect_bar.build_add_effect_payload(0x700002CC, 7, duration_sec=300.0)
        ui = capture_decode.decode_ui_message(hdr, eff_body)
        self.assertIsNotNone(ui)
        assert ui is not None
        self.assertEqual(ui["kind"], "effect_add")
        self.assertEqual(ui["effect_did"], "0x700002cc")
        self.assertEqual(ui["effect_id"], 7)

        # Colliding 0x06 on Bank (0x895A/0x06) must NOT classify as dialogue
        self.assertIsNone(capture_decode.decode_ui_message(hdr, b"\x00\x06\x00\x5a\x89\x00\x00\x00\x00"))

        # C->S annotate keeps 0x8573/0x01 dialogue_click and skips 0x8653/0x01 hover
        dlg = b"\x00\x01\x00\x73\x85\x08\x00\x00\x00" + b"\x00" * 8
        hov = b"\x00\x01\x00\x53\x86\x08\x00\x00\x00" + b"\xff" * 8
        notes = capture_decode.annotate([(hdr, hov), (hdr, dlg)], "C->S")
        self.assertEqual(notes["requests"], [{"type": 1, "interface": "0x8573", "kind": "dialogue_click"}])

    def test_wlib_section16_and_map_block_slices(self) -> None:
        # Synthetic 1-package Section 16 (`pkg_id = 0x3b5` / `0x83b5` sparse or 1 package idx 0)
        sec = bytearray()
        sec.extend(_encode_varint_u32(1))
        sec.append(1)
        sec.extend(struct.pack("<hH", -1, 0))
        sec.extend(struct.pack("<I", 0))  # blob_len = 0
        sec.extend(_encode_varint_u32(1))
        sec.extend(struct.pack("<H", 0x0010))
        sec.extend(_encode_varint_u32(2))
        sec.extend(struct.pack("<2i", 0x100, -1))
        sec.extend(_encode_varint_u32(2))
        sec.extend(struct.pack("<2h", -1, 0))
        pkgs = wlib_disasm.parse_section16_packages(bytes(sec))
        self.assertEqual(wlib_disasm.resolve_sc_rpc(pkgs, 0x8000, 1), 0x100)
        self.assertIsNone(wlib_disasm.resolve_sc_rpc(pkgs, 0x8000, 0))
        self.assertEqual(wlib_disasm.native_name(0x610006), "rpc.read_u32")
        self.assertEqual(wlib_disasm.native_name(0x5B20001), "net.send_ifun_1")

        mb = graphics_records.MapBlock(
            did=0x8011678B,
            region=1,
            landblock=(0x67, 0x8B),
            metadata_words=(0x01000000, 0x00010534, 0x00001234, 0x1736D800),
        )
        self.assertEqual(mb.read_slice(0x103), 0x01)
        self.assertEqual(mb.read_slice(0x204), 0x0534)
        self.assertTrue(mb.secondary_layer_flag)


if __name__ == "__main__":
    unittest.main()

"""The UI/RPC channel (`80 bd`) parses into interface + method calls."""

from __future__ import annotations

import unittest

from ddo_offline.client_rpc import find_rpc, parse_rpc


class ClientRpcTests(unittest.TestCase):
    def test_dialogue_click(self) -> None:
        # header `02 40 01 00 89 01 80 bd 11 00`, body: version, method 1, interface 0x8573, 8-byte payload
        msg = bytes.fromhex("024001008901" "80bd1100" "000100738508000000ffffffff0d000000")
        call = find_rpc(msg)
        assert call is not None
        self.assertEqual((call.interface, call.method), (0x8573, 0x01))
        self.assertEqual(call.name, "Conversation.click_option")
        self.assertEqual(call.payload, bytes.fromhex("ffffffff0d000000"))

    def test_take_item_and_unknown_interface(self) -> None:
        call = parse_rpc(bytes.fromhex("00120012840800000094199fb104002a03"))
        assert call is not None
        self.assertEqual(call.name, "Container.0x12")
        self.assertEqual(call.payload, bytes.fromhex("94199fb104002a03"))
        call = parse_rpc(bytes.fromhex("0003002b8600000000"))
        assert call is not None
        self.assertEqual((call.interface, call.method, call.payload), (0x862B, 3, b""))
        self.assertEqual(call.name, "0x862B.0x03")

    def test_rejects_non_rpc_bodies(self) -> None:
        self.assertIsNone(parse_rpc(b"\x01\x02"))
        self.assertIsNone(parse_rpc(bytes.fromhex("0001007300")))  # interface without the high bit


class UsedObjectTests(unittest.TestCase):
    def test_rest_shrine_use_names_the_shrine(self) -> None:
        from ddo_offline.client_rpc import used_object

        # live capture: TimedUse.use_timed_object(DID 0x7000257b, shrine, 0, player)
        body = bytes.fromhex("0009009e871c0000007b25007001000001384e1a0400000000000000002817080000002a02")
        call = parse_rpc(body)
        assert call is not None
        self.assertEqual(used_object(call), bytes.fromhex("01000001384e1a04"))
        self.assertIsNone(used_object(parse_rpc(bytes.fromhex("000400aa860400000065b50070"))))  # type: ignore[arg-type]


class FindRpcTests(unittest.TestCase):
    def test_body_follows_the_two_byte_length(self) -> None:
        # From a play log: these were misread as interface 0xAE00 / 0xC900.
        msg = bytes.fromhex("024001000a0080bd3100000100ae84280000000134c3000000000010b9010500")
        call = find_rpc(msg)
        assert call is not None
        self.assertEqual((call.interface, call.method), (0x84AE, 0x01))
        msg = bytes.fromhex("02400100060080bd0900000400c98c00000000")
        call = find_rpc(msg)
        assert call is not None
        self.assertEqual((call.interface, call.method), (0x8CC9, 0x04))
        # packed length
        msg = bytes.fromhex("02500100a900000380bd81b4000e00b3836c040000")
        call = find_rpc(msg)
        assert call is not None
        self.assertEqual((call.interface, call.method), (0x83B3, 0x0E))


class StoreTomeTests(unittest.TestCase):
    def test_tome_is_an_item_until_used(self) -> None:
        from ddo_offline.store_delivery import build_store_delivery, use_store_item
        from ddo_offline.world_combat import LiveZoneCombatState

        cs = LiveZoneCombatState.create_for_zone("the_grotto", "Texas", class_did=0x7000000B)
        owner = bytes.fromhex("e214080000002a02")
        subs = build_store_delivery(cs, 0x7002FED2, owner, 1.0e9, effect=("tome_cha", 8, "+8 Tome of Charisma"))
        if not subs:
            self.skipTest("item template not available")
        iid = next(iter(cs.item_effects))
        cha = cs.abilities["CHA"]
        used = use_store_item(cs, iid)
        assert used is not None
        (eff, val, name), remove = used
        self.assertEqual((eff, val), ("tome_cha", 8))
        self.assertEqual(remove[0][:4], b"\x04\x04\x02\x00")
        self.assertIn(iid, remove[0])
        self.assertEqual(cs.abilities["CHA"], cha)  # stats change when the server applies the effect
        self.assertIsNone(use_store_item(cs, iid))  # used up


class TomeReadingTests(unittest.TestCase):
    """A tome's use action ("Reading...", 10 s) is built from the recorded Rest action."""

    REST = {
        "Progress@Action.m_eBar": 0x10000C5A,
        "Action@Action.m_eChargeUpScriptID": 0x10001824,
        "Action@Action.m_eDeliveryScriptID": 0x1000181A,
        "Action@Action.m_eHoldScriptID": 0x100017FE,
        "Action@Action.m_fHoldDuration": 12.0,
    }
    READ = {
        "Progress@Action.m_eBar": 0x10000C5A,
        "Action@Action.m_eChargeUpScriptID": 0x10002051,
        "Action@Action.m_eDeliveryScriptID": 0x10002050,
        "Action@Action.m_eHoldScriptID": 0x10002053,
        "Action@Action.m_fHoldDuration": 10.0,
    }

    def test_derived_reading_action(self) -> None:
        import struct
        from unittest import mock

        from ddo_offline import templates
        from ddo_offline.action_script import ActionLibrary, action_hold_seconds

        props = {0x7000257B: self.REST, 0x7000B96E: self.READ, 0x7002FECE: {"Usage@Usable.m_didAction": "0x7000B96E"}}
        with mock.patch.object(templates, "template_properties", lambda did: props.get(did)):
            lib = ActionLibrary()
            if 0x7000257B not in lib.templates:
                self.skipTest("action templates not built")
            self.assertEqual(lib.resolve(0x7000B96E, 0, 0), 0x7000B96E)
            b = lib.templates[0x7000B96E].bundles[0]
            self.assertIn(struct.pack("<I", 0x7000B96E), b)
            for packed in (b"\x10\xa0\x51", b"\x10\xa0\x50", b"\x10\xa0\x53"):
                self.assertIn(packed, b)
            self.assertIn(b"\x64\x82" + struct.pack("<f", 10.0), b)
            self.assertNotIn(struct.pack("<I", 0x7000257B), b)
            self.assertEqual(action_hold_seconds(0x7000B96E), 10.0)
            self.assertIsNone(lib.resolve(0x70001234, 0, 0))  # not a progress action

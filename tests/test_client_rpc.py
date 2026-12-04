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

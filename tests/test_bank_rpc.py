import struct
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ddo_offline.bank_rpc import IFACE_BANK, METHOD_DEPOSIT_ITEM, handle_bank_rpc
from ddo_offline.client_rpc import RpcCall


class BankDepositTests(unittest.TestCase):
    def test_failed_bank_write_preserves_backpack_item(self) -> None:
        item_iid = b"item-id!"
        char_iid = b"char-id!"
        combat = SimpleNamespace(
            locked_items=set(),
            equipped_weapon_iid=None,
            registered_items={item_iid: (0x70001234, "Test item")},
            item_prices={item_iid: 55},
            backpack_slots={4: item_iid},
            next_chat_seq=lambda: 1,
            next_msg_seq=lambda: 2,
        )
        session = SimpleNamespace(zone_transfer=SimpleNamespace(char_iid=char_iid))
        rpc = RpcCall(IFACE_BANK, METHOD_DEPOSIT_ITEM, struct.pack("<II8s8s", 0, 1, item_iid, char_iid))
        handler = Mock()

        with (
            TemporaryDirectory() as directory,
            patch("ddo_offline.ddo_login_flow.DEFAULT_DB_PATH", Path(directory) / "missing" / "save.db"),
            patch("ddo_offline.world_combat.build_server_chat_sub_object", return_value=b"error") as chat,
            patch("ddo_offline.world_combat.pack_combat_sub_objects", return_value=b"packet") as pack,
        ):
            self.assertEqual(handle_bank_rpc(handler, session, combat, rpc), [b"packet"])

        self.assertEqual(combat.registered_items, {item_iid: (0x70001234, "Test item")})
        self.assertEqual(combat.item_prices, {item_iid: 55})
        self.assertEqual(combat.backpack_slots, {4: item_iid})
        self.assertFalse(hasattr(combat, "bank_iid_to_row"))
        handler._persist_inventory.assert_not_called()
        self.assertIn("still in your backpack", chat.call_args.args[2])
        pack.assert_called_once_with(session, [b"error"])

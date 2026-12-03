import struct
import unittest

from ddo_offline.store_delivery import build_store_delivery, build_item_create_body, store_item_iid
from ddo_offline.web_ui import OFFLINE_STORE_CATALOG
from ddo_offline.world_combat import LiveZoneCombatState

OWNER = bytes.fromhex("1122334455667788")


class TestStoreDelivery(unittest.TestCase):
    def test_creation_carries_item_owner_and_no_recorded_character(self) -> None:
        iid = store_item_iid(0)
        body = build_item_create_body(0x7002FECF, iid, OWNER, 45_000_000.0)
        self.assertIsNotNone(body)
        self.assertEqual(body[9:13], struct.pack("<I", 0x7002FECF))
        self.assertEqual(body.count(OWNER), 3)
        self.assertIn(b"\x03\x9b" + iid, body)
        self.assertNotIn(bytes.fromhex("2817080000002a02"), body)
        self.assertNotIn("Monkfoot".encode("utf-16-le"), body)

    def test_delivery_puts_item_in_a_backpack_slot(self) -> None:
        cs = LiveZoneCombatState(zone_slug="the_grotto", player_name="X", player_ac=1)
        subs = build_store_delivery(cs, 0x7000C28D, OWNER, 45_000_000.0)
        iid = store_item_iid(0)
        self.assertEqual(subs[0][:16], b"\x04\x00\x02\x00\x00\x00" + iid + b"\x80\x83")
        self.assertEqual(subs[1], b"\x04\x00\x02\x00\x01\x00" + iid + b"\x5f\x07\x00\x07\xc7" + struct.pack("<I", 0x8000001E))
        self.assertIn(iid, cs.registered_items)
        second = build_store_delivery(cs, 0x7000C28D, OWNER, 45_000_000.0)
        self.assertNotEqual(second[0][6:14], iid)

    def test_catalog_items_with_real_items(self) -> None:
        with_item = [i for i in OFFLINE_STORE_CATALOG if i.get("item_did")]
        self.assertGreaterEqual(len(with_item), 10)


if __name__ == "__main__":
    unittest.main()

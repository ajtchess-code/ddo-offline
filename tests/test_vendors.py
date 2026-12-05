import unittest

from ddo_offline.vendors import stock_lines, vendor_from_props

TABLES = {
    0x70002D67: {"Shop_Sell_Modifier": 1.2, "Shop_Buy_Modifier": 0.1, "Shop_Buy_MinValue": 1, "Shop_Buy_MaxValue": 100000000},
    0x700006E0: {"Item_Value": 50, "Name": {"text": "Thieves' Tools[sp]"}},
    0x70000C40: {"Item_Value": 5, "Name": {"text": "Arcane-1: Pinch of Fine Sand[E]"}},
}
VENDOR = {
    "Name": {"text": "Grimm Toboras[mn]"},
    "Shop_Array": ["0x70002D67"],
    "Creation_Array": [
        {"Creation_Quantity": 10, "Creation_Entity": "0x70000C40", "Creation_IsWorldPlacement": False},
        {"Creation_Quantity": 50, "Creation_Entity": "0x700006E0", "Creation_IsWorldPlacement": False},
        {"Creation_Quantity": 1, "Creation_Entity": "0x70009999", "Creation_IsWorldPlacement": True},
    ],
}


class TestVendors(unittest.TestCase):
    def setUp(self):
        self.v = vendor_from_props(0x7000B994, VENDOR, TABLES.get)

    def test_stock_and_prices(self):
        self.assertEqual(self.v.name, "Grimm Toboras")
        self.assertEqual([(i.name, i.price, i.quantity) for i in self.v.stock],
                         [("Arcane-1: Pinch of Fine Sand", 6, 10), ("Thieves' Tools", 60, 50)])
        self.assertEqual(self.v.buy_back_price(50), 5)
        self.assertEqual(self.v.buy_back_price(0), 0)

    def test_find(self):
        self.assertEqual(self.v.find("2").name, "Thieves' Tools")
        self.assertEqual(self.v.find("sand").price, 6)
        self.assertIsNone(self.v.find("longsword"))

    def test_not_a_vendor(self):
        self.assertIsNone(vendor_from_props(1, {"Name": {"text": "Jeets"}}, TABLES.get))

    def test_lines(self):
        lines = stock_lines(self.v)
        self.assertIn("Grimm Toboras", lines[0])
        self.assertEqual(lines[2], "  2. Thieves' Tools - 60 gp (50 in stock)")


if __name__ == "__main__":
    unittest.main()

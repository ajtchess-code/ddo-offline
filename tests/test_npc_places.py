import math
import struct
import unittest

from ddo_offline import npc_places as N


def _place(**kw):
    base = dict(area=0x7000B565, template=0x7000B90A, name="Jeets Shimis", region=1, block_x=0x65, block_y=0x8C,
                room=0, x=48.02438735961914, y=125.85888671875, z=208.10, yaw=-2.7792079586154137)
    base.update(kw)
    return N.NpcPlace(**base)


class TestNpcSpawn(unittest.TestCase):
    def test_outdoor_spawn_matches_recorded_layout(self):
        # Shipwreck Shore recording: Jeets' position and create messages.
        e = N.npc_spawn_entry(5, _place(), instance=0x57)
        (ph, pd), (ch, cd) = e["pieces"]
        self.assertTrue(pd.startswith("00043786f6fda267854100df658c5700f9184042c0b7fb42"))
        self.assertTrue(pd.endswith("7100"))
        self.assertEqual(ph[-6:], "531e00")
        self.assertEqual(
            cd,
            "000480810d000000000ab9007005000057c05816047311000000000302d70002a20000803f80a9500010007402000000000000020000",
        )
        self.assertEqual(ch[-8:], "80833600")

    def test_indoor_spawn_has_room_and_kind(self):
        p = _place(block_x=2, block_y=8, room=7, x=31.7, y=32.3, z=-100.45, yaw=0.0)
        e = N.npc_spawn_entry(0x17, p)
        (ph, pd), (_ch, cd) = e["pieces"]
        body = bytes.fromhex(pd)
        self.assertEqual(body[11:18], bytes.fromhex("5f020801080700"))
        self.assertEqual(len(body), 0x20)
        self.assertEqual(ph[-6:], "532000")
        self.assertIn("17000001" + "88201004", cd)

    def test_heading(self):
        self.assertEqual(N.heading_byte(0.0), 0)
        self.assertEqual(N.heading_byte(-math.pi / 2), 64)
        self.assertAlmostEqual(N.yaw_of((math.cos(0.5), 0.0, 0.0, math.sin(0.5))), 1.0)

    def test_table_scan(self):
        # One agent entry and one map-note entry; only the agent is kept, with its label.
        def entry(tmpl, label_tok):
            head = bytes([0x1B, 1, 0x65, 0x8C]) + struct.pack("<H", 0) + struct.pack("<fff", 1.0, 2.0, 3.0)
            head += struct.pack("<III", 0x7000B565, 0, tmpl)
            tail = struct.pack("<II", 0x694, 0) + b"\x00" + struct.pack("<II", label_tok, 0x25007FB7) + b"\x00\x01\x00"
            return head + tail + b"\x00" * 8

        data = b"\x00" * 8 + entry(0x7000B90A, 1) + entry(0x7000B562, 2)
        names = {1: "Jeets Shimis[mn]", 2: "The Grotto"}
        got = N.npc_places_from_table(data, lambda t: t == 0x7000B90A, lambda tab, tok: names.get(tok))
        self.assertEqual([(p.name, p.template) for p in got], [("Jeets Shimis", 0x7000B90A)])
        self.assertEqual(N.npcs_in_area(got, 0x7900B565), got)


if __name__ == "__main__":
    unittest.main()

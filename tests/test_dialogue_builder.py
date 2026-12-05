import gzip
import json
import struct
import unittest
from pathlib import Path

from ddo_offline.dialogue_builder import Option, build_show_dialogue_body, parse_show_dialogue_body, show_dialogue_rpc

DATA = Path(__file__).resolve().parents[1] / "data" / "jeets_dialogue.json.gz"


def recorded_bodies():
    steps = json.load(gzip.open(DATA))
    for si, step in enumerate(steps):
        raw = b"".join(bytes.fromhex(d) for e in step for _h, d in e["pieces"])
        i = raw.find(bytes.fromhex("0006007385"))
        if i >= 0:
            n = struct.unpack_from("<I", raw, i + 5)[0]
            yield si, raw[i + 9 : i + 9 + n]


class TestDialogueBuilder(unittest.TestCase):
    def test_recorded_steps_round_trip(self):
        seen = 0
        for si, body in recorded_bodies():
            d = parse_show_dialogue_body(body)
            again = build_show_dialogue_body(
                d["npc_iid"], d["name"], d["line"], d["options"],
                ids=iter(d["ids"]), title=d["title"], orders=d["orders"], flags=d["flags"],
            )
            self.assertEqual(again, body, f"step {si}")
            seen += 1
        self.assertGreaterEqual(seen, 8)

    def test_weapon_menu_values(self):
        bodies = dict(recorded_bodies())
        opts = parse_show_dialogue_body(bodies[5])["options"]
        self.assertEqual([o.value for o in opts], [0, 1, 2, 3, 4, 5, -1])

    def test_new_dialogue(self):
        iid = bytes.fromhex("3ad517b004002a03")
        body = build_show_dialogue_body(
            iid, (0x0DA44875, 0x25007FB7), (0x0F6F6702, 0x25007FFC),
            [Option(0x08F50B05, 0x25007FFC, 0), Option(0x049AE2D5, 0x250002F9, -1, closes=True)],
        )
        d = parse_show_dialogue_body(body)
        self.assertEqual(d["npc_iid"], iid)
        self.assertEqual([(o.token, o.value, o.closes) for o in d["options"]],
                         [(0x08F50B05, 0, False), (0x049AE2D5, -1, True)])
        self.assertEqual(show_dialogue_rpc(body)[:5], bytes.fromhex("0006007385"))


if __name__ == "__main__":
    unittest.main()

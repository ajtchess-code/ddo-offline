import struct
import unittest
from types import SimpleNamespace

from ddo_offline.script_graphs import GraphReader, conversation_lines

DEFS = {
    0x4B0: SimpleNamespace(name="ConversationScript_DialogText", data_type=7, children=[]),
    0x4BA: SimpleNamespace(name="ConversationScript_ResponseOrder", data_type=2, children=[]),
}
SCHEMA = {
    "LabelScriptNode": {"parent": None, "fields": [["Name", 14, 1094]]},
    "GotoScriptNode": {"parent": None, "fields": [["Name", 14, 1095]]},
    "ConversationScriptNode": {"parent": None, "fields": [
        ["DefaultValue", None, None], ["DialogText", 15, 1200], ["EndText", 15, 1338],
        ["EmoteScript", 1, 1202], ["Speaker", 2, 1295]]},
    "ResponseScriptPort": {"parent": None, "fields": [
        ["ResponseText", 15, 1201], ["EmoteScript", 1, 1202], ["CallProperties", None, None], ["Order", 5, 1210]]},
    "SequenceScriptPort": {"parent": None, "fields": [["Order", 5, 193]]},
}
TYPES = {48: "Label", 49: "Goto", 52: "Conversation"}


def si(tok):
    return b"\x00" + struct.pack("<II", tok, 0x2500B02A) + b"\x00\x01\x00"


def base(node_id):
    return b"\x01\x00\x01\x00\x00\x01" + struct.pack("<fff", 1.0, 0.0, 1.0) + b"\x00" + struct.pack("<I", node_id)


def name(s):
    return bytes([len(s)]) + s.encode()


class TestScriptGraphs(unittest.TestCase):
    def graph(self):
        goto = b"\x31" + name("root") + base(3) + b"\x00" * 8
        response = b"\x1a" + si(2) + b"\x00" * 4 + b"\x00\x00" + struct.pack("<II", 1, 0x1A) + b"\x01" + goto
        conv = (b"\x34" + struct.pack("<Ii", 0x4BA, -1) + si(1) + si(0) + b"\x00" * 8 + base(2)
                + struct.pack("<I", 1) + response + struct.pack("<I", 0))
        label = b"\x30" + name("root") + base(1) + struct.pack("<I", 1) + b"\x01" + struct.pack("<II", 1, 1) + b"\x01" + conv + struct.pack("<I", 0)
        return b"\x01" + label + struct.pack("<II", 1, 0x0C000001)

    def test_parse_tree(self):
        g = GraphReader(SCHEMA, DEFS, TYPES).parse(self.graph())
        self.assertIsNotNone(g)
        self.assertEqual(g["dependencies"], [0x0C000001])
        label = g["roots"][0]
        self.assertEqual((label["cls"], label["fields"]["Name"], label["id"]), ("LabelScriptNode", "root", 1))
        conv = label["ports"][0]["targets"][0]
        self.assertEqual(conv["cls"], "ConversationScriptNode")
        port = conv["ports"][0]
        self.assertEqual((port["cls"], port["fields"]["Order"]), ("ResponseScriptPort", 1))
        lines = conversation_lines(g, lambda s: f"tok{int(s['token_id'], 16)}")
        self.assertEqual(lines, [(1, "npc", "tok1"), (2, "player", "tok2")])


if __name__ == "__main__":
    unittest.main()

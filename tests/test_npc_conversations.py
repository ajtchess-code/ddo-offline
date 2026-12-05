import unittest

from ddo_offline.dialogue_builder import parse_show_dialogue_body
from ddo_offline.npc_conversations import CLOSE_LABEL, Conversation


def si(tok):
    return {"token_id": hex(tok), "table_did": "0x2500B02A"}


def node(cls, fields=None, ports=None):
    return {"cls": cls, "fields": fields or {}, "ports": ports or [], "id": 0, "comment": ""}


def response(tok, order, targets):
    return {"kind": 0x1A, "cls": "ResponseScriptPort", "fields": {"ResponseText": si(tok), "Order": order}, "targets": targets}


class TestNpcConversation(unittest.TestCase):
    def setUp(self):
        reply = node("ConversationScriptNode", {"DialogText": si(0x20)}, [
            response(0x21, 1, [node("ScriptletParameterScriptNode", {"ParameterName": "Goto_Root"})]),
        ])
        cost = node("GameCallbackScriptNode", {}, [{"kind": 1, "cls": "ScriptPort", "fields": {}, "targets": [reply]}])
        self.root = node("ConversationScriptNode", {"DialogText": si(0x10), "EndText": si(0x11)}, [
            response(0x13, 2, [node("GotoScriptNode", {"Name": "later"})]),
            response(0x12, 1, [cost]),
        ])
        later = node("LabelScriptNode", {"Name": "later"}, [{"kind": 1, "cls": "SequenceScriptPort", "fields": {}, "targets": []}])
        graph = {"roots": [node("LabelScriptNode", {"Name": "start"}, [{"kind": 1, "cls": "SequenceScriptPort", "fields": {}, "targets": [self.root]}]), later]}
        self.conv = Conversation(graph, b"\x01" * 8, (0x0DA44875, 0x25007FB7))

    def test_menu_in_order_with_close(self):
        d = parse_show_dialogue_body(self.conv.start())
        self.assertEqual(d["line"][0], 0x10)
        self.assertEqual([(o.token, o.value, o.closes) for o in d["options"]], [(0x12, 0, False), (0x13, 1, False), (0x11, -1, True)])

    def test_follow_and_return_to_root(self):
        self.conv.start()
        d = parse_show_dialogue_body(self.conv.choose(0))  # through the game callback
        self.assertEqual(d["line"][0], 0x20)
        self.assertEqual(d["options"][-1].token, CLOSE_LABEL[0])
        d = parse_show_dialogue_body(self.conv.choose(0))  # Goto_Root
        self.assertEqual(d["line"][0], 0x10)
        self.assertIsNone(self.conv.choose(1))  # label with nothing after it: conversation ends
        self.conv.start()
        self.assertIsNone(self.conv.choose(-1))


if __name__ == "__main__":
    unittest.main()


class TestDialoguePackets(unittest.TestCase):
    def test_generated_dialogue_packet(self):
        import time

        from ddo_offline.ddo_world_flow import PendingZoneTransfer
        from ddo_offline.ddo_world_flow import build_npc_dialogue_packets
        from ddo_offline.dialogue_builder import Option, build_show_dialogue_body
        from ddo_offline.turbine_protocol import TurbineSession

        s = TurbineSession(channel="zone", endpoint=("127.0.0.1", 9001), session_id=2)
        s.seq_server = 2
        tr = PendingZoneTransfer(
            handoff_token=b"\x01" * 8, char_iid=bytes.fromhex("e114080000002a02"), char_name="Fatecraft",
            entity_did=0x7002DFBA, gender_enum=0x1000, subscription="DDO_OFFLINE_SUB", created_at=time.time(),
        )
        iid = bytes.fromhex("b1c0010004002a03")
        body = build_show_dialogue_body(iid, (1, 2), (3, 4), [Option(5, 6, -1, closes=True)])
        pkts = build_npc_dialogue_packets(s, tr, iid, body)
        self.assertEqual(len(pkts), 1)
        self.assertIn(body, pkts[0])
        self.assertIn(b"\x00\x50\x7f" + iid, pkts[0])

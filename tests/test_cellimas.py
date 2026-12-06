import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ddo_offline.ddo_login_flow import load_character_inventory, load_character_quests
from ddo_offline.ddo_world_flow import PendingZoneTransfer
from ddo_offline.dialogue_builder import parse_show_dialogue_body
from ddo_offline.grotto_dialogue import INTRO
from ddo_offline.quest_rewards import GROTTO_QUEST, QUEST_STATUS_COMPLETED, QUEST_STATUS_UNDERWAY, build_rpc_sub_object
from ddo_offline.quest_script import make_runner
from ddo_offline.turbine_protocol import ACTION_DATA, TurbineHandshakeHandler, TurbineHeader, TurbineSession
from ddo_offline.udp_server import inspect_turbine_datagram
from ddo_offline.world_combat import LiveZoneCombatState


class TestCellimas(unittest.TestCase):
    def test_branch_choices_and_claim_only_selected_reward(self) -> None:
        runner = make_runner("the_grotto")
        handler = TurbineHandshakeHandler(quiet=True, send_login_sequence=True, login_profile="ddo")
        addr = ("127.0.0.1", 10548)
        session = TurbineSession(channel="zone", endpoint=addr, session_id=2)
        handler.sessions_by_id["zone", 2] = session
        cs = LiveZoneCombatState.create_for_zone("the_grotto_dungeon", "Hero")
        session.setup_complete = session.zone_spawn_done = session.stats_synced = True
        session.combat_state, session.quest_runner = cs, runner
        player = bytes.fromhex("1020304050607080")
        session.zone_transfer = PendingZoneTransfer(
            handoff_token=bytes(8), char_iid=player, char_name="Hero", entity_did=0x70000212,
            gender_enum=0x1000, subscription="DDO_OFFLINE_SUB", zone_slug="the_grotto_dungeon",
        )
        npc = runner.beats[0]["npc"]

        def click(value: int, dialog: int):
            return runner.on_dialogue_click(100.0, value, dialog)

        def assert_line(event, node: str) -> None:
            iid, body = event.dialogue
            parsed = parse_show_dialogue_body(body)
            self.assertEqual(iid, bytes.fromhex(npc))
            self.assertEqual(parsed["line"][0], INTRO[node][0])

        assert_line(runner.on_use(npc, 100.0), "identify")
        assert_line(click(1, 29), "questions")
        self.assertFalse(click(2, 7))
        assert_line(click(2, 29), "talbron")
        assert_line(click(0, 29), "sahuagin")
        assert_line(click(0, 29), "questions")
        assert_line(click(0, 29), "mission")
        assert_line(click(1, 29), "employer")
        self.assertNotIn("cellimas_intro", runner.done)

        def rpc(seq: int, interface: int, method: int, payload: bytes) -> list[bytes]:
            body = build_rpc_sub_object(seq, interface, method, payload)
            raw = TurbineHeader(2, len(body), ACTION_DATA, seq, 0, 0).pack_raw20(
                body, xor_value=session.next_client_xor(seq),
            )
            packet = inspect_turbine_datagram(raw, channel="zone", remote_addr=addr)
            return handler.handle_packet(packet, raw, None, addr) or []

        with tempfile.TemporaryDirectory() as tmp, patch("ddo_offline.ddo_login_flow.DEFAULT_DB_PATH", Path(tmp) / "test.db"):
            handler._quest_emit(session, click(-1, 7))
            self.assertIn("cellimas_intro", runner.done)
            self.assertEqual(load_character_quests(player)[GROTTO_QUEST.quest_did]["status"], QUEST_STATUS_UNDERWAY)
            for beat in runner.beats:
                if beat["id"] != "cellimas_end":
                    runner.done.add(beat["id"])

            assert_line(runner.on_use(npc, 200.0), "farewell")
            close_click = struct.pack("<iI", -1, 7)
            rpc(2, 0x8573, 1, close_click)
            self.assertEqual(runner.conv_node, "blessing")
            rpc(2, 0x8573, 1, close_click)
            self.assertIsNone(session.pending_reward_offer)
            offer_packets = rpc(3, 0x8573, 1, close_click)
            offer = session.pending_reward_offer
            self.assertEqual(len(offer.offered_items), 10)
            self.assertIn(bytes.fromhex("000100f686"), b"".join(offer_packets))
            self.assertFalse(cs.registered_items)
            self.assertEqual(cs.xp, 0)
            rapier = next(iid for iid, choice in offer.offered_items if choice.item_did == 0x7000B7E5)
            rpc(4, 0x86F6, 5, offer.container_iid)
            self.assertFalse(cs.registered_items)  # offer requires an explicit selection
            rpc(5, 0x8412, 0x39, rapier)
            rpc(6, 0x86F6, 5, bytes.fromhex("aaaaaaaaaaaaaaaa"))
            self.assertFalse(cs.registered_items)
            with patch("ddo_offline.ddo_login_flow.save_quest_reward_claim", return_value=None):
                rpc(7, 0x86F6, 5, offer.container_iid)
            self.assertFalse(cs.registered_items)
            self.assertIs(session.pending_reward_offer, offer)
            rpc(8, 0x86F6, 5, offer.container_iid)
            self.assertEqual(list(cs.registered_items.values()), [(0x7000B7E5, "Ember Rapier")])
            self.assertEqual([i["item_did"] for i in load_character_inventory(player)], [0x7000B7E5])
            row = load_character_quests(player)[GROTTO_QUEST.quest_did]
            self.assertEqual((row["status"], row["completions"], row["reward_claimed"]), (QUEST_STATUS_COMPLETED, 1, 1))
            self.assertIn("cellimas_end", runner.done)
            xp = cs.xp
            self.assertGreater(xp, 0)
            rpc(9, 0x86F6, 5, offer.container_iid)
            self.assertEqual(len(cs.registered_items), 1)
            self.assertEqual(cs.xp, xp)

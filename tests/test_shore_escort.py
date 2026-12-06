import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ddo_offline.config import OfflineConfig
from ddo_offline.ddo_world_flow import PendingZoneTransfer, parse_entity_53, split_world_packet
from ddo_offline.shore_escort import ARRIVAL_TOKEN, CAMP_POSITION, CAVE_POSITION, OFFER_TOKEN, TALBRON_IID, TEXT_TABLE
from ddo_offline.terrain import HEIGHT_OFFSET_M, TerrainReader, ZoneTerrain
from ddo_offline.turbine_protocol import ACTION_DATA, TurbineHandshakeHandler, TurbineHeader, TurbineSession
from ddo_offline.udp_server import inspect_turbine_datagram
from ddo_offline.world_combat import LiveZoneCombatState


class TestShipwreckShore(unittest.TestCase):
    def test_approach_talk_accept_walk_and_arrival(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cs = LiveZoneCombatState.create_for_zone("the_grotto", "Hero", db_path=Path(tmp) / "unused.db")
        handler = TurbineHandshakeHandler(quiet=True, send_login_sequence=True, login_profile="ddo")
        endpoint = ("127.0.0.1", 10548)
        session = TurbineSession(channel="zone", endpoint=endpoint, session_id=2)
        handler.sessions_by_id["zone", 2] = session
        session.setup_complete = session.zone_spawn_done = session.stats_synced = True
        session.combat_state = cs
        session.zone_transfer = PendingZoneTransfer(
            handoff_token=bytes(8), char_iid=bytes.fromhex("1122334455667788"),
            char_name="Hero", entity_did=0x70000212, gender_enum=0x1000, subscription="DDO_OFFLINE_SUB",
        )
        self.assertEqual(handler._talk_to_talbron(session, cs, approach=True), [])
        self.assertIn(TALBRON_IID, cs.quest_friendly)
        for actual, expected in zip(cs.spawn_pos[TALBRON_IID], CAMP_POSITION):
            self.assertAlmostEqual(actual, expected, places=2)
        cs.pos_x, cs.pos_y, cs.pos_z = CAMP_POSITION
        offer = struct.pack("<II", OFFER_TOKEN, TEXT_TABLE)
        self.assertIn(offer, b"".join(handler._talk_to_talbron(session, cs, approach=True)))
        self.assertEqual(handler._talk_to_talbron(session, cs, approach=True), [])
        self.assertIn(offer, b"".join(handler._start_npc_conversation(session, cs, TALBRON_IID)))

        def click(seq: int, value: int, dialog: int) -> list[bytes]:
            rpc = bytes.fromhex("000100738508000000") + struct.pack("<iI", value, dialog)
            body = bytes.fromhex("02400100010080bd1100") + rpc
            raw = TurbineHeader(2, len(body), ACTION_DATA, seq, 0, 0).pack_raw20(
                body, xor_value=session.next_client_xor(seq),
            )
            rec = inspect_turbine_datagram(raw, channel="zone", remote_addr=endpoint)
            return handler.handle_packet(rec, raw, None, endpoint) or []

        with patch("ddo_offline.turbine_protocol.time.time", return_value=100.0):
            click(2, -1, 7)
            self.assertIsNone(session.talbron_escort.started_at)
            handler._start_npc_conversation(session, cs, TALBRON_IID)
            click(3, 0, 29)
            self.assertEqual(session.talbron_escort.started_at, 100.0)

        with patch("ddo_offline.turbine_protocol.time.time", return_value=136.0):
            packets = [pkt for _, _, pkt in handler.on_tick()]
            self.assertTrue(session.talbron_escort.arrived)
        moves = []
        for packet in packets:
            header = TurbineHeader.unpack_raw20(packet[:20])
            for sub, data in split_world_packet(header.action, packet[20:])[0]:
                if sub[5:14] == TALBRON_IID + b"\x53":
                    moves.append(parse_entity_53(data))
        self.assertGreater(len(moves), 40)
        self.assertEqual(moves[-1]["landblock"], cs.cell_id)
        for axis, expected in zip(("x", "y", "z"), CAVE_POSITION):
            self.assertAlmostEqual(moves[-1][axis], expected, places=2)
        arrival = struct.pack("<II", ARRIVAL_TOKEN, TEXT_TABLE)
        self.assertIn(arrival, b"".join(packets))
        cs.pos_x, cs.pos_y, cs.pos_z = CAVE_POSITION
        self.assertIn(arrival, b"".join(handler._start_npc_conversation(session, cs, TALBRON_IID)))

    def test_shore_terrain_clips_cliff_and_allows_path(self) -> None:
        install = OfflineConfig().find_ddo_install()
        if install is None:
            self.skipTest("needs installed Shipwreck Shore terrain DAT")
        reader = TerrainReader(install)
        self.addCleanup(reader.close)
        terrain = ZoneTerrain(reader, 1, 1.0, 0.0, 1)
        cell = 0x578C65DF
        for x, y, dx, dy, expected in (
            (100.25, 36.0, -0.25, 0.0, (0.0, 0.0)),
            (76.0, 41.0, 0.25, 0.0, (0.25, 0.0)),
        ):
            z = terrain.height(cell, x, y) + HEIGHT_OFFSET_M
            self.assertEqual(terrain.clip_shore_move(cell, x, y, z, dx, dy), expected)

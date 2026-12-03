"""End-to-end tests for Enter World (0x23), Zone Handoff (00000802/00020000), and The Grotto (:9001) spawn."""

from __future__ import annotations

import socket
import struct
import unittest

from ddo_offline.ddo_world_flow import (
    ACTION_ZONE_HANDOFF,
    ACTION_ZONE_SYN,
    split_world_packet,
)
from ddo_offline.turbine_protocol import (
    ACTION_ACK,
    ACTION_CONFIRM_SEQ,
    ACTION_DATA,
    ACTION_SYN,
    ACTION_SYNACK,
    TurbineHandshakeHandler,
    TurbineHeader,
    turbine_header_checksum,
)
from ddo_offline.udp_server import inspect_turbine_datagram
from tests.test_turbine_protocol import LIVE_WORLD_SYN_HEX


class TestWorldFlow(unittest.TestCase):
    def test_enter_world_zone_handoff_and_full_grotto_spawn(self) -> None:
        handler = TurbineHandshakeHandler(
            server_id=0x00F1,
            zone_bind_host="127.0.0.1",
            zone_udp_port=9001,
            quiet=True,
        )

        # 1. Complete Logon (:9000) handshake & Phase 1->2->3
        syn_raw = bytes.fromhex(LIVE_WORLD_SYN_HEX)
        syn_rec = inspect_turbine_datagram(syn_raw, channel="world", remote_addr=("127.0.0.1", 10547))
        synack_raw = handler.handle_packet(syn_rec, syn_raw, None, ("127.0.0.1", 10547))
        assert isinstance(synack_raw, bytes)
        startup_key = struct.unpack_from("<Q", synack_raw[22:], 8)[0]
        assigned_sid = struct.unpack_from(">H", synack_raw[22:], 18)[0]

        ack_body = struct.pack("<Q", startup_key)[::-1] + (b"\xAA" * 16) + struct.pack(">I", 0x12345678)
        ack_raw = TurbineHeader(assigned_sid, len(ack_body), ACTION_ACK, 0, 0, 0x0001E58E).pack_unencrypted(ack_body)
        handler.handle_packet(
            inspect_turbine_datagram(ack_raw, channel="world", remote_addr=("127.0.0.1", 10547)),
            ack_raw,
            None,
            ("127.0.0.1", 10547),
        )
        session = handler.sessions_by_id[("world", assigned_sid)]
        session.login_stage = 3  # Ready at Character Select

        # 2. Send C->S Enter World (0x23) for a custom Character IID
        char_iid = bytes.fromhex("e914080000002a02")
        ew_body = bytes.fromhex("01000104000000000006230900") + char_iid
        ew_raw = TurbineHeader(assigned_sid, len(ew_body), ACTION_DATA, 9, 0, 0x00027344).pack_raw20(
            ew_body, xor_value=session.next_client_xor(9)
        )
        ew_replies = handler.handle_packet(
            inspect_turbine_datagram(ew_raw, channel="world", remote_addr=("127.0.0.1", 10547)),
            ew_raw,
            None,
            ("127.0.0.1", 10547),
        )
        assert isinstance(ew_replies, list)
        # 1 ConfirmSeq + 54 Enter World packets (including 00000802 Zone Handoff!)
        self.assertEqual(len(ew_replies), 55)

        # Locate the 00000802 Zone Handoff packet and verify its IP/Port/Checksum!
        handoff_token = None
        for pkt in ew_replies[1:]:
            phdr = TurbineHeader.unpack_raw20(pkt[:20])
            assert phdr is not None
            pbody = pkt[20:]
            _, calc_dchk = split_world_packet(phdr.action, pbody)
            exp_chk = turbine_header_checksum(
                phdr.session_id,
                phdr.data_length,
                phdr.action,
                phdr.sequence_number,
                calc_dchk,
                phdr.ack_nr,
                xor_value=session.next_server_xor(phdr.sequence_number),
            )
            self.assertEqual(phdr.checksum, exp_chk, f"Checksum mismatch on logon seq={phdr.sequence_number}")
            if phdr.action == ACTION_ZONE_HANDOFF:
                self.assertEqual(len(pbody), 18)
                handoff_token = pbody[:8]
                self.assertEqual(socket.inet_ntoa(pbody[8:12]), "127.0.0.1")
                self.assertEqual(struct.unpack_from(">H", pbody, 12)[0], 9001)

        self.assertIsNotNone(handoff_token, "Expected 00000802 Zone Handoff packet in Enter World burst!")
        assert handoff_token is not None

        # 3. Client connects to Zone Instance (:9001) with ACTION_ZONE_SYN (00020000) carrying reversed token!
        zsyn_body = handoff_token[::-1]
        zsyn_raw = TurbineHeader(0, len(zsyn_body), ACTION_ZONE_SYN, 0, 0, 0).pack_unencrypted(zsyn_body)
        zsynack_raw = handler.handle_packet(
            inspect_turbine_datagram(zsyn_raw, channel="zone", remote_addr=("127.0.0.1", 10548)),
            zsyn_raw,
            None,
            ("127.0.0.1", 10548),
        )
        assert isinstance(zsynack_raw, bytes)
        zhdr = TurbineHeader.unpack_unencrypted(zsynack_raw)
        assert zhdr is not None
        self.assertEqual(zhdr.action, ACTION_SYNACK)
        self.assertEqual(zhdr.session_id, 0x0036)
        z_key = struct.unpack_from("<Q", zsynack_raw[22:], 8)[0]
        z_sid = struct.unpack_from(">H", zsynack_raw[22:], 18)[0]

        # 4. Client sends ACK on Zone (:9001) -> Receives ConfirmSeq + Stage 0 (18 Grotto spawn packets)!
        zack_body = struct.pack("<Q", z_key)[::-1] + (b"\xBB" * 16) + struct.pack(">I", 0)
        zack_raw = TurbineHeader(z_sid, len(zack_body), ACTION_ACK, 0, 0, 0x0001746E).pack_unencrypted(zack_body)
        z_replies = handler.handle_packet(
            inspect_turbine_datagram(zack_raw, channel="zone", remote_addr=("127.0.0.1", 10548)),
            zack_raw,
            None,
            ("127.0.0.1", 10548),
        )
        assert isinstance(z_replies, list)
        self.assertEqual(len(z_replies), 19)  # 1 ConfirmSeq + 18 Stage 0 Grotto spawn packets!

        zsession = handler.sessions_by_id[("zone", z_sid)]
        total_grotto_pkts = 0

        def _verify_zone_pkts(pkts: list[bytes]) -> int:
            verified = 0
            for pkt in pkts:
                ph = TurbineHeader.unpack_raw20(pkt[:20])
                assert ph is not None
                if ph.sequence_number == 0:
                    continue
                pb = pkt[20:]
                _, cd = split_world_packet(ph.action, pb)
                ec = turbine_header_checksum(
                    ph.session_id,
                    ph.data_length,
                    ph.action,
                    ph.sequence_number,
                    cd,
                    ph.ack_nr,
                    xor_value=zsession.next_server_xor(ph.sequence_number),
                )
                self.assertEqual(ph.checksum, ec, f"Checksum mismatch on zone seq={ph.sequence_number}")
                verified += 1
            return verified

        total_grotto_pkts += _verify_zone_pkts(z_replies)

        # 5. Stream remaining Grotto spawn stages via client ConfirmSeq heartbeats until done!
        cseq = 2
        while not zsession.zone_spawn_done:
            cf_body = struct.pack(">I", zsession.seq_server - 1)
            cf_raw = TurbineHeader(z_sid, len(cf_body), ACTION_CONFIRM_SEQ, 0, 0, 0x0002746E).pack_raw20(cf_body)
            more = handler.handle_packet(
                inspect_turbine_datagram(cf_raw, channel="zone", remote_addr=("127.0.0.1", 10548)),
                cf_raw,
                None,
                ("127.0.0.1", 10548),
            )
            assert isinstance(more, list)
            total_grotto_pkts += _verify_zone_pkts(more)
            cseq += 1
            self.assertLess(cseq, 30, "Grotto streaming should finish well within 30 batches")

        # 328 before the other-players social feed was stripped from the data (3 entries held only that).
        self.assertEqual(total_grotto_pkts, 325)
        self.assertTrue(zsession.zone_spawn_done)

        # 6. Simulate live client movement packet (`03 40 02 ... 27 2e`) in 3D The Grotto!
        move_body = bytes.fromhex("0340020000272e0000f63bb3f0a2678541b85826efa26785410102000000")
        move_raw = TurbineHeader(z_sid, len(move_body), ACTION_DATA, 2, 0, 0x0002746E).pack_raw20(
            move_body, xor_value=zsession.next_client_xor(2)
        )
        m_replies = handler.handle_packet(
            inspect_turbine_datagram(move_raw, channel="zone", remote_addr=("127.0.0.1", 10548)),
            move_raw,
            None,
            ("127.0.0.1", 10548),
        )
        self.assertEqual(zsession.world_move_packets, 1)
        self.assertTrue(zsession.stats_synced)
        assert isinstance(m_replies, list) and len(m_replies) == 2  # ConfirmSeq + live player stats sync packet!
        self.assertEqual(_verify_zone_pkts(m_replies), 1)

    @unittest.skipUnless(
        len(__import__("ddo_offline.wire_properties", fromlist=["x"]).PropertySchemaCache.get()) > 1000,
        "needs the full DDO property schema (import client_gamelogic.dat properties into the DB)",
    )
    def test_0x8083_inner_length_and_3d_head_appearance_splicing(self) -> None:
        from ddo_offline.ddo_world_flow import PendingZoneTransfer, build_enter_world_logon_packets
        from ddo_offline.turbine_protocol import TurbineSession
        from ddo_offline.wire_properties import (
            AppearanceKeyInfo,
            CreatedCharacterSpec,
            build_character_roster_34_payload,
        )

        # Build a real Dragonborn Sorcerer 0x34 blob with Dragonborn head/horn meshes & blue scales
        spec = CreatedCharacterSpec(
            name="Fatecraft",
            species_enum=0xA3,
            gender_enum=0x2000,
            entity_did=0x7002DFBA,
            class_did=0x7000000B,
            appearance_keys=[
                AppearanceKeyInfo(0.06, 0x20000DEF, 0x1000000B),  # Dragonborn HeadMesh!
                AppearanceKeyInfo(0.07, 0x20000DE9, 0x1000000E),  # Dragonborn Horns/BeardMesh!
            ],
            appearance_scalars=[
                (0x1000163E, "Color", bytes.fromhex("3b5694ff")),  # Blue dragon scales
                (0x1000163A, "Color", bytes.fromhex("08403cff")),  # Eye color
            ],
        )
        char_iid = bytes.fromhex("e114080000002a02")
        roster_blob = build_character_roster_34_payload(spec, char_iid=char_iid)

        s = TurbineSession(channel="world", endpoint=("127.0.0.1", 10547), session_id=1)
        s.seq_server = 23
        transfer = PendingZoneTransfer(
            handoff_token=bytes.fromhex("0102030405060708"),
            char_iid=char_iid,
            char_name="Fatecraft",
            entity_did=0x7002DFBA,
            gender_enum=0x2000,
            subscription="DDO_OFFLINE_SUB",
            roster_34_blob=roster_blob,
        )
        pkts = build_enter_world_logon_packets(s, transfer)
        pkt751 = pkts[1]
        ph = TurbineHeader.unpack_raw20(pkt751[:20])
        assert ph is not None
        pieces, _ = split_world_packet(ph.action, pkt751[20:])
        hdr8083, data8083 = pieces[1]
        self.assertEqual(hdr8083[6:8], b"\x80\x83")
        self.assertEqual(data8083[21], 0x73)
        inner_len = struct.unpack_from("<I", data8083, 22)[0]
        self.assertEqual(21 + 5 + inner_len + 11, len(data8083))
        self.assertEqual(struct.unpack_from("<I", data8083, 9)[0], 0x7002DFBA)
        # Verify Halfling HeadMesh (0x200002d7) was REPLACED by Dragonborn HeadMesh (0x20000def)!
        self.assertNotIn(struct.pack("<I", 0x200002D7), data8083)
        self.assertIn(struct.pack("<I", 0x20000DEF), data8083)
        self.assertIn(bytes.fromhex("3b5694ff"), data8083)

    def test_jeets_dialogue_10_steps_and_say_teleport(self) -> None:
        from ddo_offline.ddo_world_flow import (
            PendingZoneTransfer,
            build_jeets_dialogue_step_packets,
            parse_say_chat_message,
            resolve_zone_alias,
        )
        from ddo_offline.turbine_protocol import TurbineSession

        s = TurbineSession(channel="zone", endpoint=("127.0.0.1", 10548), session_id=2)
        s.seq_server = 2
        transfer = PendingZoneTransfer(
            handoff_token=b"\x01" * 8,
            char_iid=bytes.fromhex("e114080000002a02"),
            char_name="Fatecraft",
            entity_did=0x7002DFBA,
            gender_enum=0x2000,
            subscription="DDO_OFFLINE_SUB",
        )
        total = 0
        for step in range(11):
            pkts, done = build_jeets_dialogue_step_packets(s, transfer, step=step)
            self.assertGreater(len(pkts), 0, f"Expected packets for Jeets step {step}")
            self.assertEqual(done, step == 10)
            for pkt in pkts:
                ph = TurbineHeader.unpack_raw20(pkt[:20])
                assert ph is not None
                _, cd = split_world_packet(ph.action, pkt[20:])
                ec = turbine_header_checksum(
                    ph.session_id,
                    ph.data_length,
                    ph.action,
                    ph.sequence_number,
                    cd,
                    ph.ack_nr,
                    xor_value=s.next_server_xor(ph.sequence_number),
                )
                self.assertEqual(ph.checksum, ec)
                total += 1
        self.assertEqual(total, 22)

        # Verify Say chat parser (`!tp harbor`)
        msg = "!tp harbor"
        say_pkt = (
            bytes.fromhex("02400100f50080bd2100008e00a58318000000012baf0000000000109700")
            + bytes([len(msg)])
            + msg.encode("utf-16-le")
            + b"\x00\x00\x01\x00\x00\x00\x00\x00"
        )
        self.assertEqual(parse_say_chat_message(say_pkt), "!tp harbor")
        self.assertEqual(resolve_zone_alias("harbor"), "the_harbor")
        self.assertEqual(resolve_zone_alias("marketplace"), "the_marketplace")
        self.assertEqual(resolve_zone_alias("jorasco"), "house_jorasco_enclave")

    def test_multi_zone_loading_and_live_teleport(self) -> None:
        from ddo_offline.ddo_world_flow import PendingZoneTransfer, build_zone_stage_packets
        from ddo_offline.turbine_protocol import TurbineSession

        # Initial login into The Harbor should inject 4 `0x8084` player attachment packets after pkt[0]!
        s1 = TurbineSession(channel="zone", endpoint=("127.0.0.1", 10548), session_id=2)
        s1.seq_server = 2
        t_init = PendingZoneTransfer(
            handoff_token=b"\x02" * 8,
            char_iid=bytes.fromhex("e114080000002a02"),
            char_name="Fatecraft",
            entity_did=0x7002DFBA,
            gender_enum=0x2000,
            subscription="DDO_OFFLINE_SUB",
            zone_slug="the_harbor",
            initial_login=True,
        )
        pkts_init, done_init = build_zone_stage_packets(s1, t_init, stage=0)
        # 18 Harbor stage0 entries (one held only orphan fragments and is dropped) + 4 injected 0x8084 attachment pkts
        self.assertEqual(len(pkts_init), 21)
        self.assertFalse(done_init)

        # Teleport into The Harbor (`initial_login=False`) should NOT re-inject `0x8084`
        s2 = TurbineSession(channel="zone", endpoint=("127.0.0.1", 10548), session_id=3)
        s2.seq_server = 2
        t_tp = PendingZoneTransfer(
            handoff_token=b"\x03" * 8,
            char_iid=bytes.fromhex("e114080000002a02"),
            char_name="Fatecraft",
            entity_did=0x7002DFBA,
            gender_enum=0x2000,
            subscription="DDO_OFFLINE_SUB",
            zone_slug="the_harbor",
            initial_login=False,
        )
        pkts_tp, _ = build_zone_stage_packets(s2, t_tp, stage=0)
        self.assertEqual(len(pkts_tp), 17)  # one Marketplace entry held only orphan fragments

        # Handler teleport queueing
        h = TurbineHandshakeHandler(start_zone="the_grotto", quiet=True)
        res = h.request_zone_teleport("the_marketplace")
        self.assertEqual(res["target_zone"], "the_marketplace")
        self.assertEqual(h.start_zone, "the_marketplace")
        self.assertEqual(h.pending_teleport_slug, "the_marketplace")

    def test_0x36_charselect_embeds_saved_characters_with_0x7f6a(self) -> None:
        import tempfile
        from pathlib import Path
        from ddo_offline.ddo_login_flow import (
            build_ddo_phase3_charselect,
            save_roster_character,
        )
        from ddo_offline.turbine_protocol import TurbineSession
        from ddo_offline.wire_properties import (
            CreatedCharacterSpec,
            build_character_roster_34_payload,
        )

        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "test_roster.db"
            spec = CreatedCharacterSpec(
                name="Fatecraft",
                species_enum=0xA3,
                gender_enum=0x2000,
                entity_did=0x7002DFBA,
                class_did=0x7000000B,
            )
            char_iid = bytes.fromhex("e114080000002a02")
            blob = build_character_roster_34_payload(spec, char_iid=char_iid)
            save_roster_character("DDO_OFFLINE_SUB", char_iid, spec, blob, db_path=db_path)

            s = TurbineSession(
                channel="world",
                endpoint=("127.0.0.1", 10547),
                session_id=1,
                subscription="DDO_OFFLINE_SUB",
            )
            s.seq_server = 8
            pkts = build_ddo_phase3_charselect(s, db_path=db_path)
            # Reconstruct the 0x36 payload from the final multi-frag/single-frag packet(s)
            all_bytes = b"".join(pkts)
            self.assertIn(b"\x01\x00\x00\x00" + blob[1:20], all_bytes)
            self.assertIn(b"\x7f\x6a" + char_iid, all_bytes)


if __name__ == "__main__":
    unittest.main()

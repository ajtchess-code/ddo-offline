"""Tests for Turbine v2 checksums, live-verified ISAAC generator, handshake, and login sequence."""

from __future__ import annotations

import struct
import unittest

from ddo_offline.turbine_protocol import (
    ACTION_ACK,
    ACTION_CONFIRM_SEQ,
    ACTION_DATA,
    ACTION_SYN,
    ACTION_SYNACK,
    IsaacGenerator,
    TurbineHandshakeHandler,
    TurbineHeader,
    parse_ack_payload,
    turbine_data_checksum,
    turbine_header_checksum,
)
from ddo_offline.udp_server import inspect_turbine_datagram

LIVE_WORLD_SYN_HEX = (
    "0000000000c0000100000000000062c021f8000000003f3036313030345f6e65747665723a393037"
    "313b206469647665723a35463146313231322d363833412d344241452d393731412d383136364639"
    "4633343938327c0000000300000004000000bb3c0f6b0f440044004f005f004f00460046004c0049"
    "004e0045005f005300550042004d0000004c524552504c553947526b784a546b553662325a6d6247"
    "6c755a56396f5a584a764f6a646c4f4463775a4452684f4449774d6a6c6d5a474d304d6a6b355a54"
    "5a6a4f545a6b4e54566b596d4e68"
)
LIVE_CHAT_SYN_HEX = (
    "0000000000930001000000000000d1ac726600000000123036313030345f636861745f66655f325f"
    "337c0000000200004004000000bb3c0f6b0f440044004f005f004f00460046004c0049004e004500"
    "5f005300550042004d0000004c524552504c553947526b784a546b553662325a6d62476c755a5639"
    "6f5a584a764f6a646c4f4463775a4452684f4449774d6a6c6d5a474d304d6a6b355a545a6a4f545a"
    "6b4e54566b596d4e68"
)
# Exact live DDO post-ACK packets (seed = 0x9AF7CFD2)
LIVE_CHAT_SEQ2_HEX = "0002000e0800100200000002d3fe95740001e58e000000010000000200000000dcff"
LIVE_CHAT_SEQ3_HEX = "0002001403001002000000031ccbd4370008e58e00000001000000024008a61b44ffe45100000c09"


class TestTurbineProtocol(unittest.TestCase):
    def test_live_capture_checksums_match(self) -> None:
        for raw_hex in (LIVE_WORLD_SYN_HEX, LIVE_CHAT_SYN_HEX):
            raw = bytes.fromhex(raw_hex)
            hdr = TurbineHeader.unpack_unencrypted(raw)
            self.assertIsNotNone(hdr)
            assert hdr is not None
            self.assertEqual(hdr.action, ACTION_SYN)
            payload = raw[22:]
            got = turbine_header_checksum(
                session_id=hdr.session_id,
                data_length=hdr.data_length,
                action=hdr.action,
                sequence_number=hdr.sequence_number,
                data_checksum=turbine_data_checksum(payload),
                ack_nr=hdr.ack_nr,
            )
            self.assertEqual(got, hdr.checksum)

    def test_live_ddo_isaac_checksums_match(self) -> None:
        gen = IsaacGenerator(0x9AF7CFD2)
        self.assertEqual(gen.xor_for_sequence(2), 0xCC042EF4)
        self.assertEqual(gen.xor_for_sequence(3), 0xDBD3FBCB)

        for raw_hex in (LIVE_CHAT_SEQ2_HEX, LIVE_CHAT_SEQ3_HEX):
            raw = bytes.fromhex(raw_hex)
            hdr = TurbineHeader.unpack_raw20(raw[:20])
            assert hdr is not None
            body = raw[20:]
            got = turbine_header_checksum(
                session_id=hdr.session_id,
                data_length=hdr.data_length,
                action=hdr.action,
                sequence_number=hdr.sequence_number,
                data_checksum=turbine_data_checksum(body),
                ack_nr=hdr.ack_nr,
                xor_value=gen.xor_for_sequence(hdr.sequence_number),
            )
            self.assertEqual(got, hdr.checksum)

    def test_syn_synack_ack_and_login_sequence(self) -> None:
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmpdir:
            empty_db = Path(tmpdir) / "empty.db"
            with patch("ddo_offline.ddo_login_flow.DEFAULT_DB_PATH", empty_db):
                self._run_syn_synack_ack_and_login_sequence()

    def _run_syn_synack_ack_and_login_sequence(self) -> None:
        handler = TurbineHandshakeHandler(server_id=0x00F1, quiet=True)
        syn_raw = bytes.fromhex(LIVE_WORLD_SYN_HEX)
        rec = inspect_turbine_datagram(syn_raw, channel="world", remote_addr=("127.0.0.1", 10547))

        synack_raw = handler.handle_packet(rec, syn_raw, None, ("127.0.0.1", 10547))
        self.assertIsInstance(synack_raw, bytes)
        assert isinstance(synack_raw, bytes)
        self.assertEqual(len(synack_raw), 66)

        synack_hdr = TurbineHeader.unpack_unencrypted(synack_raw)
        assert synack_hdr is not None
        self.assertEqual(synack_hdr.session_id, 0x00F1)
        self.assertEqual(synack_hdr.action, ACTION_SYNACK)

        synack_body = synack_raw[22:]
        startup_key = struct.unpack_from("<Q", synack_body, 8)[0]
        assigned_sid = struct.unpack_from(">H", synack_body, 18)[0]
        self.assertEqual(assigned_sid, 1)

        ack_body = struct.pack("<Q", startup_key)[::-1] + (b"\xAA" * 16) + struct.pack(">I", 0x12345678)
        parsed = parse_ack_payload(ack_body)
        assert parsed is not None
        self.assertEqual(parsed[0], startup_key)

        ack_hdr = TurbineHeader(
            session_id=assigned_sid,
            data_length=len(ack_body),
            action=ACTION_ACK,
            sequence_number=0,
            checksum=0,
            ack_nr=0x0001E58E,
        )
        ack_raw = ack_hdr.pack_unencrypted(ack_body)
        ack_rec = inspect_turbine_datagram(ack_raw, channel="world", remote_addr=("127.0.0.1", 10547))
        replies = handler.handle_packet(ack_rec, ack_raw, None, ("127.0.0.1", 10547))

        session = handler.sessions_by_id[("world", assigned_sid)]
        self.assertTrue(session.setup_complete)
        self.assertIsInstance(replies, list)
        assert isinstance(replies, list)
        # 1 ConfirmSequence + 5 DDO 2026 Phase 1 login packets (seq 2..6)
        self.assertEqual(len(replies), 6)
        self.assertEqual(session.login_stage, 1)

        first_hdr = TurbineHeader.unpack_raw20(replies[0][:20])
        assert first_hdr is not None
        self.assertEqual(first_hdr.action, ACTION_CONFIRM_SEQ)

        second_hdr = TurbineHeader.unpack_raw20(replies[1][:20])
        assert second_hdr is not None
        # seq=2 sets 0x01000000 ServerTime double (matching live DDO 2026 #00024)
        self.assertEqual(second_hdr.action, bytes([0x01, 0x00, 0x00, 0x06]))
        self.assertEqual(second_hdr.sequence_number, 2)

        third_hdr = TurbineHeader.unpack_raw20(replies[2][:20])
        assert third_hdr is not None
        self.assertEqual(third_hdr.action, ACTION_DATA)
        self.assertEqual(third_hdr.sequence_number, 3)
        self.assertEqual(len(session.sent_packets), 5)

        # Simulate client finishing DAT burst (seq=7) -> server sends Phase 2 (seq=7: 0x17 Ready Ping)
        c_dat_hdr = TurbineHeader(assigned_sid, 4, ACTION_DATA, 7, 0, 0x00027344)
        c_dat_raw = c_dat_hdr.pack_raw20(b"\x01\x00\x03\x04", xor_value=session.next_client_xor(7))
        c_dat_rec = inspect_turbine_datagram(c_dat_raw, channel="world", remote_addr=("127.0.0.1", 10547))
        p2_replies = handler.handle_packet(c_dat_rec, c_dat_raw, None, ("127.0.0.1", 10547))
        self.assertEqual(session.login_stage, 2)
        assert isinstance(p2_replies, list) and len(p2_replies) == 2

        # Simulate client echoing 0x17 Ready Ping -> server sends Phase 3 (12 packets: 81 07 + 36 CharSelect!)
        c_17_body = bytes.fromhex("01000304000000000006170100")
        c_17_hdr = TurbineHeader(assigned_sid, len(c_17_body), ACTION_DATA, 8, 0, 0x00027344)
        c_17_raw = c_17_hdr.pack_raw20(c_17_body, xor_value=session.next_client_xor(8))
        c_17_rec = inspect_turbine_datagram(c_17_raw, channel="world", remote_addr=("127.0.0.1", 10547))
        p3_replies = handler.handle_packet(c_17_rec, c_17_raw, None, ("127.0.0.1", 10547))
        self.assertEqual(session.login_stage, 3)
        # One packet per `81 07` WorldConfig fragment (the last one also carries 37 + 36), plus an optional
        # batched ConfirmSeq. The Store-URL patch shortens the blob, so the count is computed, not hard-coded.
        from ddo_offline.ddo_login_flow import DEFAULT_DATA_DIR, patch_world_config_store_url

        cfg_blob = patch_world_config_store_url((DEFAULT_DATA_DIR / "world_config_8107.bin").read_bytes())
        n_frags = -(-len(cfg_blob) // 436)
        assert isinstance(p3_replies, list) and len(p3_replies) in (n_frags, n_frags + 1)

        # Verify diagnostic clean-room probe profiles also pack cleanly
        from ddo_offline.turbine_protocol import TurbineSession, build_turbine_login_sequence

        for prof, expected_len in [("probe-6d", 1), ("probe-blobseq", 7), ("lotro-raw", 7)]:
            s = TurbineSession(channel="world", endpoint=("127.0.0.1", 10547), session_id=9)
            s.seq_server = 2
            pkts = build_turbine_login_sequence(s, profile=prof)
            self.assertEqual(len(pkts), expected_len)


if __name__ == "__main__":
    unittest.main()

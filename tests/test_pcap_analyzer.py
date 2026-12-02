"""Tests for the offline Turbine v2 .pcap / .pcapng / .jsonl packet analyzer."""

from __future__ import annotations

import struct
import tempfile
import unittest
from pathlib import Path

from ddo_offline.pcap_analyzer import analyze_capture, iter_pcap_udp
from ddo_offline.rules_db import OfflineRulesDB
from ddo_offline.turbine_protocol import (
    ACTION_SYN,
    ACTION_SYNACK,
    TurbineHeader,
    TurbineSession,
    build_data_object,
    build_synack_payload,
)


def _wrap_eth_ipv4_udp(src_ip: bytes, src_port: int, dst_ip: bytes, dst_port: int, payload: bytes) -> bytes:
    eth = b"\xaa" * 6 + b"\xbb" * 6 + b"\x08\x00"
    udp_len = 8 + len(payload)
    udp = struct.pack(">HHHH", src_port, dst_port, udp_len, 0) + payload
    ip_total = 20 + len(udp)
    ip = struct.pack(">BBHHHBBH4s4s", 0x45, 0, ip_total, 1, 0, 64, 17, 0, src_ip, dst_ip)
    return eth + ip + udp


def _build_classic_pcap(frames: list[bytes]) -> bytes:
    out = bytearray(struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1))
    for i, fr in enumerate(frames):
        out += struct.pack("<IIII", 1700000000 + i, 0, len(fr), len(fr))
        out += fr
    return bytes(out)


def _build_pcapng(frames: list[bytes]) -> bytes:
    def _block(btype: int, body: bytes) -> bytes:
        pad = (-len(body)) & 3
        blen = 12 + len(body) + pad
        return struct.pack("<II", btype, blen) + body + (b"\x00" * pad) + struct.pack("<I", blen)

    shb = _block(0x0A0D0D0A, struct.pack("<IHHiQ", 0x1A2B3C4D, 1, 0, 0, 0xFFFFFFFFFFFFFFFF))
    idb = _block(0x00000001, struct.pack("<HHI", 1, 0, 65535))
    epbs = b"".join(
        _block(0x00000006, struct.pack("<5I", 0, 0, i * 1000, len(fr), len(fr)) + fr)
        for i, fr in enumerate(frames)
    )
    return shb + idb + epbs


class PcapAnalyzerTests(unittest.TestCase):
    def _sample_turbine_frames(self) -> list[bytes]:
        cli_ip = bytes([192, 168, 1, 10])
        srv_ip = bytes([10, 0, 0, 5])
        # 1. SYN
        ver = b"061004_netver:9071; didver:5F1F1212-683A-4BAE-971A-8166F9F34982"
        syn_body = bytes([len(ver)]) + ver + b"\x00" * 16
        syn_raw = TurbineHeader(0, len(syn_body), ACTION_SYN, 0, 0, 0).pack_unencrypted(syn_body)
        # 2. SYNACK
        synack_body = build_synack_payload(0x1122334455667788, 1, 0x97196156, 0x9AF7CFD2)
        synack_raw = TurbineHeader(0x00F1, len(synack_body), ACTION_SYNACK, 0, 0, 0xFFDCE58E).pack_unencrypted(
            synack_body
        )
        # 3. Server DataObject seq=2 with ServerTime + Account_IPAddr (0x0919)
        sess = TurbineSession(channel="world", endpoint=("192.168.1.10", 54321), session_id=1)
        sess.seq_server = 2
        ip_utf16 = "127.0.0.1".encode("utf-16-le")
        obj_data = b"\x00\x09\x19\x01" + bytes([9]) + ip_utf16 + b"\x01\x00\x00\x00\x00"
        s2c_raw = sess.pack_multi_data([build_data_object(b"\x81\x49", obj_data)], include_server_time=True)

        return [
            _wrap_eth_ipv4_udp(cli_ip, 54321, srv_ip, 9000, syn_raw),
            _wrap_eth_ipv4_udp(srv_ip, 9000, cli_ip, 54321, synack_raw),
            _wrap_eth_ipv4_udp(srv_ip, 9000, cli_ip, 54321, s2c_raw),
        ]

    def test_classic_pcap_and_pcapng_analysis(self) -> None:
        frames = self._sample_turbine_frames()
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "props.db"
            with OfflineRulesDB(db_path) as db:
                db.bulk_upsert_properties({0x0919: "Account_IPAddr"})

            pcap_path = Path(tmp) / "test.pcap"
            pcap_path.write_bytes(_build_classic_pcap(frames))
            self.assertEqual(len(list(iter_pcap_udp(pcap_path))), 3)

            pcapng_path = Path(tmp) / "test.pcapng"
            pcapng_path.write_bytes(_build_pcapng(frames))
            self.assertEqual(len(list(iter_pcap_udp(pcapng_path))), 3)

            for cap in (pcap_path, pcapng_path):
                report = analyze_capture(cap, db_path=db_path, include_packets=True)
                self.assertEqual(report["stats"]["syn"], 1)
                self.assertEqual(report["stats"]["synack"], 1)
                self.assertEqual(report["stats"]["fragments"], 1)
                self.assertEqual(len(report["opcodes"]), 1)
                op = report["opcodes"][0]
                self.assertEqual(op["ident_hex"], "8149")
                self.assertIn("127.0.0.1", op["sample_strings"])
                self.assertIn("0x0919:Account_IPAddr", op["property_hints"])


if __name__ == "__main__":
    unittest.main()

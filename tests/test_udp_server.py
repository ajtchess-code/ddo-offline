"""Tests for LocalUDPServer packet capture, Turbine v2 header dissection, and handler dispatch."""

from __future__ import annotations

import json
import socket
import struct
import tempfile
import time
import unittest
from pathlib import Path

from ddo_offline.config import OfflineConfig
from ddo_offline.udp_server import (
    FLAG_CONNECT_REQUEST,
    LocalUDPServer,
    inspect_turbine_datagram,
)


def _build_connect_request_packet() -> bytes:
    ver = b"061004_netver:9071; didver:5F1F1212-683A-4BAE-971A-8166F9F34982"
    sub = "DDO_OFFLINE_SUB".encode("utf-16le")
    ticket = b"DDO-TEST-TICKET"
    auth_body = (
        struct.pack("<III", 3, 4, 0x6B0F3CBB)
        + bytes([len("DDO_OFFLINE_SUB")])
        + sub
        + struct.pack("<I", len(ticket) + 1)
        + bytes([len(ticket)])
        + ticket
    )
    payload = bytes([len(ver)]) + ver + struct.pack("<I", len(auth_body)) + auth_body
    header = struct.pack(">IHHIHII", 0, len(payload), FLAG_CONNECT_REQUEST, 0, 0, 0x62C021F8, 0)
    return header + payload


class TestLocalUDPServer(unittest.TestCase):
    def test_dissect_connect_request(self) -> None:
        raw = _build_connect_request_packet()
        rec = inspect_turbine_datagram(raw, channel="world", remote_addr=("127.0.0.1", 10547))
        self.assertEqual(rec.flags, "0x0001")
        self.assertEqual(rec.client_cookie, "0x62C021F8")
        self.assertIsNotNone(rec.connect_request)
        assert rec.connect_request is not None
        self.assertEqual(rec.connect_request["subscription"], "DDO_OFFLINE_SUB")
        self.assertEqual(rec.connect_request["gls_ticket"], "DDO-TEST-TICKET")
        self.assertIn("netver:9071", rec.connect_request["version_string"])

    def test_capture_and_reply_handler(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = OfflineConfig(world_udp_port=0, chat_udp_port=0)
            srv = LocalUDPServer(cfg, capture_dir=Path(tmp), quiet=True)
            srv.register_handler(lambda rec, raw, sock, addr: b"ACK:" + raw[:4])
            srv.start(background=True)
            try:
                client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                client.settimeout(2.0)
                try:
                    pkt = _build_connect_request_packet()
                    client.sendto(pkt, ("127.0.0.1", srv.world_port))
                    reply, _ = client.recvfrom(1024)
                    self.assertEqual(reply, b"ACK:" + pkt[:4])

                    client.sendto(b"CHAT_PING", ("127.0.0.1", srv.chat_port))
                    client.recvfrom(1024)
                finally:
                    client.close()

                time.sleep(0.15)
                lines = srv.capture_file.read_text(encoding="utf-8").strip().splitlines()
                self.assertGreaterEqual(len(lines), 4)
                first = json.loads(lines[0])
                self.assertEqual(first["channel"], "world")
                self.assertEqual(first["flags"], "0x0001")
                self.assertEqual(first["client_cookie"], "0x62C021F8")
                self.assertEqual(first["connect_request"]["subscription"], "DDO_OFFLINE_SUB")
            finally:
                srv.stop()


if __name__ == "__main__":
    unittest.main()

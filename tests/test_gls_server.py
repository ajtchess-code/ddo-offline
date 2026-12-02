"""Tests for LocalGLSServer HTTP/SOAP endpoints."""

from __future__ import annotations

import json
import unittest
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

from ddo_offline.config import OfflineConfig
from ddo_offline.gls_server import LocalGLSServer


class TestLocalGLSServer(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = OfflineConfig(gls_http_port=0, world_udp_port=9000, chat_udp_port=2900)
        self.server = LocalGLSServer(self.cfg, quiet=True)
        self.server.start(background=True)
        self.base_url = f"http://{self.cfg.bind_host}:{self.server.port}"

    def tearDown(self) -> None:
        self.server.stop()

    def test_health_and_world_status(self) -> None:
        with urllib.request.urlopen(f"{self.base_url}/health") as resp:
            data = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(data["status"], "ok")
            self.assertEqual(data["world"], self.cfg.world_name)

        with urllib.request.urlopen(f"{self.base_url}/status/world") as resp:
            xml_root = ET.fromstring(resp.read())
            self.assertEqual(xml_root.findtext("name"), self.cfg.world_name)
            self.assertIn("127.0.0.1:9000", xml_root.findtext("loginservers") or "")

    def test_soap_get_datacenters_and_login(self) -> None:
        dc_req = urllib.request.Request(
            f"{self.base_url}/GLS.DataCenterServer/Service.asmx",
            data=b"<soap:Envelope xmlns:soap='http://schemas.xmlsoap.org/soap/envelope/'/>",
            headers={
                "Content-Type": "text/xml; charset=utf-8",
                "SOAPAction": '"http://www.turbine.com/SE/GLS/GetDatacenters"',
            },
            method="POST",
        )
        with urllib.request.urlopen(dc_req) as resp:
            body = resp.read().decode("utf-8")
            self.assertIn(self.cfg.world_name, body)
            self.assertIn("127.0.0.1:9000", body)

        login_xml = b"""<?xml version="1.0" encoding="utf-8"?>
        <soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">
          <soap:Body>
            <LoginAccount xmlns="http://www.turbine.com/SE/GLS">
              <username>elminster</username>
              <password>local</password>
            </LoginAccount>
          </soap:Body>
        </soap:Envelope>"""
        login_req = urllib.request.Request(
            f"{self.base_url}/gls.authserver/service.asmx",
            data=login_xml,
            headers={
                "Content-Type": "text/xml; charset=utf-8",
                "SOAPAction": '"http://www.turbine.com/SE/GLS/LoginAccount"',
            },
            method="POST",
        )
        with urllib.request.urlopen(login_req) as resp:
            body = resp.read().decode("utf-8")
            self.assertIn("<AccountName>elminster</AccountName>", body)
            self.assertIn("<Ticket>", body)
            self.assertEqual(len(self.server.issued_tickets), 1)


if __name__ == "__main__":
    unittest.main()


class _EchoRouter:
    def handle_get(self, raw_path):
        return 200, "application/json", json.dumps({"ok": True, "path": raw_path})

    def handle_post(self, raw_path, body):
        return 200, "application/json", json.dumps({"ok": True, "posted": True})


class TestCrossSiteProtection(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = OfflineConfig(gls_http_port=0)
        self.server = LocalGLSServer(self.cfg, quiet=True, web_router=_EchoRouter())
        self.server.start(background=True)
        self.base_url = f"http://127.0.0.1:{self.server.port}"

    def tearDown(self) -> None:
        self.server.stop()

    def _status(self, method: str, path: str, headers: dict) -> tuple[int, dict]:
        req = urllib.request.Request(
            self.base_url + path, data=b"{}" if method == "POST" else None, headers=headers, method=method
        )
        try:
            with urllib.request.urlopen(req) as resp:
                return resp.status, dict(resp.headers)
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers)

    def test_other_websites_are_blocked(self) -> None:
        evil = {"Origin": "https://evil.example", "Content-Type": "text/plain"}
        self.assertEqual(self._status("POST", "/api/characters/1/delete", evil)[0], 403)
        self.assertEqual(self._status("GET", "/api/characters", evil)[0], 403)

    def test_dns_rebinding_host_is_blocked(self) -> None:
        self.assertEqual(self._status("GET", "/api/characters", {"Host": "attacker.example"})[0], 403)

    def test_local_pages_and_tools_still_work(self) -> None:
        same = {"Origin": self.base_url, "Content-Type": "application/json"}
        self.assertEqual(self._status("POST", "/api/store/buy", same)[0], 200)
        self.assertEqual(self._status("GET", "/api/characters", {})[0], 200)  # curl / launcher (no Origin)

    def test_no_wildcard_cors(self) -> None:
        _, hdrs = self._status("GET", "/api/characters", {})
        self.assertNotIn("Access-Control-Allow-Origin", hdrs)

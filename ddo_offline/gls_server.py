"""Local HTTP/SOAP Global Login Server (GLS) mock for Dungeons & Dragons Online.

Emulates the Turbine/SSG GLS endpoints locally on 127.0.0.1:
- POST /GLS.DataCenterServer/Service.asmx  (GetDatacenters)
- POST /gls.authserver/service.asmx        (LoginAccount)
- GET  /status/world                       (World status XML)
- GET  /launcher/ddo/dndlauncher.server.config.xml
- GET  /health
"""

from __future__ import annotations

import base64
import datetime
import json
import secrets
import threading
import time
import xml.etree.ElementTree as ET
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional
from xml.sax.saxutils import escape

from .config import OfflineConfig

SOAP_ENV_NS = "http://schemas.xmlsoap.org/soap/envelope/"
TURBINE_GLS_NS = "http://www.turbine.com/SE/GLS"


def generate_offline_ticket(account: str) -> str:
    """Generate a base64-encoded offline GLS ticket token."""
    raw = f"DDO-OFFLINE:{account}:{secrets.token_hex(16)}".encode("utf-8")
    return base64.b64encode(raw).decode("ascii")


def build_datacenters_response(cfg: OfflineConfig) -> str:
    base_url = f"http://{cfg.bind_host}:{cfg.gls_http_port}"
    world = escape(cfg.world_name)
    chat = f"{cfg.bind_host}:{cfg.chat_udp_port}"
    return f"""<?xml version="1.0" encoding="utf-8"?>
<soap:Envelope xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
               xmlns:xsd="http://www.w3.org/2001/XMLSchema"
               xmlns:soap="{SOAP_ENV_NS}">
  <soap:Body>
    <GetDatacentersResponse xmlns="{TURBINE_GLS_NS}">
      <GetDatacentersResult>
        <Datacenter>
          <Name>DDO</Name>
          <Worlds>
            <World>
              <Name>{world}</Name>
              <LoginServerUrl>{cfg.bind_host}:{cfg.world_udp_port}</LoginServerUrl>
              <ChatServerUrl>{chat}</ChatServerUrl>
              <StatusServerUrl>{base_url}/status/world</StatusServerUrl>
              <Order>0</Order>
              <Language>English</Language>
            </World>
          </Worlds>
          <AuthServer>{base_url}/gls.authserver/service.asmx</AuthServer>
          <PatchServer>{cfg.bind_host}:{cfg.gls_http_port}</PatchServer>
          <LauncherConfigurationServer>{base_url}/launcher/ddo/dndlauncher.server.config.xml</LauncherConfigurationServer>
        </Datacenter>
      </GetDatacentersResult>
    </GetDatacentersResponse>
  </soap:Body>
</soap:Envelope>
"""


def build_login_account_response(cfg: OfflineConfig, username: str, ticket: str) -> str:
    acct = escape(username or cfg.account_name)
    sub_name = escape(cfg.subscription_name)
    exp = (
        datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=24)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    return f"""<?xml version="1.0" encoding="utf-8"?>
<soap:Envelope xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
               xmlns:xsd="http://www.w3.org/2001/XMLSchema"
               xmlns:soap="{SOAP_ENV_NS}">
  <soap:Body>
    <LoginAccountResponse xmlns="{TURBINE_GLS_NS}">
      <LoginAccountResult>
        <Ticket>{escape(ticket)}</Ticket>
        <TicketExpiration>{exp}</TicketExpiration>
        <Subscriptions>
          <GameSubscription>
            <Game>DDO</Game>
            <Name>{sub_name}</Name>
            <Description>DDO Offline Local Subscription</Description>
            <Status>Active</Status>
            <ProductTokens>
              <string>DDO</string>
              <string>OFFLINE</string>
            </ProductTokens>
          </GameSubscription>
        </Subscriptions>
        <AccountName>{acct}</AccountName>
      </LoginAccountResult>
    </LoginAccountResponse>
  </soap:Body>
</soap:Envelope>
"""


def build_world_status_xml(cfg: OfflineConfig) -> str:
    world = escape(cfg.world_name)
    login_host = f"{cfg.bind_host}:{cfg.world_udp_port}"
    return f"""<?xml version="1.0" encoding="utf-8"?>
<Status>
  <name>{world}</name>
  <allow_billing_role>StormreachStandard,TurbineEmployee</allow_billing_role>
  <allow_admin_role>TurbineEmployee</allow_admin_role>
  <loginservers>{login_host};</loginservers>
  <queueurls></queueurls>
  <nowservingqueuenumber>0</nowservingqueuenumber>
  <world_full>0</world_full>
</Status>
"""


def build_launcher_config_xml(cfg: OfflineConfig) -> str:
    return f"""<?xml version="1.0" encoding="utf-8"?>
<configuration>
  <appSettings>
    <add key="GameClient.WIN32.Filename" value="dndclient.exe" />
    <add key="GameClient.WIN64.Filename" value="x64\\dndclient64.exe" />
    <add key="GameClient.WIN32.ArgTemplate" value="-a {{SUBSCRIPTION}} -h {{LOGIN}} --glsticketdirect {{GLS}} --chatserver {{CHAT}} --rodat on --language {{LANG}} --gametype DDO" />
    <add key="GameClient.WIN64.ArgTemplate" value="-a {{SUBSCRIPTION}} -h {{LOGIN}} --glsticketdirect {{GLS}} --chatserver {{CHAT}} --rodat on --language {{LANG}} --gametype DDO" />
    <add key="Offline.WorldName" value="{escape(cfg.world_name)}" />
    <add key="Offline.LoginServer" value="{cfg.bind_host}:{cfg.world_udp_port}" />
    <add key="Offline.ChatServer" value="{cfg.bind_host}:{cfg.chat_udp_port}" />
  </appSettings>
</configuration>
"""


def _extract_xml_text(body: bytes, local_tag: str) -> str:
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return ""
    for elem in root.iter():
        tag = elem.tag.split("}", 1)[-1]
        if tag.lower() == local_tag.lower() and elem.text:
            return elem.text.strip()
    return ""


class LocalGLSServer:
    """Embedded local HTTP/SOAP server mimicking Turbine GLS."""

    def __init__(self, config: OfflineConfig, quiet: bool = False, web_router=None) -> None:
        self.config = config
        self.quiet = quiet
        self.web_router = web_router
        self.issued_tickets: dict[str, str] = {}
        self._ticket_times: dict[str, float] = {}
        self._ticket_lock = threading.Lock()
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    @property
    def port(self) -> int:
        if self._httpd is not None:
            return int(self._httpd.server_address[1])
        return self.config.gls_http_port

    def _make_handler(self):
        parent = self

        class GLSHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args) -> None:
                if not parent.quiet:
                    print(f"[GLS] {self.address_string()} - {fmt % args}")

            def _send(self, code: int, content_type: str, payload: str | bytes) -> None:
                data = payload.encode("utf-8") if isinstance(payload, str) else payload
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("X-Content-Type-Options", "nosniff")
                if content_type.startswith(("image/", "font/")):
                    self.send_header("Cache-Control", "public, max-age=86400")
                else:
                    self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)

            def do_OPTIONS(self) -> None:
                # No CORS: other websites must not be able to call the local API from the browser.
                self.send_response(HTTPStatus.NO_CONTENT)
                self.end_headers()

            def _is_local_browser_request(self) -> bool:
                """Reject cross-site browser requests and DNS-rebinding to `/api/*`.

                Non-browser callers (the DDO client, launcher, curl) send no `Origin`; a browser page
                served by this server sends its own origin. Anything else is another website.
                """
                port = parent.port
                local_hosts = {"127.0.0.1", "localhost", "[::1]", str(parent.config.bind_host)}
                host_hdr = (self.headers.get("Host") or "").strip().lower()
                if host_hdr:
                    hname = host_hdr.rsplit(":", 1)[0] if not host_hdr.endswith("]") else host_hdr
                    if hname not in local_hosts:
                        return False
                origin = (self.headers.get("Origin") or "").strip().lower()
                if not origin:
                    return True
                return origin in {f"http://{h}:{port}" for h in local_hosts} | (
                    {f"http://{h}" for h in local_hosts} if port == 80 else set()
                )

            def _reject_cross_site(self) -> None:
                self._send(
                    HTTPStatus.FORBIDDEN,
                    "application/json",
                    json.dumps({"error": "Cross-site request blocked"}),
                )

            def do_GET(self) -> None:
                path = self.path.split("?", 1)[0].lower()
                if path == "/health":
                    body = json.dumps(
                        {
                            "status": "ok",
                            "world": parent.config.world_name,
                            "world_udp": f"{parent.config.bind_host}:{parent.config.world_udp_port}",
                            "chat_udp": f"{parent.config.bind_host}:{parent.config.chat_udp_port}",
                            "tickets_issued": len(parent.issued_tickets),
                        }
                    )
                    self._send(HTTPStatus.OK, "application/json", body)
                elif path == "/status/world":
                    self._send(
                        HTTPStatus.OK,
                        "text/xml; charset=utf-8",
                        build_world_status_xml(parent.config),
                    )
                elif path.endswith("dndlauncher.server.config.xml"):
                    self._send(
                        HTTPStatus.OK,
                        "text/xml; charset=utf-8",
                        build_launcher_config_xml(parent.config),
                    )
                elif parent.web_router is not None:
                    if path.startswith("/api/") and not self._is_local_browser_request():
                        self._reject_cross_site()
                        return
                    res = parent.web_router.handle_get(self.path)
                    if res is not None:
                        code, ctype, payload = res
                        self._send(code, ctype, payload)
                    else:
                        self._send(
                            HTTPStatus.NOT_FOUND,
                            "text/plain; charset=utf-8",
                            f"Unknown GLS path: {self.path}",
                        )
                else:
                    self._send(
                        HTTPStatus.NOT_FOUND,
                        "text/plain; charset=utf-8",
                        f"Unknown GLS path: {self.path}",
                    )

            def do_POST(self) -> None:
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    length = -1
                if length < 0 or length > 16 * 1024 * 1024:
                    self._send(HTTPStatus.BAD_REQUEST, "text/plain; charset=utf-8", "Bad Content-Length")
                    return
                body = self.rfile.read(length) if length > 0 else b""
                soap_action = (self.headers.get("SOAPAction") or "").strip('"').lower()
                path = self.path.split("?", 1)[0].lower()

                if path.startswith("/api/") and not self._is_local_browser_request():
                    self._reject_cross_site()
                    return

                if parent.web_router is not None and (path.startswith("/api/") or path.startswith("/store")):
                    res = parent.web_router.handle_post(self.path, body)
                    if res is not None:
                        code, ctype, payload = res
                        self._send(code, ctype, payload)
                        return

                if "getdatacenters" in soap_action or "datacenterserver" in path:
                    self._send(
                        HTTPStatus.OK,
                        "text/xml; charset=utf-8",
                        build_datacenters_response(parent.config),
                    )
                    return

                if "loginaccount" in soap_action or "authserver" in path:
                    username = _extract_xml_text(body, "username") or parent.config.account_name
                    ticket = generate_offline_ticket(username)
                    now_t = time.time()
                    with parent._ticket_lock:
                        for old_t, ts in list(parent._ticket_times.items()):
                            if (now_t - ts) > 3600.0:
                                parent._ticket_times.pop(old_t, None)
                                parent.issued_tickets.pop(old_t, None)
                        while len(parent.issued_tickets) >= 512:
                            evict = next(iter(parent.issued_tickets))
                            parent.issued_tickets.pop(evict, None)
                            parent._ticket_times.pop(evict, None)
                        parent.issued_tickets[ticket] = username
                        parent._ticket_times[ticket] = now_t
                    self._send(
                        HTTPStatus.OK,
                        "text/xml; charset=utf-8",
                        build_login_account_response(parent.config, username, ticket),
                    )
                    return

                self._send(
                    HTTPStatus.BAD_REQUEST,
                    "text/xml; charset=utf-8",
                    "<Fault>Unsupported SOAPAction</Fault>",
                )

        return GLSHandler

    def start(self, background: bool = True) -> None:
        self._httpd = ThreadingHTTPServer(
            (self.config.bind_host, self.config.gls_http_port),
            self._make_handler(),
        )
        if background:
            self._thread = threading.Thread(
                target=self._httpd.serve_forever,
                name="ddo-gls-http",
                daemon=True,
            )
            self._thread.start()
        else:
            self._httpd.serve_forever()

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

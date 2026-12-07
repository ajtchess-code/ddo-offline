"""Accounts, Discord linking and Co-Op hosting/joining for the launcher.

The DDO Offline Discord bot is the meeting point (it runs the public HTTPS service the launcher talks
to, `community_api_url` in config.json):

* each install has a private device key (shared with launcher bug reports) and claims a unique
  **account name** at setup. The account name is how players find each other for Co-Op;
* ACCOUNT links that device to the player's Discord account (Discord OAuth runs on the bot);
* CO-OP lists the hosts that added you (online = their game is running as a host) and lets you add
  players to your own session;
* joining asks the bot for a one-time **join ticket** for a host that added you. The host checks the
  ticket with the bot before it lets the guest in, so nobody else can join or use someone's characters.

A guest brings their characters along: the launcher sends the host a save bundle (their roster rows,
character state, and PANEL settings), plays on the host, then takes the updated bundle home when the game closes.
"""

from __future__ import annotations

import base64
import ipaddress
import json
import os
import re
import secrets
import socket
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

from .config import DEFAULT_CONFIG_PATH, OfflineConfig, default_db_path

ACCOUNT_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{2,19}$")
# Every install stores its own characters under the subscription `DDO_OFFLINE_SUB` (and the default
# account is `offline_hero`). A guest with either name would replace the host's own save.
RESERVED_ACCOUNT_NAMES = frozenset({"ddo_offline_sub", "offline_hero"})
COOP_HTTP_PORT = 9010
PRESENCE_INTERVAL_SEC = 60
BUNDLE_VERSION = 1
RETURNED_SAVE_RETRY_SECONDS = 60
RETURNED_SAVE_CACHE_LIMIT = 16


class CoopError(Exception):
    """A message to show the player as-is."""


def valid_account_name(name: str) -> bool:
    return bool(ACCOUNT_NAME_RE.fullmatch(name or "")) and (name or "").lower() not in RESERVED_ACCOUNT_NAMES


# --- Community service (the Discord bot) ---------------------------------------------------------

def api_origin(cfg: Optional[OfflineConfig] = None) -> str:
    """HTTPS origin of the DDO Offline community service (env `DDO_COMMUNITY_URL` overrides config)."""
    configured = os.environ.get("DDO_COMMUNITY_URL", "").strip()
    if not configured:
        raw: dict[str, Any] = {}
        if DEFAULT_CONFIG_PATH.is_file():
            try:
                raw = json.loads(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8-sig"))
            except ValueError:
                raw = {}
        configured = str(raw.get("community_api_url") or raw.get("support_api_url") or "").strip()
    u = urlsplit(configured)
    if u.scheme != "https" or not u.hostname or u.username or u.password or u.path not in ("", "/") or u.query or u.fragment:
        raise CoopError("The DDO Offline Discord service isn't set up yet (community_api_url in config.json).")
    return f"https://{u.netloc}"


def device_key() -> str:
    from .support import _device_key

    return _device_key()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def call_service(path: str, payload: dict[str, Any], timeout: float = 10.0) -> dict[str, Any]:
    """POST `payload` (plus this install's device key) to the community service."""
    body = dict(payload)
    body["device"] = device_key()
    req = urllib.request.Request(
        api_origin() + path,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "ddo-offline-launcher"},
        method="POST",
    )
    try:
        with urllib.request.build_opener(_NoRedirect()).open(req, timeout=timeout) as resp:
            result = json.loads(resp.read(65536) or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            msg = json.loads(exc.read(8192) or b"{}").get("error")
        except ValueError:
            msg = None
        raise CoopError(msg or f"The Discord service answered {exc.code}.") from exc
    except (OSError, ValueError) as exc:
        raise CoopError("The DDO Offline Discord service could not be reached.") from exc
    if not isinstance(result, dict):
        raise CoopError("The Discord service sent an unexpected answer.")
    if result.get("error"):
        raise CoopError(str(result["error"]))
    return result


def account_status() -> dict[str, Any]:
    return call_service("/launcher/account", {"action": "me"})


def account_link_url() -> str:
    url = str(call_service("/launcher/account", {"action": "link"}).get("url", ""))
    u = urlsplit(url)
    if u.scheme != "https" or u.hostname not in ("discord.com", urlsplit(api_origin()).hostname):
        raise CoopError("The Discord service returned an unexpected link.")
    return url


def account_unlink() -> dict[str, Any]:
    return call_service("/launcher/account", {"action": "unlink"})


def claim_account(name: str) -> dict[str, Any]:
    name = (name or "").strip()
    if not valid_account_name(name):
        raise CoopError("Account names are 3-20 letters, numbers, _ or -, starting with a letter.")
    res = call_service("/launcher/account", {"action": "claim", "account": name})
    cfg = OfflineConfig.load()
    cfg.account_name = str(res.get("account") or name)
    cfg.save()
    return res


def coop_list() -> dict[str, Any]:
    return call_service("/coop", {"action": "list"})


def coop_add(name: str) -> dict[str, Any]:
    if not valid_account_name(name):
        raise CoopError("That isn't a valid account name.")
    return call_service("/coop", {"action": "add", "account": name})


def coop_remove(name: str) -> dict[str, Any]:
    return call_service("/coop", {"action": "remove", "account": name})


def send_presence(hosting: bool, port: int = COOP_HTTP_PORT, lan_ip: str = "") -> dict[str, Any]:
    return call_service("/coop", {"action": "presence", "hosting": bool(hosting), "port": int(port), "lan": lan_ip})


# --- Network helpers ------------------------------------------------------------------------------

def lan_ip() -> str:
    """This PC's LAN address (no packet is sent: connecting a UDP socket only picks the route)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            return s.getsockname()[0]
    except OSError:
        return ""


def upnp_map_ports(mappings: list[tuple[str, int]], description: str = "DDO Offline Co-Op", timeout: float = 2.0) -> list[str]:
    """Ask the router (UPnP IGD) to forward `mappings` [(UDP|TCP, port)] to this PC. Returns the ones mapped."""
    ip = lan_ip()
    if not ip:
        return []
    msg = (
        "M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\nMX: 2\r\n"
        "ST: urn:schemas-upnp-org:device:InternetGatewayDevice:1\r\n\r\n"
    ).encode()
    location = ""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(timeout)
            s.sendto(msg, ("239.255.255.250", 1900))
            data, _ = s.recvfrom(4096)
        m = re.search(rb"(?im)^location:\s*(\S+)", data)
        location = m.group(1).decode() if m else ""
    except OSError:
        return []
    loc = urlsplit(location)
    try:
        if loc.scheme != "http" or not ipaddress.ip_address(loc.hostname or "").is_private:
            return []
        with urllib.request.urlopen(location, timeout=timeout) as resp:
            desc = resp.read(262144).decode("utf-8", "replace")
    except (OSError, ValueError):
        return []
    control = ""
    service = ""
    for st in ("urn:schemas-upnp-org:service:WANIPConnection:1", "urn:schemas-upnp-org:service:WANPPPConnection:1"):
        k = desc.find(st)
        if k >= 0:
            m = re.search(r"<controlURL>([^<]+)</controlURL>", desc[k:])
            if m:
                control, service = m.group(1), st
                break
    if not control:
        return []
    url = control if control.startswith("http") else f"{loc.scheme}://{loc.netloc}/{control.lstrip('/')}"
    done = []
    for proto, port in mappings:
        envelope = (
            '<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
            's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
            f'<u:AddPortMapping xmlns:u="{service}"><NewRemoteHost></NewRemoteHost>'
            f"<NewExternalPort>{port}</NewExternalPort><NewProtocol>{proto}</NewProtocol>"
            f"<NewInternalPort>{port}</NewInternalPort><NewInternalClient>{ip}</NewInternalClient>"
            f"<NewEnabled>1</NewEnabled><NewPortMappingDescription>{description}</NewPortMappingDescription>"
            "<NewLeaseDuration>0</NewLeaseDuration></u:AddPortMapping></s:Body></s:Envelope>"
        ).encode()
        req = urllib.request.Request(
            url, data=envelope, method="POST",
            headers={"Content-Type": 'text/xml; charset="utf-8"', "SOAPAction": f'"{service}#AddPortMapping"'},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout):
                done.append(f"{proto} {port}")
        except OSError:
            pass
    return done


# --- Save bundles (a guest's characters and settings) ---------------------------------------------

def _roster_columns(conn: sqlite3.Connection) -> list[str]:
    from .ddo_login_flow import _ensure_roster_table

    _ensure_roster_table(conn)
    return [r[1] for r in conn.execute("PRAGMA table_info(offline_roster)").fetchall()]


# Wire fields are explicit so migrations and host-local IDs do not leak into bundles.
_CHARACTER_STATE_COLUMNS = {
    "character_inventory": ("item_iid_hex", "item_did", "name", "slot_id", "price", "equipped_slot"),
    "character_bank": ("item_did", "name", "price", "created_at"),
    "character_enhancements": ("enh_did", "cost"),
    "character_quests": ("quest_did", "status", "completions", "reward_claimed"),
}


def export_bundle(subscription: str, db_path: Optional[Path] = None) -> dict[str, Any]:
    """Export the account roster, character state, and panel settings for Co-Op."""
    from .ddo_login_flow import _ensure_character_state_tables
    from .server_settings import get_settings

    path = Path(db_path) if db_path else default_db_path()
    rows: list[dict[str, Any]] = []
    if path.exists():
        conn = sqlite3.connect(str(path))
        try:
            _ensure_character_state_tables(conn)
            cols = _roster_columns(conn)
            conn.execute("BEGIN")
            for r in conn.execute("SELECT * FROM offline_roster WHERE subscription = ? ORDER BY created_at", (subscription,)):
                row = dict(zip(cols, r))
                row["roster_34_blob"] = base64.b64encode(bytes(row["roster_34_blob"] or b"")).decode()
                row["state"] = {}
                for table, fields in _CHARACTER_STATE_COLUMNS.items():
                    order = "id" if table == "character_bank" else fields[0]
                    row["state"][table] = conn.execute(
                        f"SELECT {', '.join(fields)} FROM {table} WHERE char_iid_hex = ? ORDER BY {order}",
                        (row["char_iid_hex"],),
                    ).fetchall()
                rows.append(row)
        finally:
            conn.close()
    return {"version": BUNDLE_VERSION, "characters": rows, "settings": get_settings(subscription, path)}


def _set_blob_iid(blob: bytes, iid: bytes) -> bytes:
    # `0x34` roster blob: flag (1 byte) + character instance id (8 bytes) + ...
    return blob[:1] + iid[:8] + blob[9:] if len(blob) >= 9 else blob


def _fresh_iid(conn: sqlite3.Connection) -> bytes:
    while True:
        iid = secrets.token_bytes(3) + b"\x08\x00\x00\x2a\x02"
        iid = bytes([iid[0] | 0x01]) + iid[1:]
        if not conn.execute("SELECT 1 FROM offline_roster WHERE char_iid_hex = ?", (iid.hex(),)).fetchone():
            return iid


def import_bundle(bundle: dict[str, Any], subscription: str, db_path: Optional[Path] = None) -> dict[str, str]:
    """Store `bundle`'s characters under `subscription`, replacing that account's earlier copies.

    Instance ids already used by another account here are renumbered; returns {new_iid: original_iid}
    so the guest's own ids can be put back when the bundle goes home.
    """
    from .ddo_login_flow import _ensure_character_state_tables
    from .server_settings import save_settings

    if not isinstance(bundle, dict) or bundle.get("version") != BUNDLE_VERSION:
        raise CoopError("Unsupported save bundle.")
    chars = bundle.get("characters") or []
    if not isinstance(chars, list) or len(chars) > 100:
        raise CoopError("Bad save bundle.")
    path = Path(db_path) if db_path else default_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    mapping: dict[str, str] = {}
    try:
        _ensure_character_state_tables(conn)
        cols = _roster_columns(conn)
        conn.execute("BEGIN IMMEDIATE")
        previous_ids = {
            r[0] for r in conn.execute("SELECT char_iid_hex FROM offline_roster WHERE subscription = ?", (subscription,))
        }
        conn.execute("DELETE FROM offline_roster WHERE subscription = ?", (subscription,))
        for row in chars:
            if not isinstance(row, dict):
                raise CoopError("Bad save bundle.")
            orig = str(row.get("char_iid_hex", "")).lower()
            if not re.fullmatch(r"[0-9a-f]{16}", orig):
                raise CoopError("Bad character in the save bundle.")
            blob = base64.b64decode(str(row.get("roster_34_blob", "")), validate=True)
            iid = bytes.fromhex(orig)
            if conn.execute("SELECT 1 FROM offline_roster WHERE char_iid_hex = ?", (orig,)).fetchone():
                iid = _fresh_iid(conn)
                blob = _set_blob_iid(blob, iid)
            if orig in mapping.values():
                raise CoopError("Duplicate character in the save bundle.")
            mapping[iid.hex()] = orig
            values = {c: row.get(c) for c in cols if c in row}
            values.update(char_iid_hex=iid.hex(), subscription=subscription, roster_34_blob=blob)
            keys = list(values)
            conn.execute(
                f"INSERT INTO offline_roster ({', '.join(keys)}) VALUES ({', '.join('?' for _ in keys)})",
                [values[k] for k in keys],
            )
            if "state" in row:
                state = row["state"]
                if not isinstance(state, dict) or state.keys() != _CHARACTER_STATE_COLUMNS.keys():
                    raise CoopError("Bad character state in the save bundle.")
                for table, fields in _CHARACTER_STATE_COLUMNS.items():
                    records = state[table]
                    if not isinstance(records, list) or any(
                        not isinstance(record, (list, tuple)) or len(record) != len(fields)
                        for record in records
                    ):
                        raise CoopError("Bad character state in the save bundle.")
                    conn.execute(f"DELETE FROM {table} WHERE char_iid_hex = ?", (iid.hex(),))
                    placeholders = ", ".join("?" for _ in range(len(fields) + 1))
                    conn.executemany(
                        f"INSERT INTO {table} (char_iid_hex, {', '.join(fields)}) VALUES ({placeholders})",
                        [(iid.hex(), *record) for record in records],
                    )
        for old_id in previous_ids - mapping.keys():
            for table in _CHARACTER_STATE_COLUMNS:
                conn.execute(f"DELETE FROM {table} WHERE char_iid_hex = ?", (old_id,))
        conn.commit()
    except CoopError:
        conn.rollback()
        raise
    except (ValueError, TypeError, OverflowError, sqlite3.Error) as exc:
        conn.rollback()
        raise CoopError(f"Bad save bundle: {exc}") from exc
    finally:
        conn.close()
    settings = bundle.get("settings")
    if isinstance(settings, dict):
        try:
            save_settings(subscription, settings, path)
        except ValueError:
            pass
    return mapping


def restore_home_bundle(bundle: dict[str, Any], mapping: dict[str, str], subscription: str, db_path: Optional[Path] = None) -> int:
    """Put a bundle that came back from a host into the local save under `subscription`."""
    if not isinstance(bundle, dict) or bundle.get("version", BUNDLE_VERSION) != BUNDLE_VERSION:
        raise CoopError("Unsupported save bundle.")
    restored = []
    for row in bundle.get("characters") or []:
        row = dict(row)
        here = str(row.get("char_iid_hex", "")).lower()
        orig = mapping.get(here, here)
        if orig != here:
            blob = base64.b64decode(str(row["roster_34_blob"]))
            row["roster_34_blob"] = base64.b64encode(_set_blob_iid(blob, bytes.fromhex(orig))).decode()
            row["char_iid_hex"] = orig
        restored.append(row)
    # A copy of the save from before the session, in case the host sent back less than it got.
    path = Path(db_path) if db_path else default_db_path()
    if path.exists():
        import shutil

        try:
            shutil.copy2(path, path.with_name(path.stem + ".before-coop" + path.suffix))
        except OSError:
            pass
    # Settings stay the guest's own: the host only applied them.
    import_bundle({"version": BUNDLE_VERSION, "characters": restored}, subscription, db_path)
    return len(restored)


# --- Hosting ---------------------------------------------------------------------------------------

class CoopHost:
    """The host side: lets ticket-holding guests in and hands their saves back."""

    def __init__(self, cfg: OfflineConfig, db_path: Path, verify: Optional[Callable[[str], str]] = None,
                 port: int = COOP_HTTP_PORT, bind: str = "0.0.0.0") -> None:
        self.cfg = cfg
        self.db_path = db_path
        self.port = port
        self.bind = bind
        self.verify = verify or (lambda ticket: str(call_service("/coop", {"action": "verify", "ticket": ticket}).get("account", "")))
        self.guests: dict[str, dict[str, Any]] = {}  # secret -> {account, ip, mapping}
        self._returned_saves: dict[str, tuple[float, dict[str, Any]]] = {}
        # guest ip -> accounts joined from it (checked on UDP login; friends behind one router share an ip)
        self.allowed_ips: dict[str, set[str]] = {}
        self._lock = threading.Lock()
        self._httpd: Optional[ThreadingHTTPServer] = None

    def is_allowed(self, ip: str, account: str) -> bool:
        with self._lock:
            return bool(account) and account.lower() in self.allowed_ips.get(ip, set())

    def join(self, ip: str, ticket: str, bundle: dict[str, Any]) -> dict[str, Any]:
        if not re.fullmatch(r"[A-Za-z0-9_-]{20,64}", ticket or ""):
            raise CoopError("Missing join ticket.")
        account = self.verify(ticket)
        if not valid_account_name(account):
            raise CoopError("The join ticket was not accepted.")
        if account.lower() == (self.cfg.account_name or "").lower():
            raise CoopError("You can't join your own session.")
        if account.lower() == (self.cfg.subscription_name or "").lower():
            # The host's own characters are saved under this name: never overwrite them.
            raise CoopError("That account name can't join a Co-Op session.")
        secret = secrets.token_urlsafe(32)
        with self._lock:
            mapping = import_bundle(bundle, account, self.db_path)
            for k in [k for k, g in self.guests.items() if g["account"].lower() == account.lower()]:
                self._forget_ip(self.guests.pop(k))
            self.guests[secret] = {"account": account, "ip": ip, "mapping": mapping}
            self.allowed_ips.setdefault(ip, set()).add(account.lower())
        return {
            "ok": True,
            "account": account,
            "secret": secret,
            "world_port": self.cfg.world_udp_port,
            "chat_port": self.cfg.chat_udp_port,
        }

    def _forget_ip(self, guest: dict[str, Any]) -> None:
        accounts = self.allowed_ips.get(guest["ip"], set())
        accounts.discard(guest["account"].lower())
        if not accounts:
            self.allowed_ips.pop(guest["ip"], None)

    def leave(self, secret: str) -> dict[str, Any]:
        with self._lock:
            now = time.monotonic()
            for key, (expiry, _) in list(self._returned_saves.items()):
                if now >= expiry:
                    del self._returned_saves[key]
            if secret in self._returned_saves:
                return self._returned_saves[secret][1]
            guest = self.guests.get(secret or "")
            if guest is None:
                raise CoopError("Unknown Co-Op session.")
            try:
                bundle = export_bundle(guest["account"], self.db_path)
            except (OSError, sqlite3.Error) as exc:
                raise CoopError("Could not export the Co-Op save. Try leaving again.") from exc
            bundle["mapping"] = guest["mapping"]
            self.guests.pop(secret)
            self._forget_ip(guest)
            if len(self._returned_saves) >= RETURNED_SAVE_CACHE_LIMIT:
                del self._returned_saves[next(iter(self._returned_saves))]
            self._returned_saves[secret] = (time.monotonic() + RETURNED_SAVE_RETRY_SECONDS, bundle)
            return bundle

    def _handler(self):
        host = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def _reply(self, code: int, payload: dict[str, Any]) -> None:
                data = json.dumps(payload).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.path == "/coop/ping":
                    self._reply(HTTPStatus.OK, {"ok": True, "host": host.cfg.account_name})
                else:
                    self._reply(HTTPStatus.NOT_FOUND, {"error": "Not found"})

            def do_POST(self):
                try:
                    n = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    n = -1
                if n < 0 or n > 8 * 1024 * 1024:
                    self._reply(HTTPStatus.BAD_REQUEST, {"error": "Request too large"})
                    return
                try:
                    data = json.loads(self.rfile.read(n) or b"{}")
                    if self.path == "/coop/join":
                        self._reply(HTTPStatus.OK, host.join(self.client_address[0], str(data.get("ticket", "")), data.get("bundle") or {}))
                    elif self.path == "/coop/leave":
                        self._reply(HTTPStatus.OK, host.leave(str(data.get("secret", ""))))
                    else:
                        self._reply(HTTPStatus.NOT_FOUND, {"error": "Not found"})
                except CoopError as exc:
                    self._reply(HTTPStatus.FORBIDDEN, {"error": str(exc)})
                except (ValueError, TypeError):
                    self._reply(HTTPStatus.BAD_REQUEST, {"error": "Bad request"})

        return Handler

    def start(self) -> None:
        self._httpd = ThreadingHTTPServer((self.bind, self.port), self._handler())
        threading.Thread(target=self._httpd.serve_forever, name="ddo-coop-http", daemon=True).start()

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None


class PresenceBeat:
    """Tells the Discord service this host is online every minute while the game runs."""

    def __init__(self, hosting: bool, port: int = COOP_HTTP_PORT) -> None:
        self.hosting = hosting
        self.port = port
        self.public_ip = ""
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def beat_once(self) -> None:
        try:
            res = send_presence(self.hosting, self.port, lan_ip())
            self.public_ip = str(res.get("ip") or self.public_ip)
        except CoopError:
            pass

    def start(self) -> None:
        self.beat_once()

        def loop():
            while not self._stop.wait(PRESENCE_INTERVAL_SEC):
                self.beat_once()

        self._thread = threading.Thread(target=loop, name="ddo-coop-presence", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        try:
            send_presence(False, self.port)
        except CoopError:
            pass


# --- Joining ---------------------------------------------------------------------------------------

def _post_json(url: str, payload: dict[str, Any], timeout: float = 20.0) -> dict[str, Any]:
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.build_opener(_NoRedirect()).open(req, timeout=timeout) as resp:
            return json.loads(resp.read(16 * 1024 * 1024) or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            msg = json.loads(exc.read(8192) or b"{}").get("error")
        except ValueError:
            msg = None
        raise CoopError(msg or f"The host answered {exc.code}.") from exc
    except (OSError, ValueError) as exc:
        raise CoopError("Couldn't reach the host. They may need to forward their Co-Op ports (see the README).") from exc


def join_session(host_account: str, cfg: OfflineConfig, db_path: Path) -> dict[str, Any]:
    """Get a ticket for `host_account`, bring this player's characters over, return how to connect."""
    t = call_service("/coop", {"action": "ticket", "account": host_account})
    addr = str(t.get("host") or "")
    port = int(t.get("port") or COOP_HTTP_PORT)
    try:
        ipaddress.ip_address(addr)
    except ValueError as exc:
        raise CoopError(f"{host_account} isn't hosting right now.") from exc
    bundle = export_bundle(cfg.subscription_name, db_path)
    res = _post_json(f"http://{addr}:{port}/coop/join", {"ticket": t.get("ticket", ""), "bundle": bundle})
    if not res.get("ok"):
        raise CoopError(str(res.get("error") or "The host refused the join."))
    res["host"] = addr
    res["coop_port"] = port
    return res


def leave_session(joined: dict[str, Any], cfg: OfflineConfig, db_path: Path) -> int:
    """Bring this player's updated characters home from the host."""
    bundle = _post_json(f"http://{joined['host']}:{joined['coop_port']}/coop/leave", {"secret": joined["secret"]})
    try:
        return restore_home_bundle(bundle, dict(bundle.get("mapping") or {}), cfg.subscription_name, db_path)
    except (OSError, sqlite3.Error) as exc:
        raise CoopError("Could not write the returned Co-Op save. Try leaving again.") from exc


def cli_json(fn: Callable[[], Any]) -> str:
    """One JSON line for the WinForms launcher: the result, or {"error": "..."}."""
    try:
        res = fn()
        return json.dumps(res if isinstance(res, dict) else {"ok": True, "result": res})
    except CoopError as exc:
        return json.dumps({"error": str(exc)})
    except Exception as exc:  # the launcher shows this text to the player
        return json.dumps({"error": f"{type(exc).__name__}: {exc}"})

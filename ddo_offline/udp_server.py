"""Local UDP World & Chat server + Turbine v2 packet capture & dissector.

Verified against live dndclient64.exe captures:
- 22-byte Turbine v2 UDP header (big-endian framing):
    0x00 (4B): session_or_seq
    0x04 (2B): payload_length (exact byte length after the 22-byte header)
    0x06 (2B): packet_flags   (0x0001 = ConnectRequest)
    0x08 (4B): ack_or_seq
    0x0C (2B): sub_channel
    0x0E (4B): client_cookie  (4-byte client nonce / checksum)
    0x12 (4B): server_cookie  (0 on initial ConnectRequest)
- Unencrypted ConnectRequest (flags == 0x0001) payload:
    1B len + ASCII version string ("061004_netver:...; didver:..." or "061004_chat_fe_2_3")
    uint32 LE auth_blob_len
    uint32 LE auth_type (0x00000003 = World, 0x40000002 = Chat)
    uint32 LE auth_sub_version (4)
    uint32 LE client_timestamp (Unix epoch)
    1B char_len + UTF-16LE subscription name
    uint32 LE ticket_block_len + 1B str_len + ASCII GLS ticket
"""

from __future__ import annotations

import datetime
import json
import select
import socket
import struct
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from .config import OfflineConfig

TURBINE_UDP_HEADER_SIZE = 22
FLAG_CONNECT_REQUEST = 0x0001


@dataclass
class ConnectRequestInfo:
    """Decoded fields from a plaintext Turbine v2 ConnectRequest (flags == 0x0001)."""

    version_string: str
    auth_type: str
    auth_sub_version: int
    client_timestamp: int
    subscription: str
    gls_ticket: str


@dataclass
class TurbinePacketRecord:
    """Captured UDP datagram with Turbine v2 header & ConnectRequest dissection."""

    timestamp: str
    channel: str
    direction: str  # "C->S" or "S->C"
    remote_ip: str
    remote_port: int
    length: int
    raw_hex: str
    ascii_preview: str
    session_or_seq: Optional[int] = None
    payload_length: Optional[int] = None
    flags: Optional[str] = None
    ack_or_seq: Optional[int] = None
    sub_channel: Optional[int] = None
    client_cookie: Optional[str] = None
    server_cookie: Optional[str] = None
    connect_request: Optional[dict[str, Any]] = None
    # Decompressed C->S packet (header + payload) when the client sent it Huffman-compressed.
    decoded_hex: Optional[str] = None
    # Free-text marker written by the `!mark` chat command to make captures easy to navigate.
    marker: Optional[str] = None

    def to_json(self) -> str:
        return json.dumps(asdict(self))


def format_hexdump(data: bytes, max_bytes: int = 128) -> str:
    """Format a readable hex + ASCII dump of a packet payload."""
    view = data[:max_bytes]
    lines = []
    for offset in range(0, len(view), 16):
        chunk = view[offset : offset + 16]
        hex_part = " ".join(f"{b:02X}" for b in chunk)
        ascii_part = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        lines.append(f"  {offset:04X}: {hex_part:<47}  |{ascii_part}|")
    if len(data) > max_bytes:
        lines.append(f"  ... ({len(data) - max_bytes} more bytes truncated)")
    return "\n".join(lines)


def parse_connect_request_payload(payload: bytes) -> Optional[ConnectRequestInfo]:
    """Decode the plaintext body of a Turbine v2 ConnectRequest (flags == 0x0001)."""
    if len(payload) < 20:
        return None
    try:
        vlen = payload[0]
        cursor = 1
        if cursor + vlen + 16 > len(payload):
            return None
        version_str = payload[cursor : cursor + vlen].decode("ascii", errors="replace")
        cursor += vlen

        _auth_blob_len, auth_type, auth_sub_ver, client_ts = struct.unpack_from(
            "<IIII", payload, cursor
        )
        cursor += 16

        if cursor >= len(payload):
            return None
        sub_chars = payload[cursor]
        cursor += 1
        sub_bytes = sub_chars * 2
        if cursor + sub_bytes > len(payload):
            return None
        subscription = payload[cursor : cursor + sub_bytes].decode("utf-16le", errors="replace")
        cursor += sub_bytes

        gls_ticket = ""
        if cursor + 5 <= len(payload):
            _ticket_block_len = struct.unpack_from("<I", payload, cursor)[0]
            cursor += 4
            tlen = payload[cursor]
            cursor += 1
            gls_ticket = payload[cursor : cursor + tlen].decode("ascii", errors="replace")

        return ConnectRequestInfo(
            version_string=version_str,
            auth_type=f"0x{auth_type:08X}",
            auth_sub_version=auth_sub_ver,
            client_timestamp=client_ts,
            subscription=subscription,
            gls_ticket=gls_ticket,
        )
    except Exception:
        return None


def inspect_turbine_datagram(
    data: bytes,
    channel: str,
    remote_addr: tuple[str, int],
    direction: str = "C->S",
) -> TurbinePacketRecord:
    """Build a structured packet inspection record from raw UDP bytes."""
    ts = datetime.datetime.now(datetime.timezone.utc).isoformat()
    ascii_preview = "".join(chr(b) if 32 <= b < 127 else "." for b in data[:64])
    rec = TurbinePacketRecord(
        timestamp=ts,
        channel=channel,
        direction=direction,
        remote_ip=remote_addr[0],
        remote_port=remote_addr[1],
        length=len(data),
        raw_hex=data.hex(),
        ascii_preview=ascii_preview,
    )
    if len(data) >= TURBINE_UDP_HEADER_SIZE:
        sess, plen, flags, ack, sub_ch, c_cookie, s_cookie = struct.unpack_from(">IHHIHII", data, 0)
        rec.session_or_seq = sess
        rec.payload_length = plen
        rec.flags = f"0x{flags:04X}"
        rec.ack_or_seq = ack
        rec.sub_channel = sub_ch
        rec.client_cookie = f"0x{c_cookie:08X}"
        rec.server_cookie = f"0x{s_cookie:08X}"

        if flags == FLAG_CONNECT_REQUEST and plen == len(data) - TURBINE_UDP_HEADER_SIZE:
            parsed = parse_connect_request_payload(data[TURBINE_UDP_HEADER_SIZE:])
            if parsed is not None:
                rec.connect_request = asdict(parsed)

    return rec


PacketHandler = Callable[
    [TurbinePacketRecord, bytes, socket.socket, tuple[str, int]],
    Optional[bytes | list[bytes]],
]


TickHandler = Callable[[], Optional[list[tuple[str, tuple[str, int], bytes]]]]


def _make_udp_socket() -> socket.socket:
    """UDP socket that refuses to share its port with another process.

    `SO_REUSEADDR` was set before; for UDP that lets a second DDO Offline server bind the same
    ports without an error (on Windows it can even take them over), so packets went to whichever
    instance the OS picked. Now a second instance fails fast with "address in use".
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    excl = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
    if excl is not None:  # Windows
        try:
            sock.setsockopt(socket.SOL_SOCKET, excl, 1)
        except OSError:
            pass
    return sock


class LocalUDPServer:
    """Dual-channel (World + Chat) local UDP server and packet capture engine."""

    def __init__(
        self,
        config: OfflineConfig,
        capture_dir: Optional[Path] = None,
        quiet: bool = False,
        verbose: bool = False,
        capture: bool = True,
        max_capture_bytes: int = 256 * 1024 * 1024,
    ) -> None:
        self.config = config
        # Packet capture is a developer tool. `play` turns it off unless `--capture` is given; when on,
        # each log stops growing at `max_capture_bytes` so a long session can't fill the disk.
        self.capture_enabled = capture
        self.max_capture_bytes = max_capture_bytes
        self._capture_bytes = 0
        self._capture_capped = False
        self.quiet = quiet
        # Per-packet console hexdumps are only printed with --verbose: at hundreds of packets/sec,
        # printing to a Windows console was enough on its own to make the server lag.
        self.verbose = verbose and not quiet
        self.capture_dir = Path(capture_dir) if capture_dir else config.resolve_path(config.capture_dir)
        if self.capture_enabled:
            self.capture_dir.mkdir(parents=True, exist_ok=True)

        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        self.capture_file = self.capture_dir / f"ddo_udp_{ts}.jsonl"
        # Recent packets only (an unbounded list grew by ~70k records per minute of play).
        self.packets: deque[TurbinePacketRecord] = deque(maxlen=5000)
        self._capture_fh = None
        self._last_flush = 0.0
        self._tick_handlers: list[TickHandler] = []

        self._world_sock: Optional[socket.socket] = None
        self._zone_sock: Optional[socket.socket] = None
        self._chat_sock: Optional[socket.socket] = None
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._handlers: list[PacketHandler] = []
        self._lock = threading.Lock()

    @property
    def world_port(self) -> int:
        if self._world_sock is not None:
            return int(self._world_sock.getsockname()[1])
        return self.config.world_udp_port

    @property
    def zone_port(self) -> int:
        if self._zone_sock is not None:
            return int(self._zone_sock.getsockname()[1])
        return self.config.zone_udp_port

    @property
    def chat_port(self) -> int:
        if self._chat_sock is not None:
            return int(self._chat_sock.getsockname()[1])
        return self.config.chat_udp_port

    def register_handler(self, handler: PacketHandler) -> None:
        """Register a custom packet handler (called in order; first bytes reply wins)."""
        self._handlers.append(handler)

    def register_tick_handler(self, handler: "TickHandler") -> None:
        """Register a callback run ~20x/sec even when no packets arrive.

        It returns a list of (channel, (ip, port), packet_bytes) to send. Used for timed work such as
        flushing batched ConfirmSequence packets and pacing scripted NPC movement.
        """
        self._tick_handlers.append(handler)

    def _write_capture(self, line: str) -> None:
        if not self.capture_enabled or self._capture_capped:
            return
        self._capture_bytes += len(line) + 1
        if self._capture_bytes > self.max_capture_bytes:
            self._capture_capped = True
            print(
                f"[UDP] Capture log reached {self.max_capture_bytes // (1024 * 1024)} MB; "
                f"further packets are not logged ({self.capture_file})."
            )
            return
        if self._capture_fh is None:
            self._capture_fh = open(self.capture_file, "a", encoding="utf-8", buffering=1 << 16)
        self._capture_fh.write(line + "\n")
        now = time.monotonic()
        if now - self._last_flush > 0.25:
            self._capture_fh.flush()
            self._last_flush = now

    def write_marker(self, text: str) -> None:
        """Write a marker line into the capture log (from the in-game `!mark` command)."""
        rec = TurbinePacketRecord(
            timestamp=datetime.datetime.now(datetime.timezone.utc).isoformat(),
            channel="marker",
            direction="--",
            remote_ip="",
            remote_port=0,
            length=0,
            raw_hex="",
            ascii_preview="",
            marker=text,
        )
        with self._lock:
            self._write_capture(rec.to_json())
            if self._capture_fh is not None:
                self._capture_fh.flush()

    def _record_packet(self, rec: TurbinePacketRecord, raw: bytes) -> None:
        with self._lock:
            self.packets.append(rec)
            if self.capture_enabled and not self._capture_capped:
                self._write_capture(rec.to_json())

        if self.verbose:
            header_info = (
                f"flags={rec.flags} plen={rec.payload_length} cookie={rec.client_cookie}"
                if rec.flags is not None
                else f"len={rec.length}"
            )
            print(
                f"[UDP:{rec.channel.upper()}] {rec.direction} "
                f"{rec.remote_ip}:{rec.remote_port} ({rec.length}B) {header_info}"
            )
            if rec.connect_request:
                cr = rec.connect_request
                print(
                    f"  ConnectRequest: ver={cr['version_string']!r} "
                    f"sub={cr['subscription']!r} auth_type={cr['auth_type']}"
                )
            print(format_hexdump(raw))

    def _serve_loop(self) -> None:
        assert self._world_sock is not None and self._chat_sock is not None and self._zone_sock is not None
        sock_map = {
            self._world_sock: "world",
            self._zone_sock: "zone",
            self._chat_sock: "chat",
        }
        chan_sock = {v: k for k, v in sock_map.items()}
        next_tick = time.monotonic()
        while not self._stop_event.is_set():
            timeout = max(0.0, min(0.05, next_tick - time.monotonic()))
            readable, _, _ = select.select(list(sock_map.keys()), [], [], timeout)
            for sock in readable:
                try:
                    data, addr = sock.recvfrom(65535)
                except OSError:
                    continue
                channel = sock_map[sock]
                rec = inspect_turbine_datagram(data, channel=channel, remote_addr=addr, direction="C->S")

                replies: list[bytes] = []
                for handler in self._handlers:
                    try:
                        reply = handler(rec, data, sock, addr)
                    except Exception as exc:  # keep serving even if one packet trips a bug
                        print(f"[UDP:{channel.upper()}] Handler error: {exc!r}")
                        reply = None
                    if reply:
                        replies = reply if isinstance(reply, list) else [reply]
                        break
                # Record after the handler so the log includes the decompressed C->S packet.
                self._record_packet(rec, data)
                for pkt in replies:
                    self._send(sock, channel, pkt, addr)

            if not readable and self._capture_fh is not None:
                # Idle: make sure everything captured so far is on disk.
                with self._lock:
                    try:
                        self._capture_fh.flush()
                    except OSError:
                        pass
            now = time.monotonic()
            if now >= next_tick:
                next_tick = now + 0.05
                for tick in self._tick_handlers:
                    try:
                        outgoing = tick() or []
                    except Exception as exc:
                        print(f"[UDP] Tick handler error: {exc!r}")
                        outgoing = []
                    for channel, addr, pkt in outgoing:
                        sock = chan_sock.get(channel)
                        if sock is not None:
                            self._send(sock, channel, pkt, addr)
        if self._capture_fh is not None:
            try:
                self._capture_fh.flush()
            except OSError:
                pass

    def _send(self, sock: socket.socket, channel: str, pkt: bytes, addr: tuple[str, int]) -> None:
        try:
            sock.sendto(pkt, addr)
        except OSError as exc:
            if self.verbose:
                print(f"[UDP:{channel.upper()}] send failed: {exc!r}")
            return
        reply_rec = inspect_turbine_datagram(pkt, channel=channel, remote_addr=addr, direction="S->C")
        self._record_packet(reply_rec, pkt)

    def start(self, background: bool = True) -> None:
        self._stop_event.clear()

        self._world_sock = _make_udp_socket()
        self._world_sock.bind((self.config.bind_host, self.config.world_udp_port))

        zone_bind_port = 0 if (self.config.world_udp_port == 0 and self.config.zone_udp_port == 9001) else self.config.zone_udp_port
        self._zone_sock = _make_udp_socket()
        self._zone_sock.bind((self.config.bind_host, zone_bind_port))

        self._chat_sock = _make_udp_socket()
        self._chat_sock.bind((self.config.bind_host, self.config.chat_udp_port))

        if background:
            self._thread = threading.Thread(
                target=self._serve_loop,
                name="ddo-udp-server",
                daemon=True,
            )
            self._thread.start()
        else:
            self._serve_loop()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        for sock in (self._world_sock, self._zone_sock, self._chat_sock):
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
        if self._capture_fh is not None:
            try:
                self._capture_fh.close()
            except OSError:
                pass
            self._capture_fh = None
        self._world_sock = None
        self._zone_sock = None
        self._chat_sock = None

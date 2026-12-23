"""Turbine Engine v2 UDP framing, verified ISAAC checksums, handshake, and login sequence.

Verified bit-for-bit against live DDO (dndclient64.exe) captures:
- 3-way session setup: SYN (00 01 00 00) -> SYNACK (00 04 00 00, NULL GUID) -> ACK (00 08 00 00)
- Uncompressed raw20 post-ACK framing (<SessionID_2B> <DataLen_2B> <Action_4B> <Seq_4B> <Chk_4B> <Ack_4B> <Payload>)
- Exact 0xBADD70DD header + big-endian data checksum
- Exact Turbine ISAAC checksum XOR table (aa=bb=cc=seed, 0x9E3779B9, two-pass init, table[255 - ((seq-2)%256)])
  verified on live DDO seq=2 (0xCC042EF4), seq=3 (0xDBD3FBCB), and LOTRO Fig11 seq=7 (0xE404AE12).
"""

from __future__ import annotations

import secrets
import struct
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .huffman import TurbineHuffmanDecoder
from .action_script import client_action_requests

TURBINE_HEADER_MAGIC = 0xBADD70DD
TURBINE_HEADER_LEN_SHIFTED = 0x00140000  # 20 << 16
TURBINE_HEADER_SIZE = 20

# Minimum spacing between server ConfirmSequence packets per session (see handle_packet()).
CONFIRM_INTERVAL = 0.05

_SERVER_EPOCH_BASE = 45863341.0
_SERVER_START_MONO = time.monotonic()


def turbine_server_time() -> float:
    """Return a monotonic Turbine server clock synchronized with DDO world-stream timestamps."""
    return _SERVER_EPOCH_BASE + (time.monotonic() - _SERVER_START_MONO)

# Turbine v2 PacketHeaderFlags (4 bytes big-endian)
ACTION_SYN = b"\x00\x01\x00\x00"
ACTION_SYNACK = b"\x00\x04\x00\x00"
ACTION_ACK = b"\x00\x08\x00\x00"
ACTION_CONFIRM_SEQ = b"\x00\x00\x40\x00"
ACTION_TIME_SYNC = b"\x01\x00\x00\x00"
ACTION_DATA = b"\x00\x00\x00\x06"  # EncryptedChecksum (0x02) | BlobFragments (0x04)

# Static 16-byte trailer observed in LOTRO 2013 SYNACK packets
LOTRO_SYNACK_TRAILER = bytes(
    [
        0xDA, 0x82, 0xCF, 0x61, 0x37, 0x12, 0x45, 0x85,
        0x9C, 0x4E, 0x1C, 0x6D, 0x01, 0xF1, 0x62, 0xBB,
    ]
)
# NULL 16-byte GUID (disables server->client dictionary compression — verified live on DDO!)
NULL_SYNACK_TRAILER = b"\x00" * 16
DEFAULT_SYNACK_TRAILER = NULL_SYNACK_TRAILER


def turbine_data_checksum(data: bytes) -> int:
    """Compute Turbine v2 big-endian data checksum."""
    h = (len(data) << 16) & 0xFFFFFFFF
    n = len(data)
    i = 0
    while i + 4 <= n:
        h = (h + struct.unpack_from(">I", data, i)[0]) & 0xFFFFFFFF
        i += 4
    if i < n:
        shift = 24
        for b in data[i:]:
            h = (h + (b << shift)) & 0xFFFFFFFF
            shift -= 8
    return h


def turbine_header_checksum(
    session_id: int,
    data_length: int,
    action: bytes,
    sequence_number: int,
    data_checksum: int,
    ack_nr: int,
    xor_value: int = 0,
) -> int:
    """Compute the final 32-bit header checksum placed in PayloadHeader."""
    if len(action) != 4:
        raise ValueError(f"Action must be exactly 4 bytes, got {len(action)}")
    act_u32 = struct.unpack(">I", action)[0]
    hdr_sum = (
        TURBINE_HEADER_MAGIC
        + (((session_id & 0xFFFF) << 16) + (data_length & 0xFFFF))
        + TURBINE_HEADER_LEN_SHIFTED
        + act_u32
        + (sequence_number & 0xFFFFFFFF)
        + (ack_nr & 0xFFFFFFFF)
    ) & 0xFFFFFFFF
    effective_data_chk = (data_checksum ^ xor_value) & 0xFFFFFFFF
    return (effective_data_chk + hdr_sum) & 0xFFFFFFFF



class IsaacGenerator:
    """Turbine Engine 32-bit ISAAC CSPRNG (verified live against DDO seq=2 & seq=3)."""

    def __init__(self, seed: int) -> None:
        m = 0xFFFFFFFF
        self.randrsl = [0] * 256
        self.mm = [0] * 256
        # Live-verified Turbine seeding: aa = bb = cc = seed, randrsl = zeros, 2-pass init!
        self.aa = seed & m
        self.bb = seed & m
        self.cc = seed & m
        self._table_block = 0
        self._init()
        self._blocks: list[list[int]] = [list(self.randrsl)]

    @staticmethod
    def _mix(a: int, b: int, c: int, d: int, e: int, f: int, g: int, h: int):
        m = 0xFFFFFFFF
        a = (a ^ ((b << 11) & m)) & m; d = (d + a) & m; b = (b + c) & m
        b = (b ^ (c >> 2)) & m;        e = (e + b) & m; c = (c + d) & m
        c = (c ^ ((d << 8) & m)) & m;  f = (f + c) & m; d = (d + e) & m
        d = (d ^ (e >> 16)) & m;       g = (g + d) & m; e = (e + f) & m
        e = (e ^ ((f << 10) & m)) & m; h = (h + e) & m; f = (f + g) & m
        f = (f ^ (g >> 4)) & m;        a = (a + f) & m; g = (g + h) & m
        g = (g ^ ((h << 8) & m)) & m;  b = (b + g) & m; h = (h + a) & m
        h = (h ^ (a >> 9)) & m;        c = (c + h) & m; a = (a + b) & m
        return a, b, c, d, e, f, g, h

    def _init(self) -> None:
        a = b = c = d = e = f = g = h = 0x9E3779B9
        for _ in range(4):
            a, b, c, d, e, f, g, h = self._mix(a, b, c, d, e, f, g, h)
        m = 0xFFFFFFFF
        for i in range(0, 256, 8):
            a = (a + self.randrsl[i]) & m
            b = (b + self.randrsl[i + 1]) & m
            c = (c + self.randrsl[i + 2]) & m
            d = (d + self.randrsl[i + 3]) & m
            e = (e + self.randrsl[i + 4]) & m
            f = (f + self.randrsl[i + 5]) & m
            g = (g + self.randrsl[i + 6]) & m
            h = (h + self.randrsl[i + 7]) & m
            a, b, c, d, e, f, g, h = self._mix(a, b, c, d, e, f, g, h)
            self.mm[i : i + 8] = [a, b, c, d, e, f, g, h]
        for i in range(0, 256, 8):
            a = (a + self.mm[i]) & m
            b = (b + self.mm[i + 1]) & m
            c = (c + self.mm[i + 2]) & m
            d = (d + self.mm[i + 3]) & m
            e = (e + self.mm[i + 4]) & m
            f = (f + self.mm[i + 5]) & m
            g = (g + self.mm[i + 6]) & m
            h = (h + self.mm[i + 7]) & m
            a, b, c, d, e, f, g, h = self._mix(a, b, c, d, e, f, g, h)
            self.mm[i : i + 8] = [a, b, c, d, e, f, g, h]
        self.generate_table()

    def generate_table(self) -> list[int]:
        m = 0xFFFFFFFF
        self.cc = (self.cc + 1) & m
        self.bb = (self.bb + self.cc) & m
        for i in range(256):
            x = self.mm[i]
            mod = i & 3
            if mod == 0:
                self.aa = (self.aa ^ ((self.aa << 13) & m)) & m
            elif mod == 1:
                self.aa = (self.aa ^ (self.aa >> 6)) & m
            elif mod == 2:
                self.aa = (self.aa ^ ((self.aa << 2) & m)) & m
            else:
                self.aa = (self.aa ^ (self.aa >> 16)) & m
            self.aa = (self.mm[(i + 128) & 255] + self.aa) & m
            y = (self.mm[(x >> 2) & 255] + self.aa + self.bb) & m
            self.mm[i] = y
            self.bb = (self.mm[(y >> 10) & 255] + x) & m
            self.randrsl[i] = self.bb
        return list(self.randrsl)

    def xor_for_sequence(self, seq: int) -> int:
        """Return the ISAAC XOR mask for a Turbine packet sequence number (>= 2).

        Caches generated 256-word blocks so out-of-order UDP packets across 256-seq
        boundaries always resolve their exact historical XOR mask.
        """
        offset = max(seq - 2, 0)
        needed_block = offset // 256
        while len(self._blocks) <= needed_block:
            self._blocks.append(self.generate_table())
            self._table_block += 1
        return self._blocks[needed_block][255 - (offset % 256)]


@dataclass
class TurbineHeader:
    """20-byte Turbine v2 UDP packet header."""

    session_id: int
    data_length: int
    action: bytes
    sequence_number: int
    checksum: int
    ack_nr: int

    @classmethod
    def unpack_raw20(cls, buf: bytes) -> Optional["TurbineHeader"]:
        """Parse a 20-byte PayloadHeader starting at offset 0."""
        if len(buf) < TURBINE_HEADER_SIZE:
            return None
        sess_id, data_len = struct.unpack_from(">HH", buf, 0)
        action = buf[4:8]
        seq, chk, ack = struct.unpack_from(">III", buf, 8)
        return cls(
            session_id=sess_id,
            data_length=data_len,
            action=action,
            sequence_number=seq,
            checksum=chk,
            ack_nr=ack,
        )

    @classmethod
    def unpack_unencrypted(cls, datagram: bytes) -> Optional["TurbineHeader"]:
        """Parse a 22-byte session-setup header (0x0000 prefix + 20-byte header)."""
        if len(datagram) < 22 or datagram[0] != 0 or datagram[1] != 0:
            return None
        return cls.unpack_raw20(datagram[2:22])

    @classmethod
    def unpack_session_uncompressed(cls, datagram: bytes) -> Optional[tuple["TurbineHeader", bytes]]:
        """Parse an in-session uncompressed packet (<SessionID_2B> <0x00> <18B hdr> <payload>)."""
        if len(datagram) < 21 or (datagram[0] == 0 and datagram[1] == 0):
            return None
        if datagram[2] != 0:
            return None
        reconstructed = datagram[0:2] + datagram[3:]
        hdr = cls.unpack_raw20(reconstructed[:20])
        if hdr is None:
            return None
        return hdr, reconstructed[20 : 20 + hdr.data_length]

    def _pack_raw20(
        self,
        payload: bytes,
        data_checksum_override: Optional[int] = None,
        xor_value: int = 0,
    ) -> bytes:
        data_chk = (
            data_checksum_override
            if data_checksum_override is not None
            else turbine_data_checksum(payload)
        )
        hdr_chk = turbine_header_checksum(
            session_id=self.session_id,
            data_length=len(payload),
            action=self.action,
            sequence_number=self.sequence_number,
            data_checksum=data_chk,
            ack_nr=self.ack_nr,
            xor_value=xor_value,
        )
        return (
            struct.pack(">HH", self.session_id, len(payload))
            + self.action
            + struct.pack(">III", self.sequence_number, hdr_chk, self.ack_nr)
            + payload
        )

    def pack_unencrypted(self, payload: bytes, xor_value: int = 0) -> bytes:
        """Serialize as a session-setup 0x0000-prefixed datagram."""
        return b"\x00\x00" + self._pack_raw20(payload, xor_value=xor_value)

    def pack_raw20(
        self,
        payload: bytes,
        data_checksum_override: Optional[int] = None,
        xor_value: int = 0,
    ) -> bytes:
        """Serialize as a raw 20-byte PayloadHeader + payload (uncompressed Turbine v2 mode)."""
        return self._pack_raw20(
            payload,
            data_checksum_override=data_checksum_override,
            xor_value=xor_value,
        )


def _encode_turbine_utf16(text: str) -> bytes:
    """Encode a Turbine length-prefixed UTF-16LE string (1-byte char count + UTF-16LE)."""
    encoded = text.encode("utf-16le")
    return bytes([len(text)]) + encoded


def build_data_object(
    ident: bytes,
    data: bytes,
    channel_byte: int = 0x02,
    len_bytes: Optional[int] = None,
    blob_id: int = 0,
) -> tuple[bytes, int]:
    """Build a Turbine v2 DataObject (fragment header + payload) and checksum.

    For 2-byte idents (`>= 0x80`, e.g. 81 49, 80 AA, 80 F5), uses 14-byte header
    (10B prefix + 2B ident + 2B uint16 LE length) — verified accepted on seq 2, 3, 4, 6.
    For 1-byte idents (`< 0x80`, e.g. 43, 54), `len_bytes` can select 1-byte (12B hdr)
    or 2-byte length.
    """
    if len_bytes is None:
        len_bytes = 1 if (len(ident) == 1 and len(data) < 256) else 2
    if len_bytes == 1:
        len_encoded = bytes([len(data) & 0xFF])
    else:
        len_encoded = struct.pack("<H", len(data))
    obj_hdr = (
        bytes([0x01, 0x02, channel_byte, 0x04])
        + struct.pack("<I", blob_id)
        + b"\x00\x06"
        + ident
        + len_encoded
    )
    chk = (turbine_data_checksum(obj_hdr) + turbine_data_checksum(data)) & 0xFFFFFFFF
    return obj_hdr + data, chk


def build_synack_payload(
    startup_key: int,
    assigned_session_id: int,
    checksum_seed_server: int,
    checksum_seed_client: int,
    server_ticks: Optional[bytes] = None,
    trailer: bytes = DEFAULT_SYNACK_TRAILER,
) -> bytes:
    """Build the Turbine v2 SYNACK payload body (28 bytes + optional 16-byte GUID trailer)."""
    ts_bytes = server_ticks if server_ticks is not None else struct.pack(">d", turbine_server_time())
    return (
        ts_bytes
        + struct.pack("<Q", startup_key)
        + struct.pack(">HHII", 0x0000, assigned_session_id, checksum_seed_server, checksum_seed_client)
        + trailer
    )


def parse_ack_payload(payload: bytes) -> Optional[tuple[int, bytes, int]]:
    """Parse the 28-byte client Acknowledgment (00 08 00 00) payload."""
    if len(payload) < 28:
        return None
    reversed_key = payload[0:8][::-1]
    startup_key = struct.unpack("<Q", reversed_key)[0]
    unknown_a = payload[8:24]
    unknown_b = struct.unpack_from(">I", payload, 24)[0]
    return startup_key, unknown_a, unknown_b


@dataclass
class TurbineSession:
    """Active client session state for a single UDP channel (world or chat)."""

    channel: str
    endpoint: tuple[str, int]
    session_id: int
    server_id: int = 0x00F1
    world_name: str = "Offline Eberron"
    subscription: str = ""
    client_version: str = ""
    gls_ticket: str = ""
    startup_key: int = 0x0909090907070707
    acknr_server: int = 0xFFDCE58E
    checksum_seed_server: int = 0x97196156
    checksum_seed_client: int = 0x9AF7CFD2
    seq_server: int = 0
    seq_client: int = 0
    setup_complete: bool = False
    login_stage: int = 0
    next_roster_msg_id: int = 2
    next_char_id: int = 1
    ack_count: int = 0
    last_seen: float = field(default_factory=time.time)
    last_confirmed_server_seq: int = 0
    client_uptime_sec: float = 0.0
    packets_rx: int = 0
    packets_tx: int = 0
    retransmit_counts: dict[int, int] = field(default_factory=dict)
    sent_packets: dict[int, bytes] = field(default_factory=dict)
    sent_variants: dict[int, list[tuple[str, bytes]]] = field(default_factory=dict)
    c2s_frag_buffers: dict[int, dict[int, bytes]] = field(default_factory=dict)
    c2s_frag_meta: dict[int, tuple[int, int]] = field(default_factory=dict)  # msg_id -> (total_frags, opcode)
    processed_c2s_msg_ids: set[int] = field(default_factory=set)
    entered_world: bool = False
    sent_saved_roster: bool = False
    zone_transfer: Optional[object] = None
    zone_spawn_stage: int = 0
    zone_spawn_done: bool = False
    combat_state: Optional[object] = None
    stats_synced: bool = False
    jeets_dialogue_step: int = 0
    jeets_last_talk_time: float = 0.0
    pending_npc_script: list[dict] = field(default_factory=list)
    quest_runner: Optional[Any] = None  # quest_script.QuestScriptRunner for scripted zones (the Grotto)
    next_npc_script_ts: float = 0.0
    active_target_iid: bytes = b""
    world_move_packets: int = 0
    highest_client_seq: int = 0
    last_confirm_ts: float = 0.0
    confirm_pending: bool = False
    jeets_weapon_choice: int = -1
    npc_conversation: Optional[object] = None  # npc_conversations.Conversation in progress
    talbron_escort: Optional[object] = None
    grotto_key_iid: Optional[bytes] = None
    grotto_looted: set[bytes] = field(default_factory=set)
    npc_talk_time: float = 0.0
    last_talk_iid: bytes = b""
    last_quest_dialogue_seq: int = -1
    last_jeets_dialogue_seq: int = -1
    pending_reward_offer: Optional[object] = None  # quest_rewards.PendingRewardOffer in progress
    reconstructed_quest: Optional[object] = None  # quest_engine.ReconstructedQuestRunner in progress
    isaac_server: IsaacGenerator = field(init=False)
    isaac_client: IsaacGenerator = field(init=False)

    def __post_init__(self) -> None:
        self.isaac_server = IsaacGenerator(self.checksum_seed_server)
        self.isaac_client = IsaacGenerator(self.checksum_seed_client)

    # Packets kept for client resend requests. The client only re-requests recent sequence numbers,
    # so keep the newest SENT_CACHE_MAX (the cache used to grow for the whole session).
    SENT_CACHE_MAX = 4096

    def cache_sent(self, seq: int, raw: bytes) -> None:
        cache = self.sent_packets
        cache.pop(seq, None)
        cache[seq] = raw
        while len(cache) > self.SENT_CACHE_MAX:
            del cache[next(iter(cache))]

    def next_server_xor(self, seq: int) -> int:
        return self.isaac_server.xor_for_sequence(seq)

    def next_client_xor(self, seq: int) -> int:
        return self.isaac_client.xor_for_sequence(seq)

    def pack_multi_data(
        self,
        objects: list[tuple[bytes, int]],
        seq_override: Optional[int] = None,
        ack_override: Optional[int] = None,
        store: bool = True,
        include_server_time: bool = False,
    ) -> bytes:
        """Pack one or more (obj_bytes, obj_checksum) entries into a sequenced raw20 00000006 packet.

        When `include_server_time=True`, sets action bit `0x01000000` (`01 00 00 06`, matching
        LOTRO/Turbine live captures) and prepends an 8-byte big-endian IEEE-754 double timestamp.
        """
        if seq_override is None:
            seq = self.seq_server
            self.seq_server += 1
        else:
            seq = seq_override

        prefix = b""
        prefix_chk = 0
        action = ACTION_DATA
        if include_server_time:
            prefix = struct.pack(">d", turbine_server_time())
            prefix_chk = turbine_data_checksum(prefix)
            action = bytes([0x01, 0x00, 0x00, 0x06])

        payload = prefix + b"".join(o[0] for o in objects)
        data_chk = (prefix_chk + sum(o[1] for o in objects)) & 0xFFFFFFFF
        xor_val = self.next_server_xor(seq)
        hdr = TurbineHeader(
            session_id=self.server_id,
            data_length=len(payload),
            action=action,
            sequence_number=seq,
            checksum=0,
            ack_nr=ack_override if ack_override is not None else self.acknr_server,
        )
        raw = hdr.pack_raw20(payload, data_checksum_override=data_chk, xor_value=xor_val)
        if store:
            self.cache_sent(seq, raw)
        self.packets_tx += 1
        return raw


def parse_data_objects(payload: bytes) -> list[dict[str, object]]:
    """Dissect Turbine v2 `00000006` DataObject fragments inside a decompressed payload."""
    pos = 0
    end = len(payload)
    out: list[dict[str, object]] = []
    while pos + 12 <= end:
        if payload[pos] != 0x01 or payload[pos + 8 : pos + 10] != b"\x00\x06":
            break
        direction_byte = payload[pos + 1]
        channel_byte = payload[pos + 2]
        sub_type = payload[pos + 3]
        entity_id = struct.unpack_from("<I", payload, pos + 4)[0]
        b10 = payload[pos + 10]
        if b10 & 0x80 or (pos + 14 <= end and payload[pos + 11] == 0x80):
            if pos + 14 > end:
                break
            ident = payload[pos + 10 : pos + 12]
            dlen = struct.unpack_from("<H", payload, pos + 12)[0]
            hdr_len = 14
        else:
            ident = payload[pos + 10 : pos + 11]
            dlen = payload[pos + 11]
            hdr_len = 12
        data_start = pos + hdr_len
        data_end = min(end, data_start + dlen)
        out.append(
            {
                "direction_byte": direction_byte,
                "channel": channel_byte,
                "sub_type": sub_type,
                "entity_id": entity_id,
                "ident_hex": ident.hex(),
                "length": dlen,
                "data_hex": payload[data_start:data_end].hex(),
            }
        )
        pos = data_end
    return out


def build_turbine_login_sequence(
    session: TurbineSession,
    profile: str = "ddo",
) -> list[bytes]:
    """Build the initial post-ACK Turbine v2 login packet sequence.

    Profiles (all clean-room, strictly local 127.0.0.1):
      - `ddo`: Real DDO 2026 property IDs + `01 00 00 06` ServerTime double on seq=2.
      - `probe-6d`: Surgical 1-packet test sending `0x6D` (`NoGLSTicketDirect` error)
        to verify whether DDO 2026's UI dispatcher reacts to inner `00 06` opcodes.
      - `probe-blobseq`: Real DDO 2026 property IDs with incrementing `blob_id` (1..N)
        instead of 0 in the 10-byte DataObject fragment header.
      - `lotro-raw`: Exact LOTRO 2013 property IDs + `01 00 00 06` ServerTime for A/B diff.
    """
    acct = session.subscription or "DDO_OFFLINE_SUB"
    client_ip = session.endpoint[0] or "127.0.0.1"
    world_name = session.world_name
    packets: list[bytes] = []

    if profile == "probe-6d":
        err_obj = build_data_object(b"\x6D", bytes.fromhex("000200db8c"), len_bytes=1)
        packets.append(session.pack_multi_data([err_obj], include_server_time=True))
        return packets

    use_blob_seq = profile == "probe-blobseq"
    use_lotro_ids = profile == "lotro-raw"
    next_blob = 0

    def _obj(ident: bytes, data: bytes, channel_byte: int = 0x02, len_bytes: Optional[int] = None) -> tuple[bytes, int]:
        nonlocal next_blob
        bid = 0
        if use_blob_seq:
            next_blob += 1
            bid = next_blob
        return build_data_object(ident, data, channel_byte=channel_byte, len_bytes=len_bytes, blob_id=bid)

    ip_pid = b"\x00\x08\x2D" if use_lotro_ids else b"\x00\x09\x19"
    acct_pid = b"\x00\x03\xF7" if use_lotro_ids else b"\x00\x08\x02"
    roles_pid = "0001d6" if use_lotro_ids else "0006f6"
    bool_pid = b"\x00\x78\x66" if use_lotro_ids else b"\x00\x05\x51"
    max_for_type = "00066b0100000006800201a602062f0002" if use_lotro_ids else "0007f90100000007fa0207f80207f70002"
    num_chars_pid = b"\x00\x01\xD7" if use_lotro_ids else b"\x00\x07\x5C"

    # seq=2: Account_IPAddr + auth status (with 01 00 00 06 ServerTime double matching live Fig. 10!)
    client_ip_data = ip_pid + b"\x01" + _encode_turbine_utf16(client_ip) + b"\x01\x00\x00\x00\x00"
    auth_ok_data = (
        b"\x00\x08\x00\x00\x00\x00\x00\x00\x00\x00"
        + b"\x9E\x81\xE5\x0A"
        + b"\xFE\x01\x00\x25\x01\x00\x00\x00\x00"
    )
    packets.append(
        session.pack_multi_data(
            [
                _obj(b"\x81\x49", client_ip_data),
                _obj(b"\x80\xAA", auth_ok_data),
            ],
            include_server_time=True,
        )
    )

    # seq=3: Account metadata
    acct_data = acct_pid + b"\x01" + _encode_turbine_utf16(acct) + b"\x01\x00\x00\x00\x00"
    packets.append(
        session.pack_multi_data(
            [
                _obj(
                    b"\x81\x49",
                    bytes.fromhex(
                        roles_pid + "809a1000000000000000000000000000000000000002"
                    ),
                ),
                _obj(b"\x81\x49", acct_data),
                _obj(b"\x81\x49", bool_pid + b"\x00\x01"),
                _obj(b"\x81\x49", bytes.fromhex(max_for_type)),
            ]
        )
    )

    # seq=4: Auth tokens
    def _token_obj(tok4: bytes) -> tuple[bytes, int]:
        d = (
            b"\x00\x08\x00\x00\x00\x00\x00\x00\x00\x00"
            + tok4
            + b"\xFE\x01\x00\x25\x01\x00\x00\x00\x00"
        )
        return _obj(b"\x80\xAA", d)

    packets.append(
        session.pack_multi_data(
            [
                _token_obj(b"\x01\x8D\xE5\x02"),
                _token_obj(b"\x14\x2D\x99\x01"),
            ]
        )
    )

    # seq=5: ServerName (12-byte 43+1B len — verified accepted by dndclient64.exe!) + world ready flag
    srv_data = b"\x00\x01" + _encode_turbine_utf16(world_name) + b"\x01\x00\x00\x00\x00"
    obj_80dd = _obj(
        b"\x80\xDD",
        bytes.fromhex("00010000000100000000000000"),
        channel_byte=0x03,
    )
    packets.append(session.pack_multi_data([_obj(b"\x43", srv_data, len_bytes=1), obj_80dd]))
    session.acknr_server = (session.acknr_server + 0x00010000) & 0xFFFFFFFF

    # seq=6: Session ready transition
    packets.append(
        session.pack_multi_data(
            [
                _obj(b"\x81\x49", num_chars_pid + b"\x10\x04"),
                _obj(b"\x80\xF5", b"\x00", channel_byte=0x03),
            ]
        )
    )

    # seq=7: Auth token + EncAccountName (12-byte 54+1B len)
    enc_acct = b"\x00\x94\xF9\xE5\x08" + _encode_turbine_utf16(acct) + (b"\x00" * 12)
    tok7 = _token_obj(b"\x24\x82\x9F\x01")
    packets.append(
        session.pack_multi_data([tok7, _obj(b"\x54", enc_acct, len_bytes=1)])
    )

    # seq=8: Account PropertyCollection / Character Select bootstrap (6C 80 + 2B len = 14B header)
    if use_lotro_ids:
        chara_data = (
            bytes.fromhex("00000000000b69ed0003f701")
            + _encode_turbine_utf16(acct)
            + b"\x01\x00\x00\x00\x00"
            + b"\x08\x2D\x01"
            + _encode_turbine_utf16(client_ip)
            + b"\x01\x00\x00\x00\x00"
            + bytes.fromhex(
                "066b0400000006800201a602062f000206800201a606062f"
                "100106800201a601062f100206800201a614062f0001"
            )
            + b"\x07\x47\x01"
            + _encode_turbine_utf16(acct)
            + b"\x01\x00\x00\x00\x00"
            + bytes.fromhex(
                "78857044190000002102598a0001d6809a10000000000000"
                "0000000000000000000000000201d710047866000168fa01"
            )
        )
    else:
        chara_data = (
            bytes.fromhex("00000000000b69ed00080201")
            + _encode_turbine_utf16(acct)
            + b"\x01\x00\x00\x00\x00"
            + b"\x09\x19\x01"
            + _encode_turbine_utf16(client_ip)
            + b"\x01\x00\x00\x00\x00"
            + bytes.fromhex(
                "07f90400000007fa0207f80207f7000207fa0207f80607f7"
                "100107fa0207f80107f7100207fa0207f81407f70001"
            )
            + b"\x06\xF3\x01"
            + _encode_turbine_utf16(acct)
            + b"\x01\x00\x00\x00\x00"
            + bytes.fromhex(
                "78857044190000002102598a0006f6809a10000000000000"
                "00000000000000000000000002075c10040551000168fa01"
            )
        )
    seq8_ack = session.acknr_server
    packets.append(
        session.pack_multi_data([_obj(b"\x6C\x80", chara_data, len_bytes=2)])
    )
    session.sent_variants[8] = [
        ("14B 806C+len2", session.pack_multi_data([_obj(b"\x80\x6C", chara_data, len_bytes=2)], seq_override=8, ack_override=seq8_ack, store=False)),
    ]

    return packets


class TurbineHandshakeHandler:
    """Handles Turbine v2 UDP session setup (SYN -> SYNACK -> ACK) and post-ACK transport."""

    def __init__(
        self,
        server_id: int = 0x00F1,
        world_name: str = "Offline Eberron",
        synack_trailer: bytes = DEFAULT_SYNACK_TRAILER,
        send_login_sequence: bool = True,
        login_profile: str = "ddo",
        huffman_decoder: Optional[TurbineHuffmanDecoder] = None,
        zone_bind_host: str = "127.0.0.1",
        zone_udp_port: int = 9001,
        start_zone: str = "the_grotto",
        store_url: str = "http://127.0.0.1:8080/store/",
        quiet: bool = False,
        verbose: bool = False,
        local_account: str = "",
        coop_lan_ip: str = "",
        coop_public_ip: str = "",
    ) -> None:
        self.server_id = server_id
        # Co-Op hosting: the account of the player at this PC (dashboard teleports and store purchases
        # only ever go to them), and the addresses guests use to reach this PC for zone handoffs.
        self.local_account = local_account
        self.coop_lan_ip = coop_lan_ip
        self.coop_public_ip = coop_public_ip
        self.coop_outbound: list[tuple[str, tuple[str, int], bytes]] = []
        # Set while hosting: (guest_ip, account) -> True when that guest joined with a valid ticket.
        self.coop_gate = None
        # `verbose` prints every packet (slow on Windows consoles at hundreds of packets/sec);
        # otherwise only meaningful events ([LOGIN], [ZONE:...], [HANDSHAKE], ...) are printed.
        self.verbose = verbose and not quiet
        # Set by the CLI to LocalUDPServer.write_marker so `!mark <note>` can annotate the capture.
        self.marker_writer = None
        self.world_name = world_name
        self.synack_trailer = synack_trailer
        self.send_login_sequence = send_login_sequence
        self.login_profile = login_profile
        self.huffman_decoder = huffman_decoder
        self.zone_bind_host = zone_bind_host
        self.zone_udp_port = zone_udp_port
        self.start_zone = (start_zone or "the_grotto").strip().lower()
        self.store_url = store_url
        self.pending_teleport_slug: Optional[str] = None
        self.pending_store_grants: list[dict[str, object]] = []
        self._state_lock = threading.Lock()
        self.quiet = quiet
        self.sessions_by_endpoint: dict[tuple[str, tuple[str, int]], TurbineSession] = {}
        self.sessions_by_id: dict[tuple[str, int], TurbineSession] = {}
        self.pending_zone_transfers: dict[bytes, object] = {}
        self.last_zone_transfer: Optional[object] = None
        self._next_id = 1

    def _prune_zone_transfers(self, now: Optional[float] = None, ttl_sec: float = 300.0) -> None:
        """Drop expired zone handoff tickets and cap pending transfers."""
        now_ts = time.time() if now is None else now
        for tok, tr in list(self.pending_zone_transfers.items()):
            created = float(getattr(tr, "created_at", 0.0) or 0.0)
            if created > 0.0 and (now_ts - created) > ttl_sec:
                self.pending_zone_transfers.pop(tok, None)
        while len(self.pending_zone_transfers) > 128:
            oldest = next(iter(self.pending_zone_transfers))
            self.pending_zone_transfers.pop(oldest, None)

    def is_local_player(self, session: "TurbineSession") -> bool:
        """The player sitting at this PC (not a Co-Op guest)."""
        host = session.endpoint[0] if session.endpoint else ""
        if host.startswith("127.") or host in ("::1", "localhost", ""):
            return True
        return bool(self.local_account) and (session.subscription or "").lower() == self.local_account.lower()

    def coop_admits(self, addr: tuple[str, int], account: str) -> bool:
        """Logins from this PC always work; while hosting, other PCs need a Co-Op join for `account`."""
        host = addr[0] if addr else ""
        if host.startswith("127.") or host in ("::1", "localhost", ""):
            return True
        if self.coop_gate is None:
            return False
        try:
            return bool(self.coop_gate(host, account))
        except Exception:
            return False

    def zone_ip_for(self, session: "TurbineSession") -> str:
        """Address a client is told to reach the zone server on: loopback for the host's own game,
        the LAN address for guests on the same network, the public address for everyone else."""
        host = session.endpoint[0] if session.endpoint else ""
        if host.startswith("127.") or host == "::1" or not (self.coop_lan_ip or self.coop_public_ip):
            return self.zone_bind_host if self.zone_bind_host not in ("0.0.0.0", "") else "127.0.0.1"
        import ipaddress

        try:
            private = ipaddress.ip_address(host).is_private
        except ValueError:
            private = False
        if private and self.coop_lan_ip:
            return self.coop_lan_ip
        return self.coop_public_ip or self.coop_lan_ip

    def grant_store_item(self, item: dict[str, object]) -> dict[str, object]:
        """Queue a purchased Offline DDO Store item for live in-game delivery on `:9001`."""
        with self._state_lock:
            self.pending_store_grants.append(dict(item))
        has_zone = any(s.channel == "zone" and s.setup_complete for s in self.sessions_by_id.values())
        return {
            "delivered_live": has_zone,
            "queued": True,
            "item_name": str(item.get("name", "Store Item")),
        }

    def request_zone_teleport(self, target_slug: str) -> dict[str, object]:
        """Queue a live Zone Handoff (`00000802`) teleport to `target_slug` on the next zone tick."""
        clean = (target_slug or "the_grotto").strip().lower()
        with self._state_lock:
            self.start_zone = clean
            self.pending_teleport_slug = clean
        has_zone = any(s.channel == "zone" and s.setup_complete for s in self.sessions_by_id.values())
        return {
            "target_zone": clean,
            "live_teleport_queued": has_zone,
            "start_zone_updated": True,
        }

    def _allocate_session(
        self,
        channel: str,
        endpoint: tuple[str, int],
        subscription: str,
        client_version: str,
        gls_ticket: str,
    ) -> TurbineSession:
        existing = self.sessions_by_endpoint.get((channel, endpoint))
        if existing is not None:
            return existing

        sid = self._next_id
        self._next_id += 1
        session = TurbineSession(
            channel=channel,
            endpoint=endpoint,
            session_id=sid,
            server_id=self.server_id,
            world_name=self.world_name,
            subscription=subscription,
            client_version=client_version,
            gls_ticket=gls_ticket,
            startup_key=secrets.randbits(64) or 0x0909090907070707,
        )
        self.sessions_by_endpoint[(channel, endpoint)] = session
        self.sessions_by_id[(channel, sid)] = session
        return session

    def _session_for(self, channel: str, session_id: int, addr: tuple[str, int]) -> Optional["TurbineSession"]:
        """The session a packet belongs to. Session ids are small counters, so an id only counts when
        the packet also comes from that session's own address: while hosting, anyone on the internet
        can reach these ports and must not be able to act as another player by guessing an id."""
        session = self.sessions_by_id.get((channel, session_id))
        if session is not None and session.endpoint == addr:
            return session
        return self.sessions_by_endpoint.get((channel, addr))

    def _name_validator(self):
        if not hasattr(self, "_cached_name_validator"):
            from . import templates
            from .name_validation import NameValidator

            ddo_dir = getattr(templates._READER, "path", None)
            if ddo_dir is not None:
                self._cached_name_validator = NameValidator.from_ddo_dir(Path(ddo_dir).parent)
            else:
                self._cached_name_validator = NameValidator()
        return self._cached_name_validator

    def _start_npc_conversation(self, session, cs, iid: bytes) -> list[bytes]:
        """Open the client-graph conversation of the NPC `iid`, or run a live NPC service
        (vendor stock greeting, healer HP/SP restoration, or trainer advancement summary)."""
        from . import npc_conversations, templates
        from .ddo_world_flow import JEETS_SHIMIS_IID, is_shipwreck_shore_slug
        from .vendors import vendor_for
        from .world_combat import _stream_created_dids, build_server_chat_packet
        from .shore_escort import TALBRON_IID

        if iid[:8] == JEETS_SHIMIS_IID and is_shipwreck_shore_slug(cs.zone_slug):
            return []
        if iid == TALBRON_IID and is_shipwreck_shore_slug(cs.zone_slug):
            return self._talk_to_talbron(session, cs)

        did = _stream_created_dids(cs.zone_slug).get(bytes(iid))
        if not did:
            did = cs.spawn_names.get(bytes(iid)[:8], (0, ""))[0]
        if not did or (did == 0x7000B90A and is_shipwreck_shore_slug(cs.zone_slug)):
            return []
        if did in npc_conversations.NPC_GRAPHS:
            props = templates.template_properties(did) or {}
            name = props.get("Name")
            name_si = (int(name["token_id"], 16), int(name["table_did"], 16)) if isinstance(name, dict) else None
            conv = npc_conversations.conversation_for(did, bytes(iid), name_si)
            body = conv.start() if conv else None
            if body is not None:
                session.npc_conversation = conv
                session.last_talk_iid = bytes(iid)
                if not self.quiet:
                    print(f"  [ZONE:NPC] 0x{did:08X} talks (graph 0x{npc_conversations.NPC_GRAPHS[did]:08X})")
                from .ddo_world_flow import build_npc_dialogue_packets

                return build_npc_dialogue_packets(session, session.zone_transfer, bytes(iid), body, cs)

        # Auto-matched real client `0x0C` dialogue graph before generic service fallback
        fallback_name = cs.spawn_names.get(bytes(iid)[:8], (0, ""))[1]
        service = npc_conversations.npc_service_kind(did, fallback_name=fallback_name)
        if fallback_name and service != "quest_giver":
            props = templates.template_properties(did) or {}
            name = props.get("Name")
            name_si = (int(name["token_id"], 16), int(name["table_did"], 16)) if isinstance(name, dict) else None
            auto_conv = npc_conversations.conversation_for_any(did, bytes(iid), name_si, fallback_name=fallback_name)
            auto_body = auto_conv.start() if auto_conv else None
            if auto_body is not None:
                session.npc_conversation = auto_conv
                session.last_talk_iid = bytes(iid)
                from .ddo_world_flow import build_npc_dialogue_packets

                return build_npc_dialogue_packets(session, session.zone_transfer, bytes(iid), auto_body, cs)

        # Fallback: interactive offline NPC services (vendor / healer / trainer)
        if service == "vendor":
            vendor = vendor_for(did)
            if vendor is not None:
                return [
                    build_server_chat_packet(
                        session,
                        f"[Shop] {vendor.name}: {len(vendor.stock)} items available. "
                        f"Say !shop to browse, !buy <#|name> to purchase, or !sell <#|name> to sell.",
                        seq_u16=cs.next_chat_seq(),
                        msg_counter=cs.next_msg_seq(),
                    )
                ]
        elif service == "healer":
            pkts = cs.build_rest_packets(session)
            npc_label = fallback_name or f"Healer 0x{did:08X}"
            pkts.append(
                build_server_chat_packet(
                    session,
                    f"[Service] {npc_label} mends your wounds and restores your focus (HP {cs.hp}/{cs.max_hp}, SP {cs.sp}/{cs.max_sp}).",
                    seq_u16=cs.next_chat_seq(),
                    msg_counter=cs.next_msg_seq(),
                )
            )
            return pkts
        elif service == "banker":
            from .bank_rpc import build_open_bank_packet
            from .ddo_login_flow import load_bank_items

            stored = load_bank_items(session.zone_transfer.char_iid) if session.zone_transfer is not None else []
            npc_label = fallback_name or f"Banker 0x{did:08X}"
            return [
                build_open_bank_packet(session, cs),
                build_server_chat_packet(
                    session,
                    f"[Bank] {npc_label}: Opened your Kundarak vault ({len(stored)} item(s)). "
                    f"Use the Bank window or say !bank, !deposit <#|name>, or !withdraw <#|name>.",
                    seq_u16=cs.next_chat_seq(),
                    msg_counter=cs.next_msg_seq(),
                ),
            ]
        elif service == "trainer":
            npc_label = fallback_name or f"Trainer 0x{did:08X}"
            return [
                build_server_chat_packet(
                    session,
                    f"[Trainer] {npc_label}: {cs.level_up_summary()}. Say !levelup to advance or !resetap to refund AP.",
                    seq_u16=cs.next_chat_seq(),
                    msg_counter=cs.next_msg_seq(),
                )
            ]
        elif service == "quest_giver":
            from .quest_rewards import QUEST_BY_BESTOWER

            qspec = QUEST_BY_BESTOWER.get(did)
            if qspec is not None:
                return self._handle_quest_giver(session, cs, qspec)
        # Universal native clickable `0x8573/0x06` dialogue fallback for any named NPC
        if fallback_name:
            from .ddo_world_flow import build_npc_dialogue_packets
            from .npc_dialogue_engine import build_service_conversation

            conv = build_service_conversation(bytes(iid), fallback_name, service or "ambient")
            body = conv.start()
            if body is not None:
                session.npc_conversation = conv
                session.last_talk_iid = bytes(iid)
                return build_npc_dialogue_packets(session, session.zone_transfer, bytes(iid), body, cs)
        return []

    def _talk_to_talbron(self, session, cs, *, approach: bool = False) -> list[bytes]:
        from .ddo_world_flow import DEFAULT_DATA_DIR, build_npc_dialogue_packets
        from .shore_escort import TalbronEscort

        if session.talbron_escort is None:
            session.talbron_escort = TalbronEscort(DEFAULT_DATA_DIR)
        escort = session.talbron_escort
        if approach and (escort.offered_on_approach or session.npc_conversation is not None):
            return []
        body = escort.start((cs.pos_x, cs.pos_y, cs.pos_z))
        if body is None:
            return []
        session.npc_conversation = escort
        session.last_talk_iid = escort.npc_iid
        return build_npc_dialogue_packets(session, session.zone_transfer, escort.npc_iid, body, cs)

    def _persist_inventory(self, session: "TurbineSession", cs) -> None:
        if session.zone_transfer is None:
            return
        from .ddo_login_flow import save_character_inventory

        save_character_inventory(
            session.zone_transfer.char_iid,
            [item for item in cs.inventory_snapshot() if item["item_iid"] != session.grotto_key_iid],
        )

    def _persist_enhancements(self, session: "TurbineSession", cs) -> None:
        if session.zone_transfer is None:
            return
        from .ddo_login_flow import save_character_enhancements

        save_character_enhancements(session.zone_transfer.char_iid, dict(getattr(cs, "enh_costs", {})))

    def _persist_character_meta(self, session: "TurbineSession", cs) -> None:
        if session.zone_transfer is None:
            return
        from .ddo_login_flow import save_character_meta

        save_character_meta(
            session.zone_transfer.char_iid,
            {
                "difficulty": getattr(cs, "difficulty", "normal"),
                "reaper_xp": int(getattr(cs, "reaper_xp", 0)),
                "reaper_points": int(getattr(cs, "reaper_points", 0)),
                "bind_zone": str(getattr(cs, "bind_zone", "korthos_village")),
                "trained_feats": list(getattr(cs, "trained_feats", [])),
                "trained_skills": dict(getattr(cs, "trained_skills", {})),
                "patron_favor": dict(getattr(cs, "patron_favor", {})),
                "metamagic": sorted(getattr(cs, "metamagic", set())),
                "class_levels": dict(getattr(cs, "class_levels", {})),
                "trained_enh_nodes": dict(getattr(cs, "trained_enh_nodes", {})),
                "trained_reaper_nodes": dict(getattr(cs, "trained_reaper_nodes", {})),
                "slotted_augments": {k: list(v) for k, v in getattr(cs, "slotted_augments", {}).items()},
                "past_lives": dict(getattr(cs, "past_lives", {})),
                "wilderness_slayers": dict(getattr(cs, "wilderness_slayers", {})),
                "active_stances": sorted(getattr(cs, "active_stances", set())),
                "sentient_filigrees": [list(x) for x in getattr(cs, "sentient_filigrees", [])],
                "crafted_items": dict(getattr(cs, "crafted_items", {})),
                "known_spells": {k: list(v) for k, v in getattr(cs, "known_spells", {}).items()},
                "prepared_spells": {k: list(v) for k, v in getattr(cs, "prepared_spells", {}).items()},
            },
        )

    def _start_reconstructed_quest(
        self, session: "TurbineSession", cs, spec, *, auto_populate: bool = True
    ) -> list[bytes]:
        """Start/bestow a reconstructed quest with native `0x83B5/0x73` RPC & auto-populate empty dungeons."""
        from .ddo_login_flow import load_character_quests, save_character_quest
        from .dungeon_populator import populate_combat_state_encounters
        from .quest_engine import ReconstructedQuestRunner
        from .quest_rewards import QUEST_STATUS_UNDERWAY, build_quest_bestow_subs
        from .world_combat import build_server_chat_packet, pack_combat_sub_objects

        runner = ReconstructedQuestRunner(spec=spec, difficulty=cs.difficulty)
        session.reconstructed_quest = runner
        qspec = runner.to_reward_quest_spec()
        out: list[bytes] = []
        if session.zone_transfer is not None:
            qrow = load_character_quests(session.zone_transfer.char_iid).get(qspec.quest_did)
            comp = qrow["completions"] if qrow is not None else 0
            save_character_quest(
                session.zone_transfer.char_iid, qspec.quest_did, QUEST_STATUS_UNDERWAY, completions=comp, reward_claimed=0
            )
            out.append(pack_combat_sub_objects(session, build_quest_bestow_subs(cs, qspec, completions=comp)))
        ev = runner.start_event()
        for ln in ev.messages:
            out.append(build_server_chat_packet(session, ln, seq_u16=cs.next_chat_seq(), msg_counter=cs.next_msg_seq()))
        if auto_populate and not any(m.alive for m in cs.monsters.values()):
            pop = populate_combat_state_encounters(
                cs, theme_hint=spec.name, boss_name_override=runner.boss_keyword()
            )
            out.append(
                build_server_chat_packet(
                    session,
                    f"[Dungeon] Auto-populated {len(pop['monsters'])} foe(s), boss '{pop['boss']}', shrine, lever, & treasure chest.",
                    seq_u16=cs.next_chat_seq(),
                    msg_counter=cs.next_msg_seq(),
                )
            )
        return out

    def _finish_reconstructed_quest_rewards(
        self, session: "TurbineSession", cs, rq, rev
    ) -> list[bytes]:
        """Handle Patron Favor milestone unlocks and open the native `0x86F6/0x01` End-Reward Picker."""
        from .ddo_login_flow import load_character_quests, save_character_quest
        from .live_rules import patron_unlocked_tiers
        from .quest_rewards import QUEST_STATUS_COMPLETED, build_reward_offer
        from .world_combat import build_server_chat_packet, pack_combat_sub_objects

        out: list[bytes] = []
        if session.zone_transfer is None or not getattr(rev, "completed", False):
            return out
        char_iid = session.zone_transfer.char_iid
        if rev.favor_awarded > 0 and rev.patron:
            prev_tiers = set(patron_unlocked_tiers(cs.patron_favor))
            cs.patron_favor[rev.patron] = int(cs.patron_favor.get(rev.patron, 0)) + rev.favor_awarded
            new_tiers = set(patron_unlocked_tiers(cs.patron_favor)) - prev_tiers
            for pn, tier_n, thresh in sorted(new_tiers):
                out.append(
                    build_server_chat_packet(
                        session,
                        f"[Favor Tier] Unlocked {pn} Tier {tier_n} ({thresh} favor)! Passive perk applied.",
                        seq_u16=cs.next_chat_seq(),
                        msg_counter=cs.next_msg_seq(),
                    )
                )
            cs.recalculate_vitals()
            self._persist_character_meta(session, cs)
        qspec = rq.to_reward_quest_spec()
        qrow = load_character_quests(char_iid).get(qspec.quest_did)
        prev_comp = qrow["completions"] if qrow is not None else 0
        save_character_quest(
            char_iid, qspec.quest_did, QUEST_STATUS_COMPLETED, completions=prev_comp, reward_claimed=0
        )
        offer, r_subs = build_reward_offer(cs, qspec, char_iid, turbine_server_time())
        session.pending_reward_offer = offer
        out.append(pack_combat_sub_objects(session, r_subs))
        return out

    def _restore_persisted_character_state(self, session: "TurbineSession", cs) -> list[bytes]:
        """Replay persisted SQLite inventory items, trained enhancements, character meta, and quest journal states on zone entry."""
        if session.zone_transfer is None:
            return []
        from .ddo_login_flow import (
            load_character_enhancements,
            load_character_inventory,
            load_character_meta,
            load_character_quests,
        )
        from .quest_rewards import lookup_quest_spec, build_quest_journal_subs
        from .store_delivery import build_store_delivery, store_item_iid
        from .world_combat import pack_combat_sub_objects

        char_iid = session.zone_transfer.char_iid
        meta = load_character_meta(char_iid)
        if meta:
            if meta.get("difficulty") and not getattr(session.zone_transfer, "initial_login", True):
                pass
            elif meta.get("difficulty"):
                cs.difficulty = str(meta["difficulty"])
            cs.reaper_xp = int(meta.get("reaper_xp", cs.reaper_xp))
            cs.reaper_points = int(meta.get("reaper_points", cs.reaper_points))
            cs.bind_zone = str(meta.get("bind_zone", cs.bind_zone))
            cs.trained_feats = list(meta.get("trained_feats", cs.trained_feats))
            cs.trained_skills = dict(meta.get("trained_skills", cs.trained_skills))
            cs.patron_favor = dict(meta.get("patron_favor", cs.patron_favor))
            cs.metamagic = set(meta.get("metamagic", cs.metamagic))
            if isinstance(meta.get("class_levels"), dict) and meta["class_levels"]:
                cs.class_levels = {str(k): int(v) for k, v in meta["class_levels"].items()}
            if isinstance(meta.get("trained_enh_nodes"), dict):
                cs.trained_enh_nodes = {str(k): int(v) for k, v in meta["trained_enh_nodes"].items()}
            if isinstance(meta.get("trained_reaper_nodes"), dict):
                cs.trained_reaper_nodes = {str(k): int(v) for k, v in meta["trained_reaper_nodes"].items()}
            if isinstance(meta.get("slotted_augments"), dict):
                cs.slotted_augments = {str(k): list(v) for k, v in meta["slotted_augments"].items()}
            if isinstance(meta.get("past_lives"), dict):
                cs.past_lives = {str(k): int(v) for k, v in meta["past_lives"].items()}
            if isinstance(meta.get("wilderness_slayers"), dict):
                cs.wilderness_slayers = {str(k): int(v) for k, v in meta["wilderness_slayers"].items()}
            if isinstance(meta.get("active_stances"), list):
                cs.active_stances = {str(s) for s in meta["active_stances"]}
            if isinstance(meta.get("sentient_filigrees"), list):
                cs.sentient_filigrees = [(str(x[0]), bool(x[1])) for x in meta["sentient_filigrees"] if len(x) >= 2]
            if isinstance(meta.get("crafted_items"), dict):
                cs.crafted_items = dict(meta["crafted_items"])
            if isinstance(meta.get("known_spells"), dict):
                cs.known_spells = {str(k): list(v) for k, v in meta["known_spells"].items()}
            if isinstance(meta.get("prepared_spells"), dict):
                cs.prepared_spells = {str(k): list(v) for k, v in meta["prepared_spells"].items()}
            cs.recalculate_vitals()
        subs: list[bytes] = []

        # Restore inventory objects before sending their equipment and appearance updates.
        existing_items = {did: iid for iid, (did, _) in cs.registered_items.items()}
        equip_actions: list[tuple[int, bytes]] = []
        for item in load_character_inventory(char_iid):
            did = item["item_did"]
            equipped_slot = item["equipped_slot"]
            item_iid = existing_items.get(did) if equipped_slot else None
            if item_iid is None:
                item_iid = store_item_iid(cs.store_items_delivered)
                item_subs = build_store_delivery(
                    cs,
                    did,
                    char_iid,
                    turbine_server_time(),
                    item_name=item["name"],
                    price=item["price"],
                    slot_id=item.get("slot_id") or None,
                )
                if not item_subs:
                    continue
                subs.extend(item_subs)
            if equipped_slot == "main_hand":
                equip_actions.append((0x70002530, item_iid))
            elif equipped_slot == "ammo":
                equip_actions.append((0x700056D5, item_iid))
        subs.extend(cs.apply_equip_actions(char_iid, equip_actions))

        # 2) Restore saved trained enhancements & AP spent
        saved_enh = load_character_enhancements(char_iid)
        if saved_enh:
            subs.extend(cs.restore_enhancements(saved_enh))

        # 3) Restore saved quest journal states
        for qdid, qrow in load_character_quests(char_iid).items():
            qspec = lookup_quest_spec(qdid)
            if qspec is not None:
                subs.extend(build_quest_journal_subs(cs, qspec, qrow["status"], qrow["completions"]))

        if not subs:
            return []
        out: list[bytes] = []
        for i in range(0, len(subs), 8):
            out.append(pack_combat_sub_objects(session, subs[i : i + 8]))
        return out

    def _bank_command(self, session: "TurbineSession", cs, text: str) -> list[bytes]:
        """`!bank`/`!sharedbank` list vault items; `!deposit`/`!sdeposit` store; `!withdraw`/`!swithdraw` retrieve."""
        from .bank_rpc import deposit_backpack_item, withdraw_bank_item
        from .ddo_login_flow import load_bank_items
        from .store_delivery import remove_item_sub_object
        from .world_combat import build_server_chat_packet, pack_combat_sub_objects

        def say(line: str) -> bytes:
            return build_server_chat_packet(session, line, seq_u16=cs.next_chat_seq(), msg_counter=cs.next_msg_seq())

        if session.zone_transfer is None:
            return [say("[Bank] Enter the world before using your bank vault.")]
        char_iid = session.zone_transfer.char_iid
        low = text.strip().lower()
        is_shared = low.startswith(("!sharedbank", "/sharedbank", "!sdeposit ", "/sdeposit ", "!swithdraw ", "/swithdraw "))
        tab_group = 2 if is_shared else 1
        vault_label = "Shared Bank" if is_shared else "Kundarak Vault"
        if low in ("!bank open", "/bank open"):
            from .bank_rpc import build_open_bank_packet

            return [
                build_open_bank_packet(session, cs),
                say("[Bank] Opening native Kundarak Bank window."),
            ]
        if low in ("!bank", "/bank", "!sharedbank", "/sharedbank"):
            items = load_bank_items(char_iid, tab_group=tab_group)
            if not items:
                hint = "!sdeposit" if is_shared else "!deposit"
                return [say(f"[Bank] Your {vault_label} is empty. Say {hint} <#|name> to store a backpack item.")]
            lines = [f"[Bank] {vault_label} ({len(items)} item(s)):"]
            for idx, it in enumerate(items, 1):
                item_label = it["name"] or f"Item 0x{it['item_did']:08X}"
                lines.append(f"  {idx}. {item_label} (value {it['price']} gp)")
            return [say(ln) for ln in lines]
        if low.startswith(("!deposit ", "/deposit ", "!sdeposit ", "/sdeposit ")):
            query = text.split(None, 1)[1].strip()
            item = cs.find_backpack_item(query)
            if item is None:
                return [say(f"[Bank] Couldn't deposit {query!r} (not found or currently equipped). Say !inv to view items.")]
            iid, item_did, item_name, price = item
            if not deposit_backpack_item(session, cs, iid, item_did, item_name, price, tab_group=tab_group):
                return [say("[Bank] Could not save the deposit. The item is still in your backpack.")]
            return [
                pack_combat_sub_objects(session, [remove_item_sub_object(cs, iid)]),
                say(f"[Bank] Deposited {item_name} into your {'Shared Bank' if is_shared else 'Kundarak vault'}."),
            ]
        if low.startswith(("!withdraw ", "/withdraw ", "!swithdraw ", "/swithdraw ")):
            query = text.split(None, 1)[1].strip()
            items = load_bank_items(char_iid, tab_group=tab_group)
            chosen = None
            if query.isdigit():
                idx = int(query) - 1
                if 0 <= idx < len(items):
                    chosen = items[idx]
            else:
                ql = query.lower()
                for it in items:
                    if ql in (it["name"] or "").lower():
                        chosen = it
                        break
            if chosen is None:
                return [say(f"[Bank] No banked item matching {query!r}. Say {'!sharedbank' if is_shared else '!bank'} to view your vault.")]
            subs = withdraw_bank_item(session, cs, chosen, tab_group=tab_group)
            if not subs:
                return [say(f"[Bank] Couldn't withdraw {query!r}. The item is still in your vault.")]
            return [
                pack_combat_sub_objects(session, subs),
                say(f"[Bank] Withdrew {chosen['name']} into your backpack."),
            ]
        return []

    def _handle_quest_giver(self, session: "TurbineSession", cs, qspec) -> list[bytes]:
        """Bestow a quest, check progress, or open its end-reward offer (`0x86F6/0x01`)."""
        from .ddo_login_flow import load_character_quests, save_character_quest
        from .quest_rewards import (
            QUEST_STATUS_COMPLETED,
            QUEST_STATUS_UNDERWAY,
            build_quest_bestow_subs,
            build_reward_offer,
        )
        from .world_combat import build_server_chat_packet, pack_combat_sub_objects

        if session.zone_transfer is None:
            return []
        char_iid = session.zone_transfer.char_iid
        qrow = load_character_quests(char_iid).get(qspec.quest_did)
        if qrow is not None and qrow["status"] == QUEST_STATUS_COMPLETED and not qrow["reward_claimed"]:
            offer, subs = build_reward_offer(cs, qspec, char_iid, turbine_server_time())
            session.pending_reward_offer = offer
            return [pack_combat_sub_objects(session, subs)]
        if qrow is not None and qrow["status"] == QUEST_STATUS_UNDERWAY:
            return [
                build_server_chat_packet(
                    session,
                    f"[Quest] {qspec.bestower_name}: {qspec.name} is underway! Enter via !tp {qspec.dungeon_slug} and return when done.",
                    seq_u16=cs.next_chat_seq(),
                    msg_counter=cs.next_msg_seq(),
                )
            ]
        completions = qrow["completions"] if qrow is not None else 0
        save_character_quest(char_iid, qspec.quest_did, QUEST_STATUS_UNDERWAY, completions=completions, reward_claimed=0)
        subs = build_quest_bestow_subs(cs, qspec, completions=completions)
        return [pack_combat_sub_objects(session, subs)]

    def _claim_pending_reward(
        self,
        session: "TurbineSession",
        cs,
        *,
        item_iid: Optional[bytes] = None,
        index_1based: Optional[int] = None,
    ) -> list[bytes]:
        """Deliver the chosen quest end-reward, complete the quest (`0x83B5/0x73`), and persist state."""
        from .ddo_login_flow import load_character_quests, save_character_quest
        from .quest_rewards import (
            GROTTO_QUEST, QUEST_STATUS_COMPLETED, build_quest_complete_subs, build_quest_journal_subs, build_rpc_sub_object,
        )
        from .store_delivery import build_store_delivery, store_item_iid
        from .world_combat import build_server_chat_packet, pack_combat_sub_objects

        offer = session.pending_reward_offer
        if offer is None or session.zone_transfer is None:
            return [
                build_server_chat_packet(
                    session,
                    "[Quest Reward] You have no open quest reward offer right now.",
                    seq_u16=cs.next_chat_seq(),
                    msg_counter=cs.next_msg_seq(),
                )
            ]
        chosen = None
        is_grotto = offer.quest == GROTTO_QUEST
        if index_1based is not None and 1 <= index_1based <= len(offer.offered_items):
            chosen = offer.offered_items[index_1based - 1][1]
        else:
            want_iid = item_iid or offer.selected_item_iid
            if want_iid:
                for oiid, ch in offer.offered_items:
                    if oiid[:8] == want_iid[:8]:
                        chosen = ch
                        break
            if chosen is None and offer.offered_items and not is_grotto:
                chosen = offer.offered_items[0][1]
        if chosen is None:
            return []

        char_iid = session.zone_transfer.char_iid
        qrow = load_character_quests(char_iid).get(offer.quest.quest_did)
        if is_grotto and (session.quest_runner is None or not session.quest_runner.awaiting_grotto_reward
                          or (qrow is not None and qrow["reward_claimed"])):
            return []
        iid = store_item_iid(cs.store_items_delivered)
        subs = build_store_delivery(
            cs, chosen.item_did, char_iid, turbine_server_time(), item_name=chosen.name, price=chosen.price,
        )
        if not subs:
            return []
        if is_grotto:
            from .ddo_login_flow import save_quest_reward_claim

            item = next(item for item in cs.inventory_snapshot() if item["item_iid"] == iid)
            completions = save_quest_reward_claim(char_iid, offer.quest.quest_did, item)
            if completions is None:
                cs.registered_items.pop(iid, None)
                cs.backpack_slots.pop(item["slot_id"], None)
                cs.item_prices.pop(iid, None)
                return []
        else:
            completions = (qrow["completions"] if qrow is not None else 0) + 1
            save_character_quest(
                char_iid, offer.quest.quest_did, QUEST_STATUS_COMPLETED, completions=completions, reward_claimed=1,
            )
            self._persist_inventory(session, cs)
        session.pending_reward_offer = None

        if is_grotto:
            subs.append(build_rpc_sub_object(cs.next_chat_seq(), 0x86F6, 0x02, offer.container_iid))
            subs.extend(build_quest_journal_subs(cs, offer.quest, QUEST_STATUS_COMPLETED, completions))
        else:
            subs.extend(build_quest_complete_subs(
                cs, offer.quest, completions=completions, container_iid=offer.container_iid,
            ))
        out = [pack_combat_sub_objects(session, subs)]
        if is_grotto:
            out.extend(self._quest_emit(session, session.quest_runner.on_grotto_reward_claim(time.time())))
        out.append(
            build_server_chat_packet(
                session,
                f"[Quest Reward] Claimed {chosen.name} for completing {offer.quest.name} (completions: {completions})!",
                seq_u16=cs.next_chat_seq(),
                msg_counter=cs.next_msg_seq(),
            )
        )
        return out

    def _vendor_command(self, session, cs, text: str) -> list[bytes]:
        """`!shop` lists stock (with Haggle pricing); `!buy <n|name>` buys; `!sell <n|name>` sells; `!repair` repairs."""
        from .skills import compute_skill_bonus, haggle_buy_price
        from .vendors import StockItem, Vendor, stock_lines, vendor_for
        from .world_combat import _stream_created_dids, build_server_chat_packet, pack_combat_sub_objects

        def say(line: str) -> bytes:
            return build_server_chat_packet(session, line, seq_u16=cs.next_chat_seq(), msg_counter=cs.next_msg_seq())

        low = text.strip().lower()
        if low in ("!repair", "/repair"):
            cost = max(5, len(getattr(cs, "equipped_slots", {})) * 10)
            if cs.gold < cost:
                return [say(f"[Repair] Repairing your gear costs {cost} gp; you have {cs.gold} gp.")]
            cs.gold -= cost
            if session.zone_transfer is not None:
                from .ddo_login_flow import update_roster_progress

                update_roster_progress(session.zone_transfer.char_iid, cs.level, cs.xp, cs.gold)
            return [say(f"[Repair] All equipped items repaired to 100% durability for {cost} gp ({cs.gold} gp left).")]

        target_key = bytes(session.active_target_iid or b"")
        did = _stream_created_dids(cs.zone_slug).get(target_key) or cs.spawn_names.get(target_key[:8], (0, ""))[0]
        vendor = vendor_for(did) if did else None
        if (vendor is None or not vendor.stock) and low in ("!shop", "/shop"):
            vendor = Vendor(
                template=did or 0,
                name="General Goods Merchant",
                stock=[
                    StockItem(0x700033FA, "Potion of Cure Light Wounds", 99, 25, 25),
                    StockItem(0x700033FB, "Potion of Cure Moderate Wounds", 99, 60, 60),
                    StockItem(0x700033FB, "Potion of Heroism", 99, 80, 80),
                    StockItem(0x7000B7F1, "Ember Longsword", 10, 60, 60),
                    StockItem(0x7000B7DE, "Bracers of Assistance", 10, 75, 75),
                ],
            )
        if vendor is None or not vendor.stock:
            return [say("[Shop] Select a vendor first (click them), then say !shop, !buy, !sell, or !repair.")]
        haggle = compute_skill_bonus(
            "Skill_Haggle", cs.class_name, cs.level, cs.effective_ability("CHA"),
            custom_ranks=getattr(cs, "trained_skills", None) or None,
        ) or 0
        if low == "!shop":
            return [say(line) for line in stock_lines(vendor)]
        if low.startswith("!sell "):
            query = text.split(None, 1)[1].strip()
            sold = cs.sell_item(query, haggle_bonus=haggle)
            if sold is None:
                return [say(f"[Shop] Couldn't sell {query!r} (not found or currently equipped). Say !inv to view items.")]
            sold_iid, sname, payout = sold
            out: list[bytes] = []
            if session.zone_transfer is not None:
                from .ddo_login_flow import update_roster_progress
                from .store_delivery import remove_item_sub_object

                out.append(pack_combat_sub_objects(session, [remove_item_sub_object(cs, sold_iid)]))
                update_roster_progress(session.zone_transfer.char_iid, cs.level, cs.xp, cs.gold)
                self._persist_inventory(session, cs)
            out.append(say(f"[Shop] Sold {sname} to {vendor.name} for {payout} gp ({cs.gold} gp total)."))
            return out
        item = vendor.find(text.split(None, 1)[1])
        if item is None:
            return [say(f"[Shop] {vendor.name} doesn't sell {text.split(None, 1)[1]!r}. Say !shop for the list.")]
        final_price = haggle_buy_price(item.price, haggle) if haggle > 0 else item.price
        if cs.gold < final_price:
            return [say(f"[Shop] {item.name} costs {final_price} gp; you have {cs.gold} gp.")]
        out: list[bytes] = []
        if session.zone_transfer is not None:
            from .store_delivery import build_store_delivery

            subs = build_store_delivery(
                cs,
                item.template,
                session.zone_transfer.char_iid,
                turbine_server_time(),
                item_name=item.name,
                price=final_price,
            )
            if not subs:
                return [say(f"[Shop] Couldn't make {item.name}.")]
            out.append(pack_combat_sub_objects(session, subs))
        cs.gold -= final_price
        if session.zone_transfer is not None:
            from .ddo_login_flow import update_roster_progress

            update_roster_progress(session.zone_transfer.char_iid, cs.level, cs.xp, cs.gold)
            self._persist_inventory(session, cs)
        out.append(say(f"[Shop] Bought {item.name} from {vendor.name} for {final_price} gp ({cs.gold} gp left). It's in your backpack."))
        return out

    def _apply_store_effect(self, session, cs, eff: str, val: int, iname: str, has_item: bool = False) -> list[bytes]:
        """Apply a store item's effect (tome stats, XP, gold, rest, teleport) to the live character."""
        from .ddo_login_flow import update_roster_progress
        from .world_combat import build_server_chat_packet

        replies: list[bytes] = []
        item_did = has_item
        if eff == "supreme_tome":
            for ab in cs.abilities:
                cs.abilities[ab] += max(1, val)
            cs.max_hp += max(1, val) * 4
            cs.hp = cs.max_hp
            if cs.max_sp > 0:
                cs.max_sp += max(1, val) * 15
                cs.sp = cs.max_sp
            cs.attack_bonus += max(1, val // 2)
            replies.append(cs.build_player_stats_sync_packet(session))
            replies.append(
                build_server_chat_packet(
                    session,
                    f"You used {iname}: all abilities +{val}, HP {cs.max_hp}, SP {cs.max_sp}.",
                    seq_u16=cs.next_chat_seq(),
                    msg_counter=cs.next_msg_seq(),
                )
            )
        elif eff.startswith("tome_"):
            ab_key = eff.split("_", 1)[1].upper()
            if ab_key in cs.abilities:
                cs.abilities[ab_key] += max(1, val)
            replies.append(cs.build_player_stats_sync_packet(session))
            replies.append(
                build_server_chat_packet(
                    session,
                    f"You used {iname}: {ab_key} is now {cs.abilities.get(ab_key, 10)}.",
                    seq_u16=cs.next_chat_seq(),
                    msg_counter=cs.next_msg_seq(),
                )
            )
        elif eff == "rest":
            replies.extend(cs.build_rest_packets(session))
        elif eff == "xp":
            cs.xp += cs.scale_xp(max(100, val))
            cs.check_level_ups()
            if session.zone_transfer is not None:
                update_roster_progress(
                    session.zone_transfer.char_iid, cs.level, cs.xp, cs.gold
                )
            replies.append(cs.build_player_stats_sync_packet(session))
            replies.append(
                build_server_chat_packet(
                    session,
                    f"[DDO Store] Used {iname}! +{val} XP (Level {cs.level}, Total XP {cs.xp})!",
                    seq_u16=cs.next_chat_seq(),
                    msg_counter=cs.next_msg_seq(),
                )
            )
        elif eff == "gold":
            cs.gold += max(100, val)
            if session.zone_transfer is not None:
                update_roster_progress(
                    session.zone_transfer.char_iid, cs.level, cs.xp, cs.gold
                )
            replies.append(
                build_server_chat_packet(
                    session,
                    f"[DDO Store] Delivered {iname}! +{val} gp (Total {cs.gold} gp).",
                    seq_u16=cs.next_chat_seq(),
                    msg_counter=cs.next_msg_seq(),
                )
            )
        elif eff.startswith("tp_"):
            from .ddo_world_flow import GROTTO_DUNGEON_SLUG

            tp_slug = eff[3:]
            if tp_slug == "the_grotto":
                tp_slug = GROTTO_DUNGEON_SLUG
            with self._state_lock:
                self.pending_teleport_slug = tp_slug
            replies.append(
                build_server_chat_packet(
                    session,
                    f"[DDO Store] Activated {iname} -> Teleporting!",
                    seq_u16=cs.next_chat_seq(),
                    msg_counter=cs.next_msg_seq(),
                )
            )
        else:
            replies.append(
                build_server_chat_packet(
                    session,
                    f"[DDO Store] Delivered {iname} to {cs.player_name}'s backpack (0 DP — Offline Store)!"
                    if item_did
                    else f"[DDO Store] Delivered {iname} to {cs.player_name} (0 DP — Offline Store)!",
                    seq_u16=cs.next_chat_seq(),
                    msg_counter=cs.next_msg_seq(),
                )
            )
        return replies

    def _quest_emit(self, session: "TurbineSession", events: Any) -> list[bytes]:
        """Turn quest-script events (captured responses + XP) into packets for `session`."""
        if not events or session.zone_transfer is None or session.combat_state is None:
            return []
        from .ddo_world_flow import build_npc_script_entry_packet

        cs = session.combat_state
        pkts: list[bytes] = []
        if "chest" in events.completed and cs.zone_slug == "the_grotto_dungeon":
            pkts.extend(self._open_grotto_chest(session, include_items=True))
        if events.dialogue:
            from .ddo_world_flow import build_npc_dialogue_packets

            npc_iid, body = events.dialogue
            pkts.extend(build_npc_dialogue_packets(session, session.zone_transfer, npc_iid, body, cs))
        if events.reward_offer and cs.zone_slug == "the_grotto_dungeon":
            from .ddo_login_flow import load_character_quests
            from .quest_rewards import GROTTO_QUEST, build_rpc_sub_object, grotto_reward_offer
            from .world_combat import pack_combat_sub_objects

            char_iid = session.zone_transfer.char_iid
            qrow = load_character_quests(char_iid).get(GROTTO_QUEST.quest_did)
            if qrow is None or not qrow["reward_claimed"]:
                if session.pending_reward_offer is None:
                    offer, entries = grotto_reward_offer(char_iid)
                    session.pending_reward_offer = offer
                    for entry in entries:
                        pkt = build_npc_script_entry_packet(session, session.zone_transfer, entry, combat_state=cs)
                        if pkt is not None:
                            pkts.append(pkt)
                offer = session.pending_reward_offer
                if offer.quest == GROTTO_QUEST:
                    rpc = build_rpc_sub_object(cs.next_chat_seq(), 0x86F6, 0x01, bytes(4) + offer.container_iid)
                    pkts.append(pack_combat_sub_objects(session, [rpc]))
        if "cellimas_intro" in events.completed and cs.zone_slug == "the_grotto_dungeon":
            from .ddo_login_flow import load_character_quests, save_character_quest
            from .quest_rewards import GROTTO_QUEST, QUEST_STATUS_UNDERWAY

            char_iid = session.zone_transfer.char_iid
            if GROTTO_QUEST.quest_did not in load_character_quests(char_iid):
                save_character_quest(char_iid, GROTTO_QUEST.quest_did, QUEST_STATUS_UNDERWAY)
        if cs.zone_slug == "the_grotto_dungeon" and events.completed:
            from .store_delivery import build_store_delivery, remove_item_sub_object, store_item_iid
            from .water import GROTTO_SILVER_KEY_DID
            from .world_combat import pack_combat_sub_objects

            item_subs = []
            if "key" in events.completed:
                item_iid = store_item_iid(cs.store_items_delivered)
                item_subs = build_store_delivery(
                    cs, GROTTO_SILVER_KEY_DID, session.zone_transfer.char_iid, turbine_server_time(),
                    item_name="Silver Key",
                )
                if item_subs:
                    session.grotto_key_iid = item_iid
            elif "unlock_exit" in events.completed and session.grotto_key_iid is not None:
                item_iid = session.grotto_key_iid
                item_subs = [remove_item_sub_object(cs, item_iid)]
                cs.registered_items.pop(item_iid, None)
                cs.backpack_slots = {slot: iid for slot, iid in cs.backpack_slots.items() if iid != item_iid}
                session.grotto_key_iid = None
            if item_subs:
                pkts.append(pack_combat_sub_objects(session, item_subs))
        for entry in events.entries:
            pkt = build_npc_script_entry_packet(session, session.zone_transfer, entry, combat_state=cs)
            if pkt is not None:
                pkts.append(pkt)
        if events.xp:
            from .ddo_login_flow import load_character_quests, save_character_quest, update_roster_progress
            from .ddo_world_flow import catalog_zone_slug
            from .live_rules import lookup_quest_rules, parse_difficulty
            from .protocol_ui_rpc import build_xp_popup_sub
            from .quest_rewards import QUEST_BY_SLUG, QUEST_STATUS_COMPLETED
            from .world_combat import build_server_chat_packet, pack_combat_sub_objects

            diff = parse_difficulty(getattr(cs, "difficulty", "normal"))
            quest_xp = cs.scale_xp(int(round(int(events.xp) * diff.xp_mult)))
            cs.xp += quest_xp
            cs.check_level_ups()
            update_roster_progress(session.zone_transfer.char_iid, cs.level, cs.xp, cs.gold)
            pkts.append(pack_combat_sub_objects(session, [build_xp_popup_sub(cs.next_chat_seq(), max(1, quest_xp))]))
            pkts.append(cs.build_player_stats_sync_packet(session))
            qspec = QUEST_BY_SLUG.get(catalog_zone_slug(cs.zone_slug))
            reward_hint = ""
            if qspec is not None:
                qrow = load_character_quests(session.zone_transfer.char_iid).get(qspec.quest_did)
                comps = qrow["completions"] if qrow is not None else 0
                save_character_quest(
                    session.zone_transfer.char_iid,
                    qspec.quest_did,
                    QUEST_STATUS_COMPLETED,
                    completions=comps,
                    reward_claimed=0,
                )
                qr = lookup_quest_rules(qspec.name)
                if qr is not None:
                    fav = qr.favor * diff.favor_mult
                    cs.patron_favor[qr.patron] = int(cs.patron_favor.get(qr.patron, 0)) + fav
                    self._persist_character_meta(session, cs)
                    reward_hint = f" +{fav} {qr.patron} favor! Return to {qspec.bestower_name} or type !reward to claim your end-reward!"
                else:
                    reward_hint = f" Return to {qspec.bestower_name} or type !reward to claim your end-reward!"
            pkts.append(
                build_server_chat_packet(
                    session,
                    f"[Quest] Adventure complete! +{quest_xp} XP (Total XP {cs.xp}, Level {cs.level}).{reward_hint}",
                )
            )
        if events.completed and not self.quiet:
            print(f"  [ZONE:QUEST] {', '.join(events.completed)} -> {session.quest_runner.status()}")
        return pkts

    def _open_grotto_chest(self, session: "TurbineSession", *, include_items: bool = False) -> list[bytes]:
        from .ddo_world_flow import build_npc_script_entry_packet
        from .grotto_followup import CHEST_IID, loot_offer
        from .quest_rewards import build_rpc_sub_object
        from .world_combat import pack_combat_sub_objects

        cs = session.combat_state
        replies = []
        if include_items:
            for entry in loot_offer(session.zone_transfer.char_iid, session.grotto_looted):
                pkt = build_npc_script_entry_packet(session, session.zone_transfer, entry, combat_state=cs)
                if pkt is not None:
                    replies.append(pkt)
        rpc = build_rpc_sub_object(cs.next_chat_seq(), 0x8412, 0x25, struct.pack("<I", 1) + CHEST_IID)
        replies.append(pack_combat_sub_objects(session, [rpc]))
        return replies

    def _take_grotto_chest_item(self, session: "TurbineSession", iid: bytes) -> list[bytes]:
        from .grotto_followup import take_loot
        from .world_combat import pack_combat_sub_objects

        if session.quest_runner is None or "chest" not in session.quest_runner.fired:
            return []
        cs = session.combat_state
        subs = take_loot(cs, session.zone_transfer.char_iid, iid, session.grotto_looted)
        if not subs:
            return []
        self._persist_inventory(session, cs)
        return [pack_combat_sub_objects(session, subs)]

    def _build_confirm_seq_raw20(
        self,
        session: TurbineSession,
        confirmed_seq: int,
        seq_num: int = 0,
        include_server_time: bool = False,
    ) -> bytes:
        """Build a raw20 ConfirmSequence (00 00 40 00) or ServerTime+ConfirmSeq (01 00 40 00) packet."""
        if include_server_time:
            body = struct.pack(">Id", confirmed_seq, turbine_server_time())
            action = bytes([0x01, 0x00, 0x40, 0x00])
        else:
            body = struct.pack(">I", confirmed_seq)
            action = ACTION_CONFIRM_SEQ
        hdr = TurbineHeader(
            session_id=session.server_id,
            data_length=len(body),
            action=action,
            sequence_number=seq_num,
            checksum=0,
            ack_nr=session.acknr_server,
        )
        session.packets_tx += 1
        return hdr.pack_raw20(body)

    def on_tick(self) -> list[tuple[str, tuple[str, int], bytes]]:
        """Timed work (called ~20x/sec by LocalUDPServer even when no packets arrive).

        - Flush batched ConfirmSequence packets (see CONFIRM_INTERVAL in handle_packet()).
        - Advance scripted NPC movement (Jeets' walk to camp) at real-time pace, so he keeps
          walking even while the player stands still and sends few packets.
        """
        out: list[tuple[str, tuple[str, int], bytes]] = []
        now = time.time()
        for session in list(self.sessions_by_id.values()):
            if not session.setup_complete:
                continue
            if session.confirm_pending and (now - session.last_confirm_ts) >= CONFIRM_INTERVAL:
                session.confirm_pending = False
                session.last_confirm_ts = now
                out.append(
                    (
                        session.channel,
                        session.endpoint,
                        self._build_confirm_seq_raw20(session, session.highest_client_seq, seq_num=0),
                    )
                )
            if (
                session.channel == "zone"
                and session.zone_spawn_done
                and session.combat_state is not None
            ):
                if session.talbron_escort is not None:
                    for packet in self._quest_emit(session, session.talbron_escort.poll(now)):
                        out.append((session.channel, session.endpoint, packet))
                stale_ack = session.combat_state.build_pending_physics_ack_if_stale(session, now)
                if stale_ack is not None:
                    out.append((session.channel, session.endpoint, stale_ack))
                # Monster AI: engaged monsters attack on their own timer / give up when left behind.
                try:
                    # Item uses whose progress bar has finished (a tome after "Reading..."): consume, apply.
                    for pkt in session.combat_state.due_skill_uses(session, now):
                        out.append((session.channel, session.endpoint, pkt))
                    for done_iid in session.combat_state.due_item_uses(now):
                        from .store_delivery import use_store_item
                        from .world_combat import pack_combat_sub_objects

                        used = use_store_item(session.combat_state, done_iid)
                        if used is not None:
                            (u_eff, u_val, u_name), rm_subs = used
                            out.append((session.channel, session.endpoint, pack_combat_sub_objects(session, rm_subs)))
                            for pkt in self._apply_store_effect(session, session.combat_state, u_eff, u_val, u_name, True):
                                out.append((session.channel, session.endpoint, pkt))
                    for mpkt in session.combat_state.tick(session, now):
                        out.append((session.channel, session.endpoint, mpkt))
                except Exception as exc:  # never let combat AI stall the server tick
                    if not self.quiet:
                        print(f"  [ZONE:COMBAT] Monster tick error: {exc!r}")
                if session.quest_runner is not None:
                    try:
                        runner = session.quest_runner
                        cs_q = session.combat_state
                        while cs_q.recent_kills:
                            kill_iid = cs_q.recent_kills.pop(0)
                            for qpkt in self._quest_emit(session, runner.on_kill(kill_iid.hex(), now)):
                                out.append((session.channel, session.endpoint, qpkt))
                            killed_mob = cs_q.monsters.get(kill_iid[:8])
                            m_nm = (killed_mob.name if killed_mob is not None else "") or cs_q.spawn_names.get(kill_iid[:8], (0, ""))[1]
                            if killed_mob is not None:
                                from .coop_world import share_party_kill

                                out.extend(share_party_kill(self.sessions_by_id.values(), session, m_nm, killed_mob.xp_reward, killed_mob.gold_reward))
                            rq = getattr(session, "reconstructed_quest", None)
                            if rq is not None and not rq.finished:
                                rev = rq.on_kill(m_nm)
                                if rev:
                                    from .protocol_ui_rpc import build_xp_popup_sub
                                    from .world_combat import build_server_chat_packet, pack_combat_sub_objects

                                    if rev.xp_awarded > 0:
                                        cs_q.xp += cs_q.scale_xp(rev.xp_awarded)
                                        cs_q.check_level_ups()
                                        out.append((session.channel, session.endpoint, pack_combat_sub_objects(session, [build_xp_popup_sub(cs_q.next_chat_seq(), rev.xp_awarded)])))
                                    for ln in rev.messages:
                                        out.append((session.channel, session.endpoint, build_server_chat_packet(session, ln, seq_u16=cs_q.next_chat_seq(), msg_counter=cs_q.next_msg_seq())))
                                    if rev.completed:
                                        for rpkt in self._finish_reconstructed_quest_rewards(session, cs_q, rq, rev):
                                            out.append((session.channel, session.endpoint, rpkt))
                                    elif rev.favor_awarded > 0 and rev.patron:
                                        cs_q.patron_favor[rev.patron] = int(cs_q.patron_favor.get(rev.patron, 0)) + rev.favor_awarded
                                        self._persist_character_meta(session, cs_q)
                        for qpkt in self._quest_emit(session, runner.poll(now)):
                            out.append((session.channel, session.endpoint, qpkt))
                    except Exception as exc:  # never let a script stall the server tick
                        if not self.quiet:
                            print(f"  [ZONE:QUEST] Script error: {exc!r}")
                elif session.combat_state.recent_kills:
                    try:
                        from .coop_world import share_party_kill
                        from .protocol_ui_rpc import build_xp_popup_sub
                        from .world_combat import build_server_chat_packet, pack_combat_sub_objects

                        cs_q = session.combat_state
                        rq = getattr(session, "reconstructed_quest", None)
                        while cs_q.recent_kills:
                            kill_iid = cs_q.recent_kills.pop(0)
                            killed_mob = cs_q.monsters.get(kill_iid[:8])
                            m_nm = (killed_mob.name if killed_mob is not None else "") or cs_q.spawn_names.get(kill_iid[:8], (0, ""))[1]
                            if killed_mob is not None:
                                out.extend(share_party_kill(self.sessions_by_id.values(), session, m_nm, killed_mob.xp_reward, killed_mob.gold_reward))
                            if rq is not None and not rq.finished:
                                rev = rq.on_kill(m_nm)
                                if rev:
                                    if rev.xp_awarded > 0:
                                        cs_q.xp += cs_q.scale_xp(rev.xp_awarded)
                                        cs_q.check_level_ups()
                                        out.append((session.channel, session.endpoint, pack_combat_sub_objects(session, [build_xp_popup_sub(cs_q.next_chat_seq(), rev.xp_awarded)])))
                                    for ln in rev.messages:
                                        out.append((session.channel, session.endpoint, build_server_chat_packet(session, ln, seq_u16=cs_q.next_chat_seq(), msg_counter=cs_q.next_msg_seq())))
                                    if rev.completed:
                                        for rpkt in self._finish_reconstructed_quest_rewards(session, cs_q, rq, rev):
                                            out.append((session.channel, session.endpoint, rpkt))
                                    elif rev.favor_awarded > 0 and rev.patron:
                                        cs_q.patron_favor[rev.patron] = int(cs_q.patron_favor.get(rev.patron, 0)) + rev.favor_awarded
                                        self._persist_character_meta(session, cs_q)
                    except Exception as exc:
                        if not self.quiet:
                            print(f"  [ZONE:QUEST] Reconstructed quest error: {exc!r}")
            if (
                session.channel == "zone"
                and session.pending_npc_script
                and session.zone_transfer is not None
                and now >= session.next_npc_script_ts
            ):
                from .ddo_world_flow import build_npc_script_entry_packet

                session.next_npc_script_ts = now + 0.24
                npc_entry = session.pending_npc_script.pop(0)
                npkt = build_npc_script_entry_packet(
                    session,
                    session.zone_transfer,
                    npc_entry,
                    combat_state=session.combat_state,
                )
                if npkt is not None:
                    out.append((session.channel, session.endpoint, npkt))
        # Co-Op: other players' avatars, their movement, and relayed chat.
        try:
            from .coop_world import coop_tick

            out.extend(coop_tick(self.sessions_by_id.values(), now))
        except Exception as exc:  # never let Co-Op sync stall the server tick
            if not self.quiet:
                print(f"  [COOP] Sync error: {exc!r}")
        if self.coop_outbound:
            out.extend(self.coop_outbound)
            self.coop_outbound = []
        return out

    def get_live_character_sheets(self) -> list[dict]:
        """Return live character sheet dicts for all active in-world UDP sessions."""
        out: list[dict] = []
        for s in self.sessions_by_id.values():
            cs = getattr(s, "combat_state", None)
            if cs is not None and getattr(s, "zone_transfer", None) is not None:
                d = cs.character_sheet_dict()
                d["session_id"] = s.session_id
                d["char_iid"] = s.zone_transfer.char_iid.hex()
                out.append(d)
        return out

    def get_active_sessions_snapshot(self) -> list[dict[str, object]]:
        """Return JSON-serializable state of active UDP World/Chat sessions for the dashboard."""
        out: list[dict[str, object]] = []
        for s in self.sessions_by_id.values():
            out.append(
                {
                    "channel": s.channel,
                    "session_id": s.session_id,
                    "endpoint": f"{s.endpoint[0]}:{s.endpoint[1]}",
                    "subscription": s.subscription,
                    "client_version": s.client_version,
                    "setup_complete": s.setup_complete,
                    "seq_server": s.seq_server,
                    "last_confirmed_server_seq": s.last_confirmed_server_seq,
                    "client_uptime_sec": round(s.client_uptime_sec, 2),
                    "packets_rx": s.packets_rx,
                    "packets_tx": s.packets_tx,
                    "active_zone": getattr(s.zone_transfer, "zone_slug", "") if s.zone_transfer else "",
                    "last_seen_ago_sec": round(max(0.0, time.time() - s.last_seen), 1),
                }
            )
        return out

    def handle_packet(
        self, rec, raw: bytes, sock, addr: tuple[str, int]
    ) -> Optional[bytes | list[bytes]]:
        """PacketHandler callback for LocalUDPServer."""
        hdr = TurbineHeader.unpack_unencrypted(raw)
        if hdr is None:
            # Post-handshake in-session packet!
            uncomp = None
            framing = "raw20"
            if len(raw) >= 20:
                rhdr = TurbineHeader.unpack_raw20(raw[:20])
                if rhdr is not None and rhdr.data_length == len(raw) - 20:
                    uncomp = (rhdr, raw[20:])
            if uncomp is None:
                uncomp = TurbineHeader.unpack_session_uncompressed(raw)
                framing = "sid+00"
            if uncomp is None and self.huffman_decoder is not None:
                dec = self.huffman_decoder.decompress(raw)
                if dec is not None and len(dec) >= 20:
                    dhdr = TurbineHeader.unpack_raw20(dec[:20])
                    if dhdr is not None and dhdr.data_length == len(dec) - 20:
                        uncomp = (dhdr, dec[20:])
                        framing = "huffman"

            if uncomp is not None:
                shdr, spayload = uncomp
                if framing == "huffman":
                    # Keep the decompressed packet in the capture log so sessions can be analysed
                    # later without client_general.dat (the raw C->S bytes are Huffman-compressed).
                    try:
                        rec.decoded_hex = dec[: 20 + shdr.data_length].hex()
                    except Exception:  # pragma: no cover - logging only
                        pass
                session = self._session_for(rec.channel, shdr.session_id, addr)
                uses_isaac = bool(shdr.action[3] & 0x02)
                xor_val = session.next_client_xor(shdr.sequence_number) if (session and uses_isaac) else 0
                expected_chk = turbine_header_checksum(
                    session_id=shdr.session_id,
                    data_length=shdr.data_length,
                    action=shdr.action,
                    sequence_number=shdr.sequence_number,
                    data_checksum=turbine_data_checksum(spayload),
                    ack_nr=shdr.ack_nr,
                    xor_value=xor_val,
                )
                if self.verbose:
                    print(
                        f"  [SESSION:{rec.channel.upper()}] {framing.upper()}! "
                        f"sid={shdr.session_id} action={shdr.action.hex()} seq={shdr.sequence_number} "
                        f"len={shdr.data_length} ack={shdr.ack_nr:#010x} "
                        f"chk_ok={expected_chk == shdr.checksum} (isaac={uses_isaac})"
                    )
                    if spayload:
                        print(f"    body ({len(spayload)}B): {spayload.hex()}")
                if session is None:
                    return None

                session.last_seen = time.time()
                session.packets_rx += 1

                # Optional headers (AC2 NetPacket order): PAK = confirmed sequence, then SERVER_SWITCH,
                # NAK, TIME_SYNC (f64), ECHO_REQUEST, ECHO_RESPONSE, FLOW. The sub-objects start after
                # all of them; reading only PAK + a fixed 12 bytes misplaced them whenever FLOW,
                # ECHO_RESPONSE or only one of TIME_SYNC / ECHO_REQUEST was present (FLOW alone is on
                # about a quarter of the live client's packets).
                from .ddo_world_flow import optional_header_length

                if (shdr.action[2] & 0x40) and len(spayload) >= 4:
                    session.last_confirmed_server_seq = struct.unpack_from(">I", spayload, 0)[0]
                if shdr.action[0] & 0x01:
                    ts_at = (4 if shdr.action[2] & 0x40 else 0) + (4 if shdr.action[2] & 0x01 else 0) + (8 if shdr.action[2] & 0x10 else 0)
                    if len(spayload) >= ts_at + 8:
                        session.client_uptime_sec = struct.unpack_from(">d", spayload, ts_at)[0]
                cursor = min(len(spayload), optional_header_length(shdr.action))
                # The client asks for the server's time with TIME_SYNC / ECHO_REQUEST.
                has_timesync = bool(shdr.action[0] & 0x03)
                if (shdr.action[3] & 0x04) and len(spayload) > cursor:
                    frags = parse_data_objects(spayload[cursor:])
                    if frags and self.verbose:
                        print(f"    [DATA:{rec.channel.upper()}] {len(frags)} fragment(s): {frags}")

                replies: list[bytes] = []
                # Handle RetransmitRequest (bit 0x10 in Action[2]): resend cached packet or next variant!
                if (shdr.action[2] & 0x10) and len(spayload) >= 8:
                    count = struct.unpack_from(">I", spayload, 0)[0]
                    for i in range(min(count, (len(spayload) - 4) // 4)):
                        missing_seq = struct.unpack_from(">I", spayload, 4 + i * 4)[0]
                        retry_idx = session.retransmit_counts.get(missing_seq, 0)
                        session.retransmit_counts[missing_seq] = retry_idx + 1
                        variants = session.sent_variants.get(missing_seq)
                        if variants and retry_idx < len(variants):
                            vname, vpkt = variants[retry_idx]
                            session.cache_sent(missing_seq, vpkt)
                            if not self.quiet:
                                print(f"  [SESSION:{rec.channel.upper()}] Trying seq={missing_seq} variant #{retry_idx+1}: {vname}")
                            replies.append(vpkt)
                        else:
                            cached = session.sent_packets.get(missing_seq)
                            if cached is not None:
                                if not self.quiet:
                                    print(f"  [SESSION:{rec.channel.upper()}] Resending cached seq={missing_seq}")
                                replies.append(cached)
                            elif not self.quiet:
                                print(f"  [SESSION:{rec.channel.upper()}] Client requested missing seq={missing_seq} (not cached)")

                # Confirm client's sequence number (include ServerTime double when client sent TimeSync).
                #
                # The client answers every server packet almost instantly, so confirming every client
                # packet immediately created an endless ConfirmSequence ping-pong (~250 packets/sec per
                # channel, ~15,000 client packets per minute), which starved the single-threaded server
                # and made everything stutter. Instead we confirm the HIGHEST sequence seen at most every
                # CONFIRM_INTERVAL seconds; on_tick() flushes anything still pending.
                if shdr.sequence_number > 0:
                    session.acknr_server = (session.acknr_server + 0x00010000) & 0xFFFFFFFF
                    if shdr.sequence_number > session.highest_client_seq:
                        session.highest_client_seq = shdr.sequence_number
                    now_c = time.time()
                    if has_timesync or (now_c - session.last_confirm_ts) >= CONFIRM_INTERVAL:
                        session.last_confirm_ts = now_c
                        session.confirm_pending = False
                        replies.append(
                            self._build_confirm_seq_raw20(
                                session,
                                session.highest_client_seq,
                                seq_num=0,
                                include_server_time=has_timesync,
                            )
                        )
                    else:
                        session.confirm_pending = True

                # --- Live-verified DDO 2026 Application-Layer State Machine ---
                if self.send_login_sequence and self.login_profile == "ddo":
                    from .ddo_login_flow import (
                        allocate_next_char_iid,
                        build_chat_keepalive_pong,
                        build_ddo_character_roster_packets,
                        build_ddo_phase2_ready_ping,
                        build_ddo_phase3_charselect,
                        build_saved_roster_packets,
                        save_roster_character,
                    )
                    from .wire_properties import (
                        build_character_roster_34_payload,
                        parse_create_character_21,
                    )

                    if rec.channel == "world":
                        # Stage 1 -> 2: Client finished DAT verification burst (seq>=7) or confirmed seq>=6
                        if session.login_stage == 1 and (
                            ((shdr.action[3] & 0x04) and shdr.sequence_number >= 7)
                            or (session.last_confirmed_server_seq >= 6 and session.packets_rx >= 4)
                        ):
                            session.login_stage = 2
                            pkt7 = build_ddo_phase2_ready_ping(session)
                            if not self.quiet:
                                print("  [LOGIN:WORLD] Stage 1->2: Sending seq=7 (ClientLanguage + 0x17 Ready Ping)")
                            replies.append(pkt7)

                        # Stage 2 -> 3: Client echoed 0x17 Ready Ping -> Send WorldConfig (81 07) + CharSelect (36)!
                        if session.login_stage == 2 and b"\x00\x06\x17\x01\x00" in spayload:
                            session.login_stage = 3
                            p3 = build_ddo_phase3_charselect(session, store_url=self.store_url)
                            if not self.quiet:
                                print(
                                    f"  [LOGIN:WORLD] Stage 2->3: Client echoed 0x17! Sending {len(p3)} packets "
                                    f"(81 07 WorldConfig + 37 Sub + 36 Character Select + saved roster)!"
                                )
                            replies.extend(p3)

                        # Stage 3: Reassemble multi-fragment C->S `01 10` (e.g. `0x21` Create Character) and handle `0x23`!
                        if session.login_stage >= 3 and (shdr.action[3] & 0x04):
                            create_21_payload: Optional[bytes] = None
                            idx_mf = spayload.find(b"\x01\x10", cursor)
                            if idx_mf != -1 and idx_mf + 16 <= len(spayload):
                                sub = spayload[idx_mf:]
                                msg_id, fidx, fcnt, fch = struct.unpack_from("<HBBB", sub, 2)
                                if fch == 0x01 and 1 <= fcnt <= 32 and msg_id not in session.processed_c2s_msg_ids:
                                    if fidx == 0 and len(sub) >= 18:
                                        op = sub[14]
                                        if sub[15] & 0x80:
                                            flen = ((sub[15] & 0x7F) << 8) | sub[16]
                                            chunk = sub[18 : 18 + flen]
                                        else:
                                            flen = sub[15]
                                            chunk = sub[16 : 16 + flen]
                                        session.c2s_frag_meta[msg_id] = (fcnt, op)
                                        session.c2s_frag_buffers.setdefault(msg_id, {})[0] = chunk
                                    elif fidx > 0 and len(sub) >= 16:
                                        if sub[14] & 0x80:
                                            flen = ((sub[14] & 0x7F) << 8) | sub[15]
                                        else:
                                            flen = struct.unpack_from("<H", sub, 14)[0]
                                        chunk = sub[16 : 16 + flen]
                                        buf_map = session.c2s_frag_buffers.setdefault(msg_id, {})
                                        buf_map[fidx] = chunk
                                        if msg_id not in session.c2s_frag_meta:
                                            session.c2s_frag_meta[msg_id] = (fcnt, 0)

                                    meta = session.c2s_frag_meta.get(msg_id)
                                    buf_map = session.c2s_frag_buffers.get(msg_id, {})
                                    if meta and meta[1] == 0x21 and len(buf_map) >= meta[0]:
                                        session.processed_c2s_msg_ids.add(msg_id)
                                        create_21_payload = b"".join(buf_map[i] for i in range(meta[0]))
                                        session.c2s_frag_buffers.pop(msg_id, None)
                                        session.c2s_frag_meta.pop(msg_id, None)

                            # Fallback for single-fragment 0x21 (e.g. unit tests or tiny payloads)
                            if create_21_payload is None and idx_mf == -1:
                                idx_21 = spayload.find(b"\x00\x06\x21", cursor)
                                if idx_21 != -1 and idx_21 + 5 <= len(spayload):
                                    b_len = spayload[idx_21 + 3]
                                    if b_len & 0x80 and idx_21 + 6 <= len(spayload):
                                        create_21_payload = spayload[idx_21 + 6 :]
                                    else:
                                        create_21_payload = spayload[idx_21 + 4 :]

                            if create_21_payload is not None:
                                spec = parse_create_character_21(create_21_payload)
                                name_check = self._name_validator().validate_character_name(spec.name)
                                if not name_check.valid and not self.quiet:
                                    print(
                                        f"  [CHARGEN:WORLD] Name rule notice for {spec.name!r}: {name_check.reason} "
                                        f"(allowed in offline mode)"
                                    )
                                char_iid, session.next_char_id = allocate_next_char_iid(min_offset=session.next_char_id)
                                msg_id = session.next_roster_msg_id
                                session.next_roster_msg_id += 1
                                roster_blob = build_character_roster_34_payload(spec, char_iid=char_iid)
                                save_roster_character(
                                    subscription=session.subscription,
                                    char_iid=char_iid,
                                    spec=spec,
                                    roster_payload=roster_blob,
                                )
                                roster_pkts = build_ddo_character_roster_packets(
                                    session,
                                    char_name=spec.name,
                                    char_iid=char_iid,
                                    msg_id=msg_id,
                                    roster_payload=roster_blob,
                                )
                                if not self.quiet:
                                    print(
                                        f"  [CHARGEN:WORLD] C->S Create Character (0x21) name={spec.name!r} "
                                        f"species=0x{spec.species_enum:X} class={spec.class_name} "
                                        f"entity=0x{spec.entity_did:08X} gender=0x{spec.gender_enum:X} "
                                        f"apr_keys={len(spec.appearance_keys)} av_props={len(spec.appearance_scalars)} "
                                        f"-> Sending {len(roster_pkts)} dynamic Character Roster (0x34) packets!"
                                    )
                                replies.extend(roster_pkts)

                            # Character Delete (0x22): remove from SQLite `offline_roster`
                            idx_22 = spayload.find(b"\x00\x06\x22")
                            if idx_22 != -1 and idx_22 + 13 <= len(spayload):
                                from .ddo_login_flow import delete_roster_character

                                del_iid = spayload[idx_22 + 5 : idx_22 + 13]
                                deleted = delete_roster_character(del_iid)
                                if not self.quiet:
                                    print(
                                        f"  [CHARGEN:WORLD] C->S Delete Character (0x22) iid={del_iid.hex()} "
                                        f"deleted={deleted}"
                                    )

                            idx_23 = spayload.find(b"\x00\x06\x23\x09\x00")
                            if idx_23 != -1 and idx_23 + 13 <= len(spayload) and not session.entered_world:
                                req_iid_bytes = spayload[idx_23 + 5 : idx_23 + 13]
                                session.entered_world = True
                                from .ddo_login_flow import load_roster_character_by_iid
                                from .ddo_world_flow import (
                                    PendingZoneTransfer,
                                    build_enter_world_logon_packets,
                                )

                                char_info = load_roster_character_by_iid(req_iid_bytes) or {}
                                handoff_token = secrets.token_bytes(8)
                                transfer = PendingZoneTransfer(
                                    handoff_token=handoff_token,
                                    char_iid=req_iid_bytes,
                                    char_name=str(char_info.get("name", "Hero")),
                                    entity_did=int(char_info.get("entity_did", 0x70000212)),
                                    gender_enum=int(char_info.get("gender_enum", 0x1000)),
                                    subscription=session.subscription or "DDO_OFFLINE_SUB",
                                    class_did=int(char_info.get("class_did", 0x70000004)),
                                    roster_34_blob=char_info.get("roster_34_blob"),
                                    zone_slug=self.start_zone,
                                    initial_login=True,
                                    created_at=time.time(),
                                )
                                with self._state_lock:
                                    self._prune_zone_transfers()
                                    self.pending_zone_transfers[handoff_token[::-1]] = transfer
                                    self.last_zone_transfer = transfer
                                ew_pkts = build_enter_world_logon_packets(
                                    session,
                                    transfer=transfer,
                                    zone_ip=self.zone_ip_for(session),
                                    zone_port=self.zone_udp_port,
                                )
                                if not self.quiet:
                                    print(
                                        f"  [WORLD:ENTER] C->S Enter World (0x23) char={transfer.char_name!r} "
                                        f"iid={req_iid_bytes.hex()} entity=0x{transfer.entity_did:08X} "
                                        f"zone={transfer.zone_slug!r} -> Sending {len(ew_pkts)} Enter-World packets "
                                        f"+ Zone Handoff to {self.zone_bind_host}:{self.zone_udp_port}!"
                                    )
                                replies.extend(ew_pkts)

                    elif rec.channel == "zone":
                        # Live 3D Zone Instance loop (`:9001`):
                        # 0) Check for pending live Zone Teleport triggered from Web UI / API!
                        target_slug: Optional[str] = None
                        if session.zone_transfer is not None and self.is_local_player(session):
                            with self._state_lock:
                                if self.pending_teleport_slug:
                                    target_slug = self.pending_teleport_slug
                                    self.pending_teleport_slug = None
                        if target_slug and session.zone_transfer is not None:
                            from .ddo_world_flow import PendingZoneTransfer, build_zone_handoff_packet

                            prev_t = session.zone_transfer
                            new_token = secrets.token_bytes(8)
                            now_tp = time.time()
                            new_transfer = PendingZoneTransfer(
                                handoff_token=new_token,
                                char_iid=prev_t.char_iid,
                                char_name=prev_t.char_name,
                                entity_did=prev_t.entity_did,
                                gender_enum=prev_t.gender_enum,
                                subscription=prev_t.subscription,
                                class_did=getattr(prev_t, "class_did", 0x70000004),
                                roster_34_blob=prev_t.roster_34_blob,
                                zone_slug=target_slug,
                                initial_login=False,
                                created_at=now_tp,
                                difficulty=session.combat_state.difficulty if session.combat_state is not None else getattr(prev_t, "difficulty", "normal"),
                            )
                            with self._state_lock:
                                self._prune_zone_transfers(now_tp)
                                self.pending_zone_transfers[new_token[::-1]] = new_transfer
                                self.last_zone_transfer = new_transfer
                            tp_pkt = build_zone_handoff_packet(
                                session,
                                handoff_token=new_token,
                                zone_ip=self.zone_ip_for(session),
                                zone_port=self.zone_udp_port,
                            )
                            if not self.quiet:
                                print(
                                    f"  [ZONE:TELEPORT] Sending live Zone Handoff (00000802) -> "
                                    f"zone={target_slug!r} on {self.zone_bind_host}:{self.zone_udp_port}!"
                                )
                            replies.append(tp_pkt)

                        # 0b) Deliver any purchased Offline DDO Store items live to the active character!
                        drained_grants: list[dict[str, object]] = []
                        if session.combat_state is not None and self.is_local_player(session):
                            with self._state_lock:
                                if self.pending_store_grants:
                                    drained_grants = self.pending_store_grants
                                    self.pending_store_grants = []
                        if drained_grants and session.combat_state is not None:
                            from .ddo_login_flow import update_roster_progress
                            from .world_combat import (
                                build_server_chat_packet,
                            )

                            cs = session.combat_state
                            for item in drained_grants:
                                iname = str(item.get("name", "Store Item"))
                                eff = str(item.get("effect", "item"))
                                val = int(item.get("value", 0) or 0)
                                item_did = int(item.get("item_did", 0) or 0)
                                # Tomes are items: they go to the backpack and raise stats when used there.
                                tome_items: list[tuple[int, str, int, str]] = []
                                # Consumables (tomes, XP elixir, Rest of the Eladrin...) act when used from the inventory.
                                if (eff in ("supreme_tome", "xp", "rest") or eff.startswith("tome_")) and item_did:
                                    tome_items = [(item_did, eff, val, iname)]
                                if tome_items and session.zone_transfer is not None:
                                    from .store_delivery import build_store_delivery
                                    from .world_combat import pack_combat_sub_objects

                                    subs = []
                                    for t_did, t_eff, t_val, t_name in tome_items:
                                        subs += build_store_delivery(
                                            cs, t_did, session.zone_transfer.char_iid, turbine_server_time(),
                                            effect=(t_eff, t_val, t_name),
                                        )
                                    if subs:
                                        replies.append(pack_combat_sub_objects(session, subs))
                                    replies.append(
                                        build_server_chat_packet(
                                            session,
                                            f"[DDO Store] {iname} is in your backpack. Use it from your inventory.",
                                            seq_u16=cs.next_chat_seq(),
                                            msg_counter=cs.next_msg_seq(),
                                        )
                                    )
                                else:
                                    if item_did and session.zone_transfer is not None:
                                        from .store_delivery import build_store_delivery
                                        from .world_combat import pack_combat_sub_objects

                                        subs = build_store_delivery(
                                            cs, item_did, session.zone_transfer.char_iid, turbine_server_time()
                                        )
                                        if subs:
                                            replies.append(pack_combat_sub_objects(session, subs))
                                    replies.extend(self._apply_store_effect(session, cs, eff, val, iname, bool(item_did)))
                                if not self.quiet:
                                    print(f"  [STORE:DELIVER] Delivered {iname!r} (effect={eff}) live to {cs.player_name!r}!")

                        # 0c) Stream queued NPC walk/script packets at real-time ~0.24s/frame (~11.5s natural jog up to camp!)
                        if session.pending_npc_script and session.zone_transfer is not None:
                            now_walk = time.time()
                            if now_walk >= session.next_npc_script_ts:
                                from .ddo_world_flow import build_npc_script_entry_packet

                                session.next_npc_script_ts = now_walk + 0.24
                                npc_entry = session.pending_npc_script.pop(0)
                                npkt = build_npc_script_entry_packet(
                                    session,
                                    session.zone_transfer,
                                    npc_entry,
                                    combat_state=session.combat_state,
                                )
                                if npkt is not None:
                                    replies.append(npkt)

                        # 1) Stream remaining zone spawn batches cleanly as client confirms/heartbeats
                        if not session.zone_spawn_done and session.zone_transfer is not None:
                            from .ddo_world_flow import build_zone_stage_packets

                            session.zone_spawn_stage += 1
                            z_pkts, z_done = build_zone_stage_packets(
                                session,
                                transfer=session.zone_transfer,
                                stage=session.zone_spawn_stage,
                            )
                            session.zone_spawn_done = z_done
                            if z_pkts:
                                if not self.quiet:
                                    print(
                                        f"  [ZONE:{session.zone_transfer.zone_slug.upper()}] "
                                        f"Streaming stage {session.zone_spawn_stage}: "
                                        f"{len(z_pkts)} packets (done={z_done})"
                                    )
                                replies.extend(z_pkts)

                        # 1b) Once zone spawn completes, sync the player's REAL class HP/SP/abilities & welcome chat!
                        if (
                            session.zone_spawn_done
                            and not session.stats_synced
                            and session.combat_state is not None
                            and (shdr.action[3] & 0x04)
                        ):
                            session.stats_synced = True
                            sync_pkt = session.combat_state.build_player_stats_sync_packet(session)
                            if not self.quiet:
                                cs = session.combat_state
                                print(
                                    f"  [ZONE:STATS] Synced real stats for {cs.player_name!r} "
                                    f"({cs.class_name} HP={cs.hp}/{cs.max_hp} SP={cs.sp}/{cs.max_sp})"
                                )
                            replies.append(sync_pkt)
                            replies.extend(self._restore_persisted_character_state(session, session.combat_state))
                            # Zero-command automatic dungeon population & quest start for non-hub dungeons
                            if (
                                session.quest_runner is None
                                and getattr(session, "reconstructed_quest", None) is None
                                and session.zone_transfer is not None
                            ):
                                from .ddo_world_flow import catalog_zone_slug as _cat_z, is_shipwreck_shore_slug as _is_shore
                                from .dungeon_populator import populate_combat_state_encounters
                                from .quest_engine import _HUB_ZONE_SKIP, quest_for_zone

                                zc = _cat_z(session.zone_transfer.zone_slug)
                                if zc not in _HUB_ZONE_SKIP and not _is_shore(zc):
                                    auto_q = quest_for_zone(session.zone_transfer.zone_slug)
                                    if auto_q is not None:
                                        replies.extend(
                                            self._start_reconstructed_quest(session, session.combat_state, auto_q, auto_populate=True)
                                        )
                                    elif not any(m.alive for m in session.combat_state.monsters.values()):
                                        populate_combat_state_encounters(
                                            session.combat_state, theme_hint=session.zone_transfer.zone_slug
                                        )

                        # 2) Interactive gameplay hooks on `:9001` (Movement, Portals, Combat, Spells, Jeets, !tp/!rest)
                        if (shdr.action[3] & 0x04) and len(spayload) > cursor:
                            from .ddo_login_flow import update_roster_progress
                            from .ddo_world_flow import (
                                CAPTURED_BOLTS_DID,
                                CAPTURED_CROSSBOW_DID,
                                GROTTO_DUNGEON_SLUG,
                                catalog_zone_slug,
                                is_shipwreck_shore_slug,
                                JEETS_GRANT_AMMO_IID,
                                JEETS_GRANT_WEAPON_IID,
                                JEETS_SHIMIS_IID,
                                JEETS_WEAPON_GRANT_STEP,
                                PendingZoneTransfer,
                                resolve_jeets_weapon_choice,
                                build_jeets_dialogue_step_packets,
                                build_zone_handoff_packet,
                                parse_say_chat_message,
                                resolve_zone_alias,
                            )
                            from .world_combat import SLOT_BACKPACK_BASE, build_server_chat_packet
                            from .zone_importer import lookup_zone_portal

                            sub_body = spayload[cursor:]
                            now_ts = time.time()
                            combat_st = session.combat_state

                            def _trigger_zone_handoff(dest_slug: str, reason: str, difficulty: Optional[str] = None) -> None:
                                prev_t = session.zone_transfer
                                if prev_t is None:
                                    return
                                if dest_slug == "the_grotto":
                                    # Portals/triggers into "the_grotto" mean the dungeon, not the start beach.
                                    dest_slug = GROTTO_DUNGEON_SLUG
                                use_diff = difficulty or (combat_st.difficulty if combat_st is not None else getattr(prev_t, "difficulty", "normal"))
                                new_token = secrets.token_bytes(8)
                                new_transfer = PendingZoneTransfer(
                                    handoff_token=new_token,
                                    char_iid=prev_t.char_iid,
                                    char_name=prev_t.char_name,
                                    entity_did=prev_t.entity_did,
                                    gender_enum=prev_t.gender_enum,
                                    subscription=prev_t.subscription,
                                    class_did=getattr(prev_t, "class_did", 0x70000004),
                                    roster_34_blob=prev_t.roster_34_blob,
                                    zone_slug=dest_slug,
                                    initial_login=False,
                                    created_at=now_ts,
                                    difficulty=use_diff,
                                )
                                with self._state_lock:
                                    self._prune_zone_transfers(now_ts)
                                    self.pending_zone_transfers[new_token[::-1]] = new_transfer
                                    self.last_zone_transfer = new_transfer
                                if not self.quiet:
                                    print(f"  [ZONE:HANDOFF] {reason} -> Live Zone Handoff to {dest_slug!r}!")
                                if combat_st is not None:
                                    replies.append(
                                        build_server_chat_packet(
                                            session,
                                            f"[Zone] Traveling to {dest_slug.replace('_', ' ').title()}...",
                                            seq_u16=combat_st.next_chat_seq(),
                                            msg_counter=combat_st.next_msg_seq(),
                                        )
                                    )
                                replies.append(
                                    build_zone_handoff_packet(
                                        session, new_token, self.zone_ip_for(session), self.zone_udp_port
                                    )
                                )

                            # 2a) Live player movement (`03 40 02 ... 27`) -> Send `03 40 05 ... 75` Physics ACK once spawned!
                            if b"\x03\x40\x02" in sub_body and b"\x27" in sub_body:
                                session.world_move_packets += 1
                                if session.zone_spawn_done and combat_st is not None:
                                    phys_pkt = combat_st.handle_movement_packet(session, sub_body)
                                    if phys_pkt is not None:
                                        replies.append(phys_pkt)
                                        if is_shipwreck_shore_slug(combat_st.zone_slug) and session.jeets_dialogue_step > JEETS_WEAPON_GRANT_STEP:
                                            replies.extend(self._talk_to_talbron(session, combat_st, approach=True))
                                    if session.quest_runner is not None:
                                        replies.extend(
                                            self._quest_emit(
                                                session,
                                                session.quest_runner.on_position(
                                                    combat_st.pos_x, combat_st.pos_y, combat_st.pos_z, now_ts
                                                ),
                                            )
                                        )
                                if not self.quiet and (session.world_move_packets == 1 or session.world_move_packets % 100 == 0):
                                    pos_str = (
                                        f" pos=({combat_st.pos_x:.1f},{combat_st.pos_y:.1f},{combat_st.pos_z:.1f}) yaw=0x{combat_st.yaw_byte:02x}"
                                        if combat_st is not None
                                        else ""
                                    )
                                    print(
                                        f"  [ZONE:MOVE] Live player movement heartbeat #{session.world_move_packets} "
                                        f"({len(sub_body)}B){pos_str}"
                                    )

                            # 2b) Track targeted entity (`00 39 00 12 84` or `00 03 00 3b 8a`)
                            for tgt_sig in (b"\x00\x39\x00\x12\x84\x08\x00\x00\x00", b"\x00\x03\x00\x3b\x8a\x08\x00\x00\x00"):
                                t_idx = sub_body.find(tgt_sig)
                                if t_idx != -1 and t_idx + 17 <= len(sub_body):
                                    session.active_target_iid = sub_body[t_idx + 9 : t_idx + 17]
                                    if not self.quiet:
                                        print(f"  [ZONE:TARGET] Selected entity iid={session.active_target_iid.hex()}")

                            # Extract any interacted/used target IID from `64 8d <8B>` or `00 21 00 a9 83 ... <8B>`
                            used_iid = b""
                            p64_idx = sub_body.find(b"\x64\x8d")
                            if p64_idx != -1 and p64_idx + 10 <= len(sub_body):
                                cand = sub_body[p64_idx + 2 : p64_idx + 10]
                                if cand != b"\x00" * 8:
                                    used_iid = cand
                            if not used_iid:
                                a83_idx = sub_body.find(b"\x00\x21\x00\xa9\x83\x0c\x00\x00\x00")
                                if a83_idx != -1 and a83_idx + 21 <= len(sub_body):
                                    used_iid = sub_body[a83_idx + 13 : a83_idx + 21]
                            if used_iid and combat_st is not None and used_iid in getattr(combat_st, "item_effects", {}):
                                # Play the item's use action (a tome: "Reading..." for 10 s); the effect
                                # lands when the bar finishes (see the tick loop).
                                if session.zone_transfer is not None:
                                    replies.extend(combat_st.start_item_use(session, session.zone_transfer.char_iid, used_iid))
                                if not self.quiet:
                                    print(f"  [ZONE:ITEM] Using {combat_st.item_effects[used_iid][2]!r}")
                                used_iid = b""
                            if used_iid and combat_st is not None and session.zone_transfer is not None:
                                # Objects that need a skill (a trap's control panel, a lock): progress bar + check
                                replies.extend(combat_st.start_object_skill_use(session, session.zone_transfer.char_iid, used_iid))
                            if used_iid:
                                if session.quest_runner is not None:
                                    pos = (combat_st.pos_x, combat_st.pos_y, combat_st.pos_z) if combat_st is not None else None
                                    q_ev = session.quest_runner.on_use(used_iid.hex(), now_ts, position=pos)
                                    if q_ev.dialogue or session.quest_runner.has_conversation():
                                        session.last_talk_iid = used_iid
                                    replies.extend(self._quest_emit(session, q_ev))
                                if combat_st is not None and session.zone_transfer is not None:
                                    u_name = combat_st.spawn_names.get(used_iid[:8], (0, ""))[1]
                                    u_low = (u_name or "").lower()
                                    if "chest" in u_low and combat_st.zone_slug != "the_grotto_dungeon":
                                        replies.extend(combat_st.open_dynamic_chest(session, session.zone_transfer.char_iid, used_iid))
                                    elif "shrine" in u_low and combat_st.zone_slug != "the_grotto_dungeon":
                                        replies.extend(combat_st.build_rest_packets(session))
                                    rq = getattr(session, "reconstructed_quest", None)
                                    if rq is not None and not rq.finished and u_name:
                                        rev = rq.on_interact(u_name)
                                        if rev:
                                            from .protocol_ui_rpc import build_xp_popup_sub
                                            from .world_combat import pack_combat_sub_objects

                                            if rev.xp_awarded > 0:
                                                combat_st.xp += combat_st.scale_xp(rev.xp_awarded)
                                                combat_st.check_level_ups()
                                                replies.append(pack_combat_sub_objects(session, [build_xp_popup_sub(combat_st.next_chat_seq(), rev.xp_awarded)]))
                                            for ln in rev.messages:
                                                replies.append(build_server_chat_packet(session, ln, seq_u16=combat_st.next_chat_seq(), msg_counter=combat_st.next_msg_seq()))
                                            if rev.completed:
                                                replies.extend(self._finish_reconstructed_quest_rewards(session, combat_st, rq, rev))
                                            elif rev.favor_awarded > 0 and rev.patron:
                                                combat_st.patron_favor[rev.patron] = int(combat_st.patron_favor.get(rev.patron, 0)) + rev.favor_awarded
                                                self._persist_character_meta(session, combat_st)

                            chest_take = False
                            if combat_st is not None and combat_st.zone_slug == "the_grotto_dungeon":
                                from .grotto_followup import capture as grotto_capture

                                for loot_iid_hex in grotto_capture()["chest_items"]:
                                    loot_iid = bytes.fromhex(loot_iid_hex)
                                    if b"\x5a\x75\x2f\x25\x00\x70\x5f\xc1" + loot_iid in sub_body:
                                        chest_take = True
                                        replies.extend(self._take_grotto_chest_item(session, loot_iid))
                                    if b"\x00\x33\x00\x12\x84\x08\x00\x00\x00" + loot_iid in sub_body:
                                        replies.extend(self._take_grotto_chest_item(session, loot_iid))

                            # 2b-portal) Interactive Stormreach/Korthos Gate, Tavern Door & Dungeon Portal Lookup!
                            portal_triggered = False
                            if used_iid and session.zone_transfer is not None and used_iid != JEETS_SHIMIS_IID:
                                cur_slug = catalog_zone_slug(session.zone_transfer.zone_slug)
                                dest_slug = lookup_zone_portal(cur_slug, used_iid.hex())
                                portal_label = f"Portal {used_iid.hex()}"
                                if not dest_slug and combat_st is not None:
                                    from .world_portals import resolve_world_door_destination

                                    u_lbl = combat_st.spawn_names.get(used_iid[:8], (0, ""))[1]
                                    door_match = resolve_world_door_destination(cur_slug, used_iid, u_lbl)
                                    if door_match is not None:
                                        dest_slug, portal_label = door_match
                                if dest_slug:
                                    portal_triggered = True
                                    _trigger_zone_handoff(dest_slug, portal_label)

                            # 2c) Jeets Shimis interaction (`3ad517b004002a03` in Use `64 8d`, Interact `0x83A9`,
                            #     or the long-form `27 80 xx` interact frame). A dialogue-option click in the
                            #     same packet is handled by 2d) instead, so one packet never advances twice.
                            #     Ordinary short movement frames are ignored even if they carry Jeets' IID
                            #     (e.g. while he is targeted) -- that used to skip dialogue steps while walking.
                            jeets_triggered = False
                            dlg_click_present = b"\x00\x01\x00\x73\x85\x08\x00\x00\x00" in sub_body
                            mv_idx = sub_body.find(b"\x03\x40\x02")
                            long_interact_frame = (
                                mv_idx != -1
                                and mv_idx + 8 <= len(sub_body)
                                and sub_body[mv_idx + 5] == 0x27
                                and (sub_body[mv_idx + 6] & 0x80) != 0
                            )

                            def _is_jeets_iid(cand_iid: bytes) -> bool:
                                if not cand_iid:
                                    return False
                                if cand_iid[:8] == JEETS_SHIMIS_IID:
                                    return True
                                return (
                                    combat_st is not None
                                    and combat_st.spawn_names.get(cand_iid[:8], (0, ""))[0] == 0x7000B90A
                                )

                            talk_action_on_jeets = (
                                b"\x5a\x75\x1c\x35\x00\x70" in sub_body
                                and _is_jeets_iid(session.active_target_iid)
                            )
                            jeets_interact_attempt = (
                                not portal_triggered
                                and not dlg_click_present
                                and session.zone_transfer is not None
                                and (
                                    (
                                        JEETS_SHIMIS_IID in sub_body
                                        and (
                                            (b"\x64\x8d" + JEETS_SHIMIS_IID) in sub_body
                                            or b"\x00\x21\x00\xa9\x83" in sub_body
                                            or long_interact_frame
                                        )
                                    )
                                    or _is_jeets_iid(used_iid)
                                    or talk_action_on_jeets
                                )
                            )
                            if jeets_interact_attempt:
                                # Block fallthrough into generic `_start_npc_conversation` even during the
                                # double-click cooldown so Jeets' native dialogue is never overwritten.
                                jeets_triggered = True
                            if jeets_interact_attempt and (now_ts - session.jeets_last_talk_time) >= 1.5:
                                session.jeets_last_talk_time = now_ts
                                session.npc_conversation = None
                                session.last_talk_iid = JEETS_SHIMIS_IID
                                cur_step = session.jeets_dialogue_step
                                if cur_step <= 3 or cur_step >= 11:
                                    talk_step = 0
                                elif cur_step <= 6:
                                    talk_step = 4
                                else:
                                    talk_step = 7
                                j_pkts, _ = build_jeets_dialogue_step_packets(
                                    session,
                                    session.zone_transfer,
                                    step=talk_step,
                                    combat_state=combat_st,
                                )
                                if j_pkts:
                                    session.jeets_dialogue_step = talk_step + 1
                                    if not self.quiet:
                                        print(
                                            f"  [ZONE:NPC] Jeets Shimis interacted -> Sending dialogue step "
                                            f"{talk_step} ({len(j_pkts)} packets, renumbered!)!"
                                        )
                                    replies.extend(j_pkts)

                            # 2c-talk) Other NPCs with a conversation graph (npc_conversations.NPC_GRAPHS)
                            if (
                                not jeets_triggered
                                and not portal_triggered
                                and not dlg_click_present
                                and combat_st is not None
                                and session.zone_transfer is not None
                                and (now_ts - session.npc_talk_time) >= 1.5
                            ):
                                k_use = sub_body.find(b"\x64\x8d")
                                if k_use != -1 and k_use + 10 <= len(sub_body):
                                    talk_pkts = self._start_npc_conversation(session, combat_st, sub_body[k_use + 2 : k_use + 10])
                                    if talk_pkts:
                                        session.npc_talk_time = now_ts
                                        replies.extend(talk_pkts)

                            # 2c-equip) Live Weapon / Ammo Equip & Unequip (`5a 75 <action_did> 5f c1 <item_iid>`)
                            equip_triggered = False
                            if (
                                not portal_triggered
                                and combat_st is not None
                                and session.zone_transfer is not None
                                and b"\x5a\x75" in sub_body
                                and b"\x5f\xc1" in sub_body
                                and not chest_take
                            ):
                                eq_pkts = combat_st.handle_equip_actions(
                                    session,
                                    player_iid=session.zone_transfer.char_iid,
                                    sub_body=sub_body,
                                )
                                if eq_pkts:
                                    equip_triggered = True
                                    self._persist_inventory(session, combat_st)
                                    if not self.quiet:
                                        print(
                                            f"  [ZONE:EQUIP] Handled live equip/unequip action "
                                            f"(weapon={combat_st.weapon_name!r}) -> Sending {len(eq_pkts)} packet(s)!"
                                        )
                                    replies.extend(eq_pkts)

                            # 2c-combat) Live 3D Melee / Ranged Attack (`5a 75 b7 56 00 70` or attack `0x27` with target!)
                            if (
                                not portal_triggered
                                and not jeets_triggered
                                and combat_st is not None
                                and session.zone_transfer is not None
                                and b"\x5a\x75\xb7\x56\x00\x70" in sub_body
                            ):
                                # An equip action in the same packet owns the first `64 8d` target, so use
                                # the selected target for the attack instead of dropping the attack.
                                atk_target = (session.active_target_iid if equip_triggered else used_iid) or session.active_target_iid
                                if atk_target != JEETS_SHIMIS_IID:
                                    atk_pkts = combat_st.handle_attack(
                                        session,
                                        player_iid=session.zone_transfer.char_iid,
                                        target_iid=atk_target,
                                    )
                                    if atk_pkts:
                                        update_roster_progress(
                                            session.zone_transfer.char_iid,
                                            combat_st.level,
                                            combat_st.xp,
                                            combat_st.gold,
                                        )
                                        if not self.quiet:
                                            print(
                                                f"  [ZONE:COMBAT] Live attack vs {atk_target.hex()} -> "
                                                f"Sending {len(atk_pkts)} combat delta packet(s)!"
                                            )
                                        replies.extend(atk_pkts)
                                else:
                                    swing_pkts = combat_st.handle_free_swing(
                                        session,
                                        player_iid=session.zone_transfer.char_iid,
                                    )
                                    if swing_pkts:
                                        replies.extend(swing_pkts)

                            # 2c-action) Other actions the client asks for (search, rest, stances, spells, wands, ...):
                            # run the action script the live server ran so the client plays its animation/effects.
                            if (
                                not portal_triggered
                                and not jeets_triggered
                                and combat_st is not None
                                and session.zone_transfer is not None
                                and b"\x5a\x75" in sub_body
                            ):
                                is_cancel = b"\x10\x98\x96" in sub_body
                                in_conv = session.npc_conversation is not None or (
                                    session.quest_runner is not None and session.quest_runner.has_conversation()
                                )
                                for req_did in client_action_requests(sub_body):
                                    if req_did == 0x7000351C and in_conv:
                                        continue
                                    act_pkts = combat_st.handle_client_action(
                                        session,
                                        player_iid=session.zone_transfer.char_iid,
                                        requested=req_did,
                                        target_iid=session.active_target_iid,
                                        cancel=is_cancel,
                                    )
                                    if act_pkts:
                                        if not self.quiet:
                                            print(f"  [ZONE:ACTION] Action 0x{req_did:08X} -> {len(act_pkts)} packet(s)")
                                        replies.extend(act_pkts)

                            # 2c-quest) Client requests a recorded quest reacts to (taking chest loot, ...)
                            if session.quest_runner is not None:
                                replies.extend(self._quest_emit(session, session.quest_runner.on_request(sub_body, now_ts)))

                            # 2c-rpc) Objects & UI RPCs (`0x80BD`): parse EVERY RPC in the datagram so hover
                            # reports (`0x8653/0x01`) cannot mask Bank/Sort/Potion/Lock/Reward RPCs.
                            unhandled_rpcs = []
                            if b"\x80\xbd" in sub_body:
                                from .bank_rpc import handle_bank_rpc
                                from .client_rpc import find_all_rpcs, used_object
                                from .enhancements import enhancements_in
                                from .world_combat import pack_combat_sub_objects

                                for rpc in find_all_rpcs(sub_body):
                                    handled = False
                                    obj = used_object(rpc)
                                    if obj is not None:
                                        if session.quest_runner is not None:
                                            pos = (combat_st.pos_x, combat_st.pos_y, combat_st.pos_z) if combat_st is not None else None
                                            q_ev = session.quest_runner.on_use(obj.hex(), now_ts, position=pos)
                                            if q_ev.dialogue or session.quest_runner.has_conversation():
                                                session.last_talk_iid = obj
                                            replies.extend(self._quest_emit(session, q_ev))
                                        if rpc.interface == 0x879E and combat_st is not None:
                                            replies.extend(combat_st.build_rest_packets(session))
                                        handled = True
                                    # Native ERS Bank Window RPC (`0x895A`)
                                    if rpc.interface == 0x895A and combat_st is not None:
                                        if not self.quiet:
                                            print(f"  [ZONE:BANK] C->S {rpc.name} ({len(rpc.payload)}B)")
                                        replies.extend(handle_bank_rpc(session, combat_st, rpc))
                                        handled = True
                                    # Native Object Description (`0x8B26/0x0B -> 0x0D`) & Tooltip (`0x86CB/0x05 -> 0x04`)
                                    elif combat_st is not None and (rpc.interface, rpc.method) == (0x8B26, 0x0B) and len(rpc.payload) >= 4:
                                        from .protocol_ui_rpc import build_description_reply_sub

                                        req_did = struct.unpack_from("<I", rpc.payload, 0)[0]
                                        replies.append(pack_combat_sub_objects(session, [build_description_reply_sub(combat_st.next_chat_seq(), req_did)]))
                                        handled = True
                                    elif combat_st is not None and (rpc.interface, rpc.method) == (0x86CB, 0x05) and len(rpc.payload) >= 4:
                                        from .protocol_ui_rpc import build_tooltip_reply_sub

                                        req_did = struct.unpack_from("<I", rpc.payload, 0)[0]
                                        replies.append(pack_combat_sub_objects(session, [build_tooltip_reply_sub(combat_st.next_chat_seq(), req_did)]))
                                        handled = True
                                    elif (rpc.interface, rpc.method) == (0x86AA, 0x04):
                                        handled = True
                                    # Take item from dynamic dungeon chest (`0x8412/0x33`)
                                    elif (
                                        combat_st is not None
                                        and session.zone_transfer is not None
                                        and (rpc.interface, rpc.method) == (0x8412, 0x33)
                                        and len(rpc.payload) >= 8
                                        and combat_st.active_chest_loot
                                    ):
                                        taken_pkts = combat_st.take_dynamic_chest_item(
                                            session, session.zone_transfer.char_iid, rpc.payload[:8]
                                        )
                                        if taken_pkts:
                                            replies.extend(taken_pkts)
                                            self._persist_inventory(session, combat_st)
                                            handled = True
                                    # Live drag-and-drop inventory / equipment move (`Container.move_item` 0x8412/0x11)
                                    elif (
                                        combat_st is not None
                                        and (rpc.interface, rpc.method) == (0x8412, 0x11)
                                        and len(rpc.payload) >= 263
                                    ):
                                        from .quest_rewards import build_rpc_sub_object
                                        from .world_combat import (
                                            SLOT_BACKPACK_BASE,
                                            SLOT_EQUIP_AMMO,
                                            SLOT_EQUIP_WEAPON1,
                                            pack_combat_sub_objects,
                                        )

                                        mv_iid = rpc.payload[43:47] + rpc.payload[51:55]
                                        dest_slot = struct.unpack_from("<I", rpc.payload, 259)[0]
                                        if mv_iid != b"\x00" * 8 and (dest_slot & 0xC0000000):
                                            mv_subs: list[bytes] = []
                                            if dest_slot == SLOT_EQUIP_WEAPON1 and session.zone_transfer is not None:
                                                mv_subs.append(build_rpc_sub_object(combat_st.next_chat_seq(), 0x8B9C, 0x04, b"\x00\x00\x00\x00"))
                                                mv_subs.extend(
                                                    combat_st.apply_equip_actions(
                                                        session.zone_transfer.char_iid,
                                                        [(0x70002530, mv_iid[:8])],
                                                    )
                                                )
                                                mv_subs.append(build_rpc_sub_object(combat_st.next_chat_seq(), 0x83A1, 0x07, struct.pack("<I", 0x70003559)))
                                            elif dest_slot in (0x40000008, 0x40004000) and session.zone_transfer is not None:
                                                replies.extend(combat_st.equip_backpack_item(session, session.zone_transfer.char_iid, mv_iid[:8].hex()))
                                            elif dest_slot == SLOT_EQUIP_AMMO and session.zone_transfer is not None:
                                                mv_subs.append(build_rpc_sub_object(combat_st.next_chat_seq(), 0x8B9C, 0x04, b"\x00\x00\x00\x00"))
                                                mv_subs.extend(
                                                    combat_st.apply_equip_actions(
                                                        session.zone_transfer.char_iid,
                                                        [(0x700056D5, mv_iid[:8])],
                                                    )
                                                )
                                                mv_subs.append(build_rpc_sub_object(combat_st.next_chat_seq(), 0x83A1, 0x07, struct.pack("<I", 0x70003559)))
                                            elif (
                                                (dest_slot & SLOT_BACKPACK_BASE)
                                                and mv_iid[:8] in (combat_st.equipped_weapon_iid[:8], combat_st.equipped_ammo_iid[:8])
                                                and session.zone_transfer is not None
                                            ):
                                                mv_subs.extend(
                                                    combat_st.apply_equip_actions(
                                                        session.zone_transfer.char_iid,
                                                        [(0x70002544, mv_iid[:8])],
                                                    )
                                                )
                                                mv_subs.extend(combat_st.move_item_slot(mv_iid, dest_slot))
                                            else:
                                                mv_subs = combat_st.move_item_slot(mv_iid, dest_slot)
                                            for idx_m in range(0, len(mv_subs), 8):
                                                replies.append(pack_combat_sub_objects(session, mv_subs[idx_m : idx_m + 8]))
                                            self._persist_inventory(session, combat_st)
                                        handled = True
                                    # Live inventory sort (`Container.sort_inventory` 0x8412/0x41)
                                    elif combat_st is not None and (rpc.interface, rpc.method) == (0x8412, 0x41):
                                        sort_subs = combat_st.sort_backpack_items()
                                        if sort_subs:
                                            for idx_s in range(0, len(sort_subs), 8):
                                                replies.append(pack_combat_sub_objects(session, sort_subs[idx_s : idx_s + 8]))
                                            self._persist_inventory(session, combat_st)
                                        handled = True
                                    # Live healing potion use (`UseItem.use` 0x83A9/0x21)
                                    elif (
                                        combat_st is not None
                                        and (rpc.interface, rpc.method) == (0x83A9, 0x21)
                                        and len(rpc.payload) >= 12
                                    ):
                                        pot_iid = rpc.payload[4:12]
                                        replies.extend(combat_st.use_healing_potion(session, pot_iid))
                                        handled = True
                                    # Live item lock / unlock (`TimedUse.set_item_locked` 0x879E/0x01)
                                    elif (
                                        combat_st is not None
                                        and (rpc.interface, rpc.method) == (0x879E, 0x01)
                                        and len(rpc.payload) >= 12
                                    ):
                                        locked_flag = struct.unpack_from("<I", rpc.payload, 0)[0] != 0
                                        lock_iid = rpc.payload[4:12]
                                        if lock_iid != b"\x00" * 8:
                                            lock_subs = combat_st.set_item_locked(lock_iid, locked_flag)
                                            replies.append(pack_combat_sub_objects(session, lock_subs))
                                        handled = True
                                    # Quest end-reward selection (`0x8412/0x39`) & submission (`0x86F6/0x05`)
                                    elif (
                                        combat_st is not None
                                        and session.pending_reward_offer is not None
                                        and (rpc.interface, rpc.method) in ((0x8412, 0x39), (0x86F6, 0x05))
                                        and len(rpc.payload) >= 8
                                    ):
                                        if (rpc.interface, rpc.method) == (0x8412, 0x39):
                                            offer = session.pending_reward_offer
                                            if any(iid == rpc.payload[:8] for iid, _ in offer.offered_items):
                                                offer.selected_item_iid = rpc.payload[:8]
                                        else:
                                            cid = rpc.payload[:8]
                                            if cid == session.pending_reward_offer.container_iid:
                                                replies.extend(self._claim_pending_reward(session, combat_st))
                                        handled = True
                                    # A request naming enhancement ranks (the enhancement window): train them.
                                    if not handled and rpc.payload and combat_st is not None and obj is None:
                                        ranks = enhancements_in(rpc.payload)
                                        if ranks:
                                            if not self.quiet:
                                                print(f"  [ENH] {rpc.name} names {', '.join(f'{e.name} r{e.rank}' for e in ranks)}")
                                            replies.extend(combat_st.build_train_enhancements(session, ranks))
                                            self._persist_enhancements(session, combat_st)
                                            handled = True
                                    if (
                                        not handled
                                        and (rpc.interface, rpc.method)
                                        not in (
                                            (0x8653, 0x01),
                                            (0x8AE1, 0x0B),
                                            (0x8573, 0x01),
                                            (0x8A3B, 0x03),
                                            (0x86AD, 0x10),
                                            (0x83A5, 0x8E),
                                            (0x8412, 0x21),
                                            (0x8412, 0x33),
                                            (0x8412, 0x39),
                                        )
                                    ):
                                        unhandled_rpcs.append(rpc)

                            # 2d-quest) Dialogue click inside a recorded quest conversation (Grotto: Cellimas, Jeets)
                            quest_click = sub_body.find(b"\x00\x01\x00\x73\x85\x08\x00\x00\x00")
                            if (
                                session.quest_runner is not None
                                and session.quest_runner.has_conversation()
                                and quest_click != -1 and quest_click + 17 <= len(sub_body)
                            ):
                                if shdr.sequence_number > session.last_quest_dialogue_seq:
                                    session.last_quest_dialogue_seq = shdr.sequence_number
                                    value, dialog = struct.unpack_from("<iI", sub_body, quest_click + 9)
                                    replies.extend(self._quest_emit(session, session.quest_runner.on_dialogue_click(now_ts, value, dialog)))
                                sub_body = sub_body.replace(b"\x00\x01\x00\x73\x85\x08\x00\x00\x00", b"")

                            # 2d-npc) Clicks in a graph-driven conversation
                            conv_click = sub_body.find(b"\x00\x01\x00\x73\x85\x08\x00\x00\x00")
                            conv = session.npc_conversation
                            if (
                                conv_click != -1
                                and conv_click + 17 <= len(sub_body)
                                and conv is not None
                                and session.last_talk_iid == conv.npc_iid
                                and session.zone_transfer is not None
                            ):
                                value, _dialog = struct.unpack_from("<iI", sub_body, conv_click + 9)
                                if conv is session.talbron_escort:
                                    conv.choose(value, now_ts)
                                    body = None
                                else:
                                    body = conv.choose(value)
                                if not self.quiet:
                                    print(f"  [ZONE:DIALOG] Conversation click {value} -> {'next line' if body else 'end'}")
                                from .ddo_world_flow import build_npc_dialogue_packets

                                replies.extend(build_npc_dialogue_packets(session, session.zone_transfer, conv.npc_iid, body, combat_st))
                                # Execute any side-effect action bound to a DynamicNpcConversation option click
                                act_tag = getattr(conv, "last_action", None)
                                if act_tag and combat_st is not None:
                                    if act_tag == "open_bank":
                                        replies.extend(self._bank_command(session, combat_st, "!bank open"))
                                    elif act_tag == "open_shop":
                                        replies.extend(self._vendor_command(session, combat_st, "!shop"))
                                    elif act_tag == "repair":
                                        replies.extend(self._vendor_command(session, combat_st, "!repair"))
                                    elif act_tag == "heal_and_bind":
                                        replies.extend(combat_st.build_rest_packets(session))
                                        combat_st.bind_zone = combat_st.zone_slug
                                        self._persist_character_meta(session, combat_st)
                                    elif act_tag == "levelup":
                                        from .chat_commands import dispatch_say_command

                                        replies.extend(dispatch_say_command(self, session, combat_st, "!levelup"))
                                    elif act_tag == "resetap":
                                        from .chat_commands import dispatch_say_command

                                        replies.extend(dispatch_say_command(self, session, combat_st, "!resetap"))
                                    elif act_tag.startswith("bestow:"):
                                        from .chat_commands import dispatch_say_command

                                        replies.extend(dispatch_say_command(self, session, combat_st, f"!startquest {act_tag.split(':', 1)[1]}"))
                                if body is None:
                                    session.npc_conversation = None
                                sub_body = sub_body.replace(b"\x00\x01\x00\x73\x85\x08\x00\x00\x00", b"")

                            # 2d) NPC Dialogue Option Click (`00 01 00 73 85`) -> Advance Jeets Quest Dialogue!
                            dlg_idx = sub_body.find(b"\x00\x01\x00\x73\x85\x08\x00\x00\x00")
                            if (
                                dlg_idx != -1
                                and dlg_idx + 17 <= len(sub_body)
                                and session.zone_transfer is not None
                                # Only Jeets' conversation is scripted; clicks in other NPCs' dialogues
                                # must not advance (and skip) his quest steps.
                                and session.last_talk_iid in (b"", JEETS_SHIMIS_IID)
                                and shdr.sequence_number > session.last_jeets_dialogue_seq
                            ):
                                session.last_jeets_dialogue_seq = shdr.sequence_number
                                choice_idx, dialog_id = struct.unpack_from("<iI", sub_body, dlg_idx + 9)
                                step = session.jeets_dialogue_step
                                if step >= 11:
                                    step = 0
                                if step == 8 and choice_idx == -1:
                                    # "Actually, do you have another weapon I can try out?" -> reopen weapon menu.
                                    step = 5
                                weapon_did = None
                                ammo_did = None
                                if step == JEETS_WEAPON_GRANT_STEP:
                                    w_name, w_did, w_ammo = resolve_jeets_weapon_choice(choice_idx)
                                    session.jeets_weapon_choice = choice_idx
                                    if not self.quiet:
                                        print(
                                            f"  [ZONE:DIALOG] Weapon menu raw click "
                                            f"{sub_body[dlg_idx:dlg_idx + 17].hex()} (option {choice_idx}, dialog {dialog_id})"
                                        )
                                        print(
                                            f"  [ZONE:DIALOG] Weapon menu choice={choice_idx} -> {w_name!r} "
                                            f"(did={hex(w_did) if w_did else 'unknown'})"
                                        )
                                    if w_did is not None:
                                        weapon_did, ammo_did = w_did, w_ammo
                                        if combat_st is not None:
                                            combat_st.register_item(
                                                JEETS_GRANT_WEAPON_IID,
                                                w_did,
                                                w_name,
                                                slot_id=SLOT_BACKPACK_BASE | 2,
                                            )
                                            combat_st.entity_channels[JEETS_GRANT_WEAPON_IID] = 1
                                            if w_ammo is not None:
                                                combat_st.register_item(
                                                    JEETS_GRANT_AMMO_IID,
                                                    w_ammo,
                                                    "Ammo",
                                                    slot_id=SLOT_BACKPACK_BASE | 4,
                                                )
                                                combat_st.entity_channels[JEETS_GRANT_AMMO_IID] = 1
                                    elif combat_st is not None:
                                        combat_st.register_item(
                                            JEETS_GRANT_WEAPON_IID,
                                            CAPTURED_CROSSBOW_DID,
                                            "Moldy Crossbow",
                                            slot_id=SLOT_BACKPACK_BASE | 2,
                                        )
                                        combat_st.entity_channels[JEETS_GRANT_WEAPON_IID] = 1
                                        combat_st.register_item(
                                            JEETS_GRANT_AMMO_IID,
                                            CAPTURED_BOLTS_DID,
                                            "Moldy Bolts",
                                            slot_id=SLOT_BACKPACK_BASE | 4,
                                        )
                                        combat_st.entity_channels[JEETS_GRANT_AMMO_IID] = 1
                                        replies.append(
                                            build_server_chat_packet(
                                                session,
                                                f"[Offline] '{w_name}' isn't mapped to an item yet, so Jeets hands you the "
                                                "crossbow. Run: python -m ddo_offline find-starter-weapons",
                                                seq_u16=combat_st.next_chat_seq(),
                                                msg_counter=combat_st.next_msg_seq(),
                                            )
                                        )
                                j_pkts, j_done = build_jeets_dialogue_step_packets(
                                    session,
                                    session.zone_transfer,
                                    step=step,
                                    combat_state=combat_st,
                                    weapon_did=weapon_did,
                                    ammo_did=ammo_did,
                                )
                                if j_pkts:
                                    session.jeets_dialogue_step = step + 1
                                    if step == JEETS_WEAPON_GRANT_STEP and combat_st is not None:
                                        self._persist_inventory(session, combat_st)
                                    if not self.quiet:
                                        print(
                                            f"  [ZONE:DIALOG] Choice={choice_idx} dialog={dialog_id} -> "
                                            f"Advancing Jeets dialogue step {step} ({len(j_pkts)} pkts, done={j_done})!"
                                        )
                                    replies.extend(j_pkts)
                                    # Right after Step 3 ("All right, lead the way."), queue Jeets' 48-packet walk up to the camp!
                                    if step == 3:
                                        from .ddo_world_flow import load_jeets_walk_to_camp_entries

                                        walk_entries = load_jeets_walk_to_camp_entries()
                                        if walk_entries:
                                            session.pending_npc_script.extend(walk_entries)
                                            if not self.quiet:
                                                print(
                                                    f"  [ZONE:NPC] Queued Jeets' camp walk ({len(walk_entries)} packets)!"
                                                )

                            # 2e) Dungeon Entrance Confirm (`00 10 00 ad 86`) -> Route to exact requested quest & difficulty!
                            qe_idx = sub_body.find(b"\x00\x10\x00\xad\x86\x18\x00\x00\x00")
                            if qe_idx != -1 and qe_idx + 33 <= len(sub_body) and session.zone_transfer is not None:
                                from .protocol_ui_rpc import parse_quest_entrance_rpc

                                parsed_qe = parse_quest_entrance_rpc(sub_body[qe_idx + 9 : qe_idx + 33])
                                dest_slug = (parsed_qe or {}).get("zone_slug") or GROTTO_DUNGEON_SLUG
                                dest_diff = (parsed_qe or {}).get("difficulty") or "normal"
                                if combat_st is not None:
                                    combat_st.difficulty = dest_diff
                                    self._persist_character_meta(session, combat_st)
                                _trigger_zone_handoff(dest_slug, f"Enter Dungeon (0x86AD, {dest_diff})", difficulty=dest_diff)
                            elif b"\x00\x10\x00\xad\x86" in sub_body and session.zone_transfer is not None:
                                _trigger_zone_handoff(GROTTO_DUNGEON_SLUG, "Enter Dungeon (0x86AD)")

                            # 2f) Local `/say` chat commands & Co-Op chat relay (delegated to chat_commands.py)
                            say_text = parse_say_chat_message(sub_body)
                            if say_text:
                                if not self.quiet:
                                    print(f"  [ZONE:SAY] Player said: {say_text!r}")
                                from .chat_commands import dispatch_say_command

                                replies.extend(
                                    dispatch_say_command(
                                        self,
                                        session,
                                        combat_st,
                                        say_text,
                                        trigger_zone_handoff=_trigger_zone_handoff,
                                    )
                                )

                            # 2g) Spell / Feat / Hotbar Activation (`00 0b 00 e1 8a`) -> Live SP & Spell Damage/Heal!
                            sp_idx = sub_body.find(b"\x00\x0b\x00\xe1\x8a\x08\x00\x00\x00")
                            if sp_idx != -1 and sp_idx + 17 <= len(sub_body):
                                ability_did, ability_flag = struct.unpack_from("<II", sub_body, sp_idx + 9)
                                if not self.quiet:
                                    print(
                                        f"  [ZONE:CAST] Spell/Feat activation did=0x{ability_did:08X} flag={ability_flag}"
                                    )
                                if combat_st is not None and session.zone_transfer is not None:
                                    from .coop_world import cast_party_heal
                                    from .spells import spell_info as _sinfo

                                    cast_pkts = combat_st.handle_spell_cast(
                                        session,
                                        player_iid=session.zone_transfer.char_iid,
                                        ability_did=ability_did,
                                        target_iid=session.active_target_iid,
                                    )
                                    sp_meta = _sinfo(ability_did, combat_st.class_did)
                                    if sp_meta is not None and not sp_meta.harmful and any(w in sp_meta.name.lower() for w in ("cure", "heal", "reconstruct", "repair")):
                                        h_amt = max(12, 10 + combat_st.level * 5)
                                        is_mass = "mass" in sp_meta.name.lower()
                                        p_pkts, p_sum = cast_party_heal(
                                            self.sessions_by_id.values(),
                                            session,
                                            h_amt,
                                            spell_label=sp_meta.name,
                                            target_iid=None if is_mass else (session.active_target_iid or None),
                                        )
                                        if p_pkts:
                                            self.coop_outbound.extend(p_pkts)
                                            replies.append(
                                                build_server_chat_packet(
                                                    session,
                                                    f"[Party Heal] {sp_meta.name} healed: {', '.join(p_sum)}.",
                                                    seq_u16=combat_st.next_chat_seq(),
                                                    msg_counter=combat_st.next_msg_seq(),
                                                )
                                            )
                                    if cast_pkts:
                                        update_roster_progress(
                                            session.zone_transfer.char_iid,
                                            combat_st.level,
                                            combat_st.xp,
                                            combat_st.gold,
                                        )
                                        replies.extend(cast_pkts)
                            if unhandled_rpcs and not self.quiet:
                                for ucall in unhandled_rpcs:
                                    print(f"  [ZONE:RPC] C->S {ucall.name} ({len(ucall.payload)}B payload): {ucall.payload[:32].hex()}")

                    elif rec.channel == "chat":
                        idx_ping = spayload.find(b"\x00\x06\x81\x3e\x09\x00")
                        if idx_ping != -1 and idx_ping + 11 <= len(spayload):
                            ping_cnt = spayload[idx_ping + 7 : idx_ping + 11]
                            replies.append(build_chat_keepalive_pong(session, ping_cnt))

                return replies or None

            if len(raw) >= 2 and self.verbose:
                sid = struct.unpack_from(">H", raw, 0)[0]
                print(
                    f"  [SESSION:{rec.channel.upper()}] COMPRESSED C->S packet "
                    f"sid={sid} byte2=0x{raw[2]:02X} len={len(raw)}"
                )
            return None

        payload = raw[22 : 22 + hdr.data_length]
        expected_chk = turbine_header_checksum(
            session_id=hdr.session_id,
            data_length=hdr.data_length,
            action=hdr.action,
            sequence_number=hdr.sequence_number,
            data_checksum=turbine_data_checksum(payload),
            ack_nr=hdr.ack_nr,
        )
        checksum_ok = expected_chk == hdr.checksum

        # 1. SYN (00 01 00 00) -> Reply with SYNACK (00 04 00 00)
        if hdr.action == ACTION_SYN:
            cr = rec.connect_request or {}
            if not self.coop_admits(addr, str(cr.get("subscription", ""))):
                if not self.quiet:
                    print(f"  [COOP] Ignored a login from {addr[0]}: no Co-Op join ticket for that account.")
                return None
            session = self._allocate_session(
                channel=rec.channel,
                endpoint=addr,
                subscription=cr.get("subscription", ""),
                client_version=cr.get("version_string", ""),
                gls_ticket=cr.get("gls_ticket", ""),
            )
            synack_body = build_synack_payload(
                startup_key=session.startup_key,
                assigned_session_id=session.session_id,
                checksum_seed_server=session.checksum_seed_server,
                checksum_seed_client=session.checksum_seed_client,
                trailer=self.synack_trailer,
            )
            reply_hdr = TurbineHeader(
                session_id=session.server_id,
                data_length=len(synack_body),
                action=ACTION_SYNACK,
                sequence_number=0,
                checksum=0,
                ack_nr=session.acknr_server,
            )
            if not self.quiet:
                print(
                    f"  [HANDSHAKE:{rec.channel.upper()}] SYN received (checksum_ok={checksum_ok}) "
                    f"-> Sending SYNACK (assigned session_id={session.session_id}, "
                    f"startup_key=0x{session.startup_key:016X})"
                )
            return reply_hdr.pack_unencrypted(synack_body)

        # 1b. Zone Handoff SYN (00 02 00 00) on Zone Instance (:9001) -> Reply with SYNACK (00 04 00 00)!
        if hdr.action == bytes([0x00, 0x02, 0x00, 0x00]):
            from .ddo_world_flow import PendingZoneTransfer

            tok_rev = payload[:8]
            with self._state_lock:
                self._prune_zone_transfers()
                transfer = self.pending_zone_transfers.pop(tok_rev, None)
                if transfer is None and self.coop_gate is None:
                    transfer = self.last_zone_transfer
            if not self.coop_admits(addr, transfer.subscription if transfer is not None else ""):
                return None
            if transfer is None:
                transfer = PendingZoneTransfer(
                    handoff_token=tok_rev[::-1],
                    char_iid=bytes.fromhex("e014080000002a02"),
                    char_name="Hero",
                    entity_did=0x70000212,
                    gender_enum=0x1000,
                    subscription="DDO_OFFLINE_SUB",
                    created_at=time.time(),
                )
            # Always allocate a fresh Zone session on 00020000 SYN (supports live zone-to-zone teleports!)
            old_sess = self.sessions_by_endpoint.pop((rec.channel, addr), None)
            if old_sess is not None:
                self.sessions_by_id.pop((rec.channel, old_sess.session_id), None)
            session = self._allocate_session(
                channel=rec.channel,
                endpoint=addr,
                subscription=transfer.subscription,
                client_version="zone-handoff",
                gls_ticket="",
            )
            session.server_id = 0x0036  # Matches live DDO :9054 Zone server_id (54)
            session.zone_transfer = transfer
            session.zone_spawn_stage = 0
            session.zone_spawn_done = False
            synack_body = build_synack_payload(
                startup_key=session.startup_key,
                assigned_session_id=session.session_id,
                checksum_seed_server=session.checksum_seed_server,
                checksum_seed_client=session.checksum_seed_client,
                trailer=self.synack_trailer,
            )
            reply_hdr = TurbineHeader(
                session_id=session.server_id,
                data_length=len(synack_body),
                action=ACTION_SYNACK,
                sequence_number=0,
                checksum=0,
                ack_nr=session.acknr_server,
            )
            if not self.quiet:
                print(
                    f"  [HANDSHAKE:ZONE] Zone-Handoff SYN (00020000) received! char={transfer.char_name!r} "
                    f"token={tok_rev.hex()} checksum_ok={checksum_ok} -> Sending SYNACK (sid={session.session_id})"
                )
            return reply_hdr.pack_unencrypted(synack_body)

        # 2. ACK (00 08 00 00) -> Confirm session with raw20 ConfirmSeq + send seq=2..N login/zone packets!
        if hdr.action == ACTION_ACK:
            session = self._session_for(rec.channel, hdr.session_id, addr)
            parsed = parse_ack_payload(payload)
            if session is not None and parsed is not None:
                key_back, client_guid, unk_b = parsed
                key_matches = key_back == session.startup_key
                session.ack_count += 1
                if not session.setup_complete:
                    session.setup_complete = True
                    session.seq_server = 2
                    session.seq_client = 2
                    session.acknr_server = (session.acknr_server + 0x00010000) & 0xFFFFFFFF
                    if not self.quiet:
                        print(
                            f"  [HANDSHAKE:{rec.channel.upper()}] ACK RECEIVED!! "
                            f"session_id={session.session_id} checksum_ok={checksum_ok} "
                            f"key_match={key_matches} client_guid={client_guid.hex()} unk_b=0x{unk_b:08X}"
                        )
                    replies = [self._build_confirm_seq_raw20(session, confirmed_seq=1, seq_num=0)]
                    if self.send_login_sequence and rec.channel == "world":
                        if self.login_profile == "ddo":
                            from .ddo_login_flow import build_ddo_phase1_packets

                            login_pkts = build_ddo_phase1_packets(session)
                            session.login_stage = 1
                        else:
                            login_pkts = build_turbine_login_sequence(session, profile=self.login_profile)
                        if not self.quiet:
                            print(
                                f"  [HANDSHAKE:WORLD] -> Sending raw20 ConfirmSeq + "
                                f"{len(login_pkts)} ISAAC-checksummed login packets "
                                f"(profile={self.login_profile}, seq 2..{session.seq_server - 1})!"
                            )
                        replies.extend(login_pkts)
                    elif self.send_login_sequence and rec.channel == "zone" and self.login_profile == "ddo":
                        if session.zone_transfer is not None:
                            from .ddo_world_flow import build_zone_stage_packets
                            from .world_combat import LiveZoneCombatState

                            session.combat_state = LiveZoneCombatState.create_for_zone(
                                zone_slug=session.zone_transfer.zone_slug,
                                player_name=session.zone_transfer.char_name,
                                class_did=getattr(session.zone_transfer, "class_did", 0x70000004),
                            )
                            session.combat_state.difficulty = str(getattr(session.zone_transfer, "difficulty", "normal") or "normal")
                            from .server_settings import get_settings as _acct_settings

                            _st = _acct_settings(session.subscription or session.zone_transfer.subscription)
                            session.combat_state.xp_rate = float(_st.get("xp_rate", 1.0))
                            session.combat_state.gold_rate = float(_st.get("gold_rate", 1.0))
                            session.combat_state.monster_aggro = bool(_st.get("monster_aggro", True))
                            session.combat_state.modern_hit_chance = bool(_st.get("modern_hit_chance", False))
                            from .ddo_login_flow import load_roster_progress

                            from .ddo_world_flow import catalog_zone_slug as _cat_slug
                            from .quest_script import make_runner

                            session.quest_runner = make_runner(
                                _cat_slug(session.zone_transfer.zone_slug),
                                char_name=session.zone_transfer.char_name,
                                gender_enum=getattr(session.zone_transfer, "gender_enum", 0),
                            )
                            if session.quest_runner is not None and not self.quiet:
                                print(f"  [ZONE:QUEST] Quest script loaded: {session.quest_runner.status()}")
                            saved_prog = load_roster_progress(session.zone_transfer.char_iid)
                            if saved_prog is not None:
                                session.combat_state.apply_saved_progress(**saved_prog)
                                if not self.quiet:
                                    print(
                                        f"  [ZONE:PROGRESS] Restored {session.zone_transfer.char_name!r}: "
                                        f"Level {session.combat_state.level}, XP {session.combat_state.xp}, "
                                        f"{session.combat_state.gold} gp"
                                    )
                            session.stats_synced = False
                            z_pkts, z_done = build_zone_stage_packets(
                                session, transfer=session.zone_transfer, stage=0
                            )
                            session.zone_spawn_done = z_done
                            if not self.quiet:
                                print(
                                    f"  [HANDSHAKE:ZONE] -> Spawning into 3D {session.zone_transfer.zone_slug!r}! "
                                    f"Sending ConfirmSeq + Stage 0 ({len(z_pkts)} packets)!"
                                )
                            replies.extend(z_pkts)
                    elif self.send_login_sequence and rec.channel == "chat" and self.login_profile == "ddo":
                        from .ddo_login_flow import build_chat_init_packet, build_chat_setup_packet

                        replies.append(build_chat_init_packet(session))
                        replies.append(build_chat_setup_packet(session))
                        if not self.quiet:
                            print("  [HANDSHAKE:CHAT] -> Sending raw20 ConfirmSeq + Chat Init (0x8125)!")
                    return replies
                if session.ack_count <= 3:
                    return self._build_confirm_seq_raw20(session, confirmed_seq=1, seq_num=0)
            return None

        return None

"""Live-verified DDO 2026 Enter World (`0x23`), Zone Handoff (`00000802`/`00020000`),
and The Grotto (`:9001`) 3D Zone Spawn & World-Stream engine.

Implements the universal Turbine v2 compact world-stream framing & split-checksum engine
verified bit-for-bit against live DDO 2026 (`netver:9071`) across:
  - Classic DataObjects (`01 00`, `01 02`, `01 10`, `01 12`, `81 00`)
  - Compact Event/Property DataObjects (`01 40`, `02 40`, `02 50`, `04 40`, `04 50`, `04 00`, `04 10`, `04 C0`)
  - Compact Physics/Movement DataObjects (`03 40`, `03 00`)
  - Zone Handoff (`act=00000802`, 18B: `handoff_token(8B) + ipv4(4B) + port_BE(2B) + flags(4B)`)
  - Zone Instance SYN (`act=00020000`, 8B reversed handoff token) -> SYNACK -> ACK
"""

from __future__ import annotations

import gzip
import json
import socket
import struct
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .turbine_protocol import (
    ACTION_DATA,
    TurbineHeader,
    TurbineSession,
    _encode_turbine_utf16,
    turbine_data_checksum,
    turbine_server_time,
)

DEFAULT_DATA_DIR = Path(__file__).resolve().parent.parent / "data"

ACTION_ZONE_SYN = bytes([0x00, 0x02, 0x00, 0x00])
ACTION_ZONE_HANDOFF = bytes([0x00, 0x00, 0x08, 0x02])

# Reference player IIDs / entity DID / names in the captured template streams
_REF_IIDS = (
    bytes.fromhex("e014080000002a02"),  # Litefoot (ddo_korthos.pcapng)
    bytes.fromhex("4815080000002a02"),  # Bigsorcer (ddo_caster_gameplay.pcapng)
    bytes.fromhex("2817080000002a02"),  # live Grotto run (data/quests/the_grotto.json.gz)
)
_REF_IID = _REF_IIDS[0]
_REF_ENTITY_DID = bytes.fromhex("12020070")
_REF_NAME_FULL = _encode_turbine_utf16("Litefoot [M]")
_REF_NAME_SHORT = _encode_turbine_utf16("Litefoot")
_REF_ACCT = _encode_turbine_utf16("thelitefootgg")


def _read_varint16_be(buf: bytes, pos: int) -> tuple[int, int]:
    b0 = buf[pos]
    if b0 & 0x80:
        return ((b0 & 0x7F) << 8) | buf[pos + 1], pos + 2
    return b0, pos + 1


def _read_len_after_op(
    buf: bytes,
    pos: int,
    start_pos: int,
    is_2byte_op: bool,
    is_physics_03: bool = False,
) -> tuple[int, int]:
    """Read Turbine compact sub-object payload length (with 2-byte alignment pad on varints >= 0x80)."""
    l0 = buf[pos]
    if is_physics_03 or is_2byte_op:
        if l0 & 0x80:
            dlen = ((l0 & 0x7F) << 8) | buf[pos + 1]
            p = pos + 2
            if (p - start_pos) & 1:
                p += 1
            return dlen, p
        return struct.unpack_from("<H", buf, pos)[0], pos + 2
    if l0 & 0x80:
        dlen = ((l0 & 0x7F) << 8) | buf[pos + 1]
        p = pos + 2
        if (p - start_pos) & 1:
            p += 1
        return dlen, p
    return l0, pos + 1


# Packet header flags, named after Asheron's Call 2's NetPacket::Flag (AC2RE, MIT licence), which DDO's
# 4-byte action field matches bit for bit (shown here as the big-endian action bytes DDO puts on the wire).
PACKET_FLAG_NAMES: dict[int, str] = {
    0x00000001: "RETRANSMITTING",
    0x00000002: "ENCRYPTED_CHECKSUM",
    0x00000004: "FRAGMENTS",
    0x00000100: "SERVER_SWITCH",
    0x00000200: "LOGON_ROUTE",
    0x00000400: "UNK_0400",
    0x00000800: "REFERRAL",
    0x00001000: "NAK",
    0x00002000: "EMPTY_ACK",
    0x00004000: "PAK",
    0x00008000: "LOGOFF",
    0x00010000: "LOGON",
    0x00020000: "WORLD_LOGON",
    0x00040000: "CONNECT",
    0x00080000: "CONNECT_ACK",
    0x00100000: "CONNECTION_ERROR",
    0x00200000: "DISCONNECT",
    0x00400000: "ICMD_COMMAND",
    0x01000000: "TIME_SYNC",
    0x02000000: "ECHO_REQUEST",
    0x04000000: "ECHO_RESPONSE",
    0x08000000: "FLOW",
}


def packet_flag_names(action: bytes) -> list[str]:
    """Names of the flags set in a 4-byte action field (e.g. `00 00 40 04` -> PAK, FRAGMENTS)."""
    v = int.from_bytes(action[:4], "big")
    return [name for bit, name in PACKET_FLAG_NAMES.items() if v & bit] + (
        [f"0x{v & ~sum(PACKET_FLAG_NAMES):08x}"] if v & ~sum(PACKET_FLAG_NAMES) else []
    )


def optional_header_length(action: bytes) -> int:
    """Bytes of optional headers before the sub-objects, in the order `split_world_packet` reads them."""
    n = 0
    n += 4 if action[2] & 0x40 else 0   # PAK: confirmed sequence
    n += 4 if action[2] & 0x01 else 0   # SERVER_SWITCH
    n += 8 if action[2] & 0x10 else 0   # NAK (one resend request)
    n += 8 if action[0] & 0x01 else 0   # TIME_SYNC: f64 server/client time
    n += 4 if action[0] & 0x02 else 0   # ECHO_REQUEST
    n += 8 if action[0] & 0x04 else 0   # ECHO_RESPONSE
    n += 6 if action[0] & 0x08 else 0   # FLOW
    return n


def split_world_packet(action: bytes, body: bytes) -> tuple[list[tuple[bytes, bytes]], int]:
    """Split any Turbine v2 world packet body into `(header_chunk, data_chunk)` pieces and
    compute its exact split data checksum (verified 100% against live DDO 2026!).
    """
    pos = 0
    n = len(body)
    pieces: list[tuple[bytes, bytes]] = []

    # 1. Packet-level action prefixes
    if action[2] & 0x40:  # ConfirmSequence (4B)
        pieces.append((body[pos : pos + 4], b""))
        pos += 4
    if action[2] & 0x01:  # Zone init flag word (4B, e.g. 02 00 00 80)
        pieces.append((body[pos : pos + 4], b""))
        pos += 4
    if action[2] & 0x10:  # 8-byte field seen before the latency/telemetry fields (e.g. action 0c 00 10 06)
        pieces.append((body[pos : pos + 8], b""))
        pos += 8
    if action[0] & 0x01:  # ServerTime double (8B)
        pieces.append((body[pos : pos + 8], b""))
        pos += 8
    if action[0] & 0x02:  # Extended time/counter word (4B)
        pieces.append((body[pos : pos + 4], b""))
        pos += 4
    if action[0] & 0x04:  # Latency/TimeSync reply (8B)
        pieces.append((body[pos : pos + 8], b""))
        pos += 8
    if action[0] & 0x08:  # Telemetry (6B)
        pieces.append((body[pos : pos + 6], b""))
        pos += 6

    # Non-Data packets (e.g. 00000802 Zone Handoff): remaining body is a single flat chunk
    if not (action[3] & 0x04):
        if pos < n:
            pieces.append((body[pos:], b""))
        chk = sum(turbine_data_checksum(a) + turbine_data_checksum(b) for a, b in pieces) & 0xFFFFFFFF
        return pieces, chk

    # 2. Sub-object stream inside Data packets (`action[3] & 0x04`)
    while pos < n:
        b0 = body[pos]
        b1 = body[pos + 1] if pos + 1 < n else 0

        # Extended 0x81 0x00 (12B prefix + op + 2B len + 2*len payload, e.g. #01199 81 5a 1c 00)
        if b0 == 0x81 and b1 in (0x00, 0x02):
            op0 = body[pos + 12]
            if op0 >= 0x80:
                dlen = struct.unpack_from("<H", body, pos + 14)[0]
                hlen = 16
                total_data = dlen * 2 if (pos + hlen + dlen * 2 <= n and body[pos + hlen + dlen] == 0x02) else dlen
            else:
                l0 = body[pos + 13]
                if l0 & 0x80:
                    dlen = ((l0 & 0x7F) << 8) | body[pos + 14]
                    hlen = 16
                else:
                    dlen = l0
                    hlen = 14
                total_data = dlen
            pieces.append((body[pos : pos + hlen], body[pos + hlen : pos + hlen + total_data]))
            pos += hlen + total_data
            continue

        # Classic 01 00 / 01 02 / 01 04 / 01 06 single-fragment DataObject (10B prefix + op + len)
        if b0 == 0x01 and b1 in (0x00, 0x02, 0x04, 0x06):
            op0 = body[pos + 10]
            if op0 == 0xF0 and body[pos + 11] == 0x00:
                # `f0 00 <u16 subtype> <len>`: the word after the op is a subtype, not the length
                # (live: subtype 0x19 len 1, 0x0c len 2, 0x17 len 7/19, 0x16 len 268 = a login token).
                dlen, hend = _read_len_after_op(body, pos + 14, pos, is_2byte_op=True)
                pieces.append((body[pos:hend], body[hend : hend + dlen]))
                pos = hend + dlen
                continue
            if op0 >= 0x80:
                dlen = struct.unpack_from("<H", body, pos + 12)[0]
                hlen = 14
            else:
                l0 = body[pos + 11]
                if l0 & 0x80:
                    dlen = ((l0 & 0x7F) << 8) | body[pos + 12]
                    hlen = 14
                else:
                    dlen = l0
                    hlen = 12
            pieces.append((body[pos : pos + hlen], body[pos + hlen : pos + hlen + dlen]))
            pos += hlen + dlen
            continue

        # Classic 01 10 / 01 12 multi-fragment DataObject (14B prefix + [op if fidx==0] + len)
        if b0 == 0x01 and b1 in (0x10, 0x12):
            fidx = body[pos + 4]
            if fidx == 0:
                op0 = body[pos + 14]
                if op0 >= 0x80:
                    l0 = body[pos + 16]
                    dlen = (
                        (((l0 & 0x7F) << 8) | body[pos + 17])
                        if (l0 & 0x80)
                        else struct.unpack_from("<H", body, pos + 16)[0]
                    )
                    hlen = 18
                else:
                    l0 = body[pos + 15]
                    if l0 & 0x80:
                        dlen = ((l0 & 0x7F) << 8) | body[pos + 16]
                        hlen = 18
                    else:
                        dlen = l0
                        hlen = 16
            else:
                l0 = body[pos + 14]
                dlen = (
                    (((l0 & 0x7F) << 8) | body[pos + 15])
                    if (l0 & 0x80)
                    else struct.unpack_from("<H", body, pos + 14)[0]
                )
                hlen = 16
            pieces.append((body[pos : pos + hlen], body[pos + hlen : pos + hlen + dlen]))
            pos += hlen + dlen
            continue

        # Fragmented 01 50 (UI channel, like 02 50 with a 4-byte prefix):
        #   `01 50 <ch u16> <fidx u8> <fcnt u8> [op if fidx == 0] <len>`
        if b0 == 0x01 and b1 == 0x50:
            fidx = body[pos + 4]
            p = pos + 6
            if fidx == 0:
                p += 2 if body[p] >= 0x80 else 1
            dlen, end_h = _read_len_after_op(body, p, pos, is_2byte_op=True)
            pieces.append((body[pos:end_h], body[end_h : end_h + dlen]))
            pos = end_h + dlen
            continue

        # Fragmented chat-server object 02 10:
        #   `02 10 <ch u16> <msg u16> <fidx u8> <fcnt u8> + 8B (`17 04 00000000 0006`) + [op if fidx == 0] + len`
        if b0 == 0x02 and b1 == 0x10:
            fidx = body[pos + 6]
            p = pos + 16
            if fidx == 0:
                p += 2 if body[p] >= 0x80 else 1
            dlen, end_h = _read_len_after_op(body, p, pos, is_2byte_op=True)
            pieces.append((body[pos:end_h], body[end_h : end_h + dlen]))
            pos = end_h + dlen
            continue

        # Compact zero-payload ack/marker `04 C0` / `02 C0` (6 bytes total)
        if b0 in (0x02, 0x04) and b1 == 0xC0:
            pieces.append((body[pos : pos + 6], b""))
            pos += 6
            continue

        # Compact 01 40: 2B prefix + op + len
        if b0 == 0x01 and b1 == 0x40:
            op0 = body[pos + 2]
            is2 = op0 >= 0x80
            dlen, end_h = _read_len_after_op(body, pos + (4 if is2 else 3), pos, is_2byte_op=is2)
            pieces.append((body[pos:end_h], body[end_h : end_h + dlen]))
            pos = end_h + dlen
            continue

        # Compact 02 40 / 04 40: 6B prefix + op + len
        if b0 in (0x02, 0x04) and b1 == 0x40:
            op0 = body[pos + 6]
            is2 = op0 >= 0x80
            dlen, end_h = _read_len_after_op(body, pos + (8 if is2 else 7), pos, is_2byte_op=is2)
            pieces.append((body[pos:end_h], body[end_h : end_h + dlen]))
            pos = end_h + dlen
            continue

        # Compact 02 50 / 04 50: 6B prefix + fidx(varint) + fcnt(varint) + [op if fidx==0] + len
        if b0 in (0x02, 0x04) and b1 == 0x50:
            p = pos + 6
            fidx, p = _read_varint16_be(body, p)
            fcnt, p = _read_varint16_be(body, p)
            if fidx == 0:
                op0 = body[p]
                is2 = op0 >= 0x80
                p += 2 if is2 else 1
                dlen, end_h = _read_len_after_op(body, p, pos, is_2byte_op=is2)
            else:
                dlen, end_h = _read_len_after_op(body, p, pos, is_2byte_op=True)
            pieces.append((body[pos:end_h], body[end_h : end_h + dlen]))
            pos = end_h + dlen
            continue

        # Chat-server object `02 00 <ch u16> <seq u16>` + `xx 04 00000000 0006` + op + len
        # (e.g. `02 00 01 00 03 00 16 04 00 00 00 00 00 06 81 3e 09 00`, keepalive pings on :2900).
        if b0 == 0x02 and b1 == 0x00:
            op0 = body[pos + 14]
            if op0 >= 0x80:
                dlen = struct.unpack_from("<H", body, pos + 16)[0]
                hlen = 18
            else:
                dlen = body[pos + 15]
                hlen = 16
            pieces.append((body[pos : pos + hlen], body[pos + hlen : pos + hlen + dlen]))
            pos += hlen + dlen
            continue

        # Compact entity-addressed 04 00 / 04 04: 6B prefix + 8B IID + op + len
        # (`04 04` is the same layout on another delivery mode, e.g. `.. 6c 01 00`).
        if b0 == 0x04 and b1 in (0x00, 0x04):
            op0 = body[pos + 14]
            is2 = op0 >= 0x80
            dlen, end_h = _read_len_after_op(body, pos + (16 if is2 else 15), pos, is_2byte_op=is2)
            pieces.append((body[pos:end_h], body[end_h : end_h + dlen]))
            pos = end_h + dlen
            continue

        # Compact entity-addressed multi-frag 04 10 / 04 14:
        #   `04 10 <ch u16> <msg u16> <fidx u8> <fcnt u8> <8B IID> [op if fidx == 0] <len>`
        # (the fragment index/count come BEFORE the IID; reading them after it only happened to work
        # for fragments 1.., and fragment 0 -- the one naming the message -- was always lost).
        if b0 == 0x04 and b1 in (0x10, 0x14):
            fidx = body[pos + 6]
            p = pos + 16
            if fidx == 0:
                op0 = body[p]
                is2 = op0 >= 0x80
                p += 2 if is2 else 1
                dlen, end_h = _read_len_after_op(body, p, pos, is_2byte_op=is2)
            else:
                dlen, end_h = _read_len_after_op(body, p, pos, is_2byte_op=True)
            pieces.append((body[pos:end_h], body[end_h : end_h + dlen]))
            pos = end_h + dlen
            continue

        # Fragmented compact physics 03 50 (big client movement frames):
        #   `03 50 <ch u8> <seq u16> <fidx u8> <fcnt u8> [op if fidx == 0] <len>`
        if b0 == 0x03 and b1 == 0x50:
            fidx = body[pos + 5]
            p = pos + 7
            if fidx == 0:
                p += 2 if body[p] >= 0x80 else 1
            dlen, end_h = _read_len_after_op(body, p, pos, is_2byte_op=True, is_physics_03=True)
            pieces.append((body[pos:end_h], body[end_h : end_h + dlen]))
            pos = end_h + dlen
            continue

        # Compact physics 03 40: 5B prefix + op + len
        if b0 == 0x03 and b1 == 0x40:
            op0 = body[pos + 5]
            is2 = op0 >= 0x80
            dlen, end_h = _read_len_after_op(
                body, pos + (7 if is2 else 6), pos, is_2byte_op=is2, is_physics_03=True
            )
            pieces.append((body[pos:end_h], body[end_h : end_h + dlen]))
            pos = end_h + dlen
            continue

        # Compact entity-addressed physics 03 00: 5B prefix + 8B IID + op + len
        if b0 == 0x03 and b1 == 0x00:
            op0 = body[pos + 13]
            is2 = op0 >= 0x80
            dlen, end_h = _read_len_after_op(
                body, pos + (15 if is2 else 14), pos, is_2byte_op=is2, is_physics_03=True
            )
            pieces.append((body[pos:end_h], body[end_h : end_h + dlen]))
            pos = end_h + dlen
            continue

        raise ValueError(f"Unknown world sub-object header {body[pos:pos+16].hex()} at {pos}/{n}")

    chk = sum(turbine_data_checksum(a) + turbine_data_checksum(b) for a, b in pieces) & 0xFFFFFFFF
    return pieces, chk


def pack_world_packet(
    session: TurbineSession,
    action: bytes,
    body: bytes,
    store: bool = True,
) -> bytes:
    """Pack a raw world-stream packet onto `session` with exact split checksum + ISAAC XOR."""
    seq = session.seq_server
    session.seq_server += 1
    _, data_chk = split_world_packet(action, body)
    hdr = TurbineHeader(
        session_id=session.server_id,
        data_length=len(body),
        action=action,
        sequence_number=seq,
        checksum=0,
        ack_nr=session.acknr_server,
    )
    pkt = hdr.pack_raw20(
        body,
        xor_value=session.next_server_xor(seq),
        data_checksum_override=data_chk,
    )
    if store:
        session.cache_sent(seq, pkt)
    session.packets_tx += 1
    return pkt


def build_zone_handoff_packet(
    session: TurbineSession,
    handoff_token: bytes,
    zone_ip: str = "127.0.0.1",
    zone_port: int = 9001,
    flags: bytes = bytes.fromhex("360000d7"),
) -> bytes:
    """Build live-verified DDO 2026 Zone Handoff packet (`act=00000802`, matching `#00774`!).

    Client immediately connects to `(zone_ip, zone_port)` with `ACTION_ZONE_SYN (00020000)`
    carrying `handoff_token[::-1]`.
    """
    ip_bytes = socket.inet_aton(zone_ip)
    body = handoff_token[:8] + ip_bytes + struct.pack(">H", zone_port) + flags[:4]
    return pack_world_packet(session, ACTION_ZONE_HANDOFF, body)


@dataclass
class PendingZoneTransfer:
    """Handoff ticket registered when Logon (:9000) or Zone (:9001) redirects to a Zone."""

    handoff_token: bytes
    char_iid: bytes
    char_name: str
    entity_did: int
    gender_enum: int
    subscription: str
    class_did: int = 0x70000004
    roster_34_blob: Optional[bytes] = None
    zone_slug: str = "the_grotto"
    initial_login: bool = True
    created_at: float = 0.0
    difficulty: str = "normal"


_STREAM_CACHE: dict[str, list[dict]] = {}


def _fragment_group(h: bytes) -> Optional[tuple[tuple, int, int]]:
    """(group, index, count) for a fragmented entity/UI sub-object header, else None."""
    if len(h) >= 16 and h[:2] in (b"\x04\x10", b"\x04\x14"):
        return (h[:2], h[2:6], h[8:16]), h[6], h[7]
    if len(h) >= 8 and h[:2] in (b"\x02\x50", b"\x04\x50"):
        fidx, p = _read_varint16_be(h, 6)  # `80 ea 80 eb` = fragment 234 of 235
        fcnt, _p = _read_varint16_be(h, p)
        return (h[:2], h[2:6]), fidx, fcnt
    return None


def drop_incomplete_fragments(stream: list[dict]) -> tuple[list[dict], int]:
    """Remove pieces of fragmented messages that aren't complete in `stream`.

    Older captures were split with a bug that lost fragment 0 (the one carrying the message type) of
    every fragmented entity message, so zone streams sent the client fragments 1.. of ~150 objects it
    could never assemble. Fragments of other players' objects are dropped as well (they only exist
    because the old filter read their instance id at the wrong offset)."""
    seen: dict[tuple, set[int]] = {}
    counts: dict[tuple, int] = {}
    for entry in stream:
        if not isinstance(entry, dict):
            return stream, 0
        for h_hex, _d in entry.get("pieces", []):
            info = _fragment_group(bytes.fromhex(h_hex))
            if info:
                seen.setdefault(info[0], set()).add(info[1])
                counts[info[0]] = info[2]
    bad = {g for g, idx in seen.items() if not all(i in idx for i in range(counts[g]))}
    bad |= {g for g in seen if len(g) == 3 and _is_player_iid(g[2])}
    if not bad:
        return stream, 0
    removed = 0
    out = []
    for entry in stream:
        pieces = entry.get("pieces")
        if pieces is None:
            out.append(entry)
            continue
        kept = []
        for h_hex, d_hex in pieces:
            info = _fragment_group(bytes.fromhex(h_hex))
            if info and info[0] in bad:
                removed += 1
                continue
            kept.append([h_hex, d_hex])
        if kept or not pieces:
            out.append(dict(entry, pieces=kept))
    return out, removed


def _is_player_iid(iid: bytes) -> bool:
    return len(iid) == 8 and iid[4:8] == b"\x00\x00\x2a\x02" and struct.unpack_from("<I", iid, 0)[0] >= 0x0100


_NPC_AUGMENTED: dict[str, list[dict]] = {}


def with_map_note_npcs(zone_slug: str, stream: list[dict], data_dir: Path = DEFAULT_DATA_DIR) -> list[dict]:
    """`stream` plus spawns for the map-note NPCs (npc_places) of the zone's area that the recording
    doesn't create (the recorded Harbor stream has 12 objects; its area has 120 map-note NPCs)."""
    if not stream or zone_slug in SYNTHETIC_STREAMS:
        return stream
    if zone_slug in _NPC_AUGMENTED:
        return _NPC_AUGMENTED[zone_slug]
    out = stream
    try:
        from . import areas, npc_places
        from .world_combat import created_dids_of

        present = set(created_dids_of(stream).values())
        area_id = areas.placement_area_id(stream)
        people = [
            p for p in npc_places.npcs_in_area(npc_places.catalog(), area_id)
            if p.template not in present
        ] if area_id is not None else []
        if people:
            cell = int(inspect_zone_stream_state(zone_slug, data_dir, _augmented=False).get("cell_id", 0) or 0)
            instance = (cell >> 24) & 0xFF or 0x01
            out = list(stream) + [npc_places.npc_spawn_entry(0x100 + k, p, instance) for k, p in enumerate(people)]
    except Exception:
        out = stream
    if is_shipwreck_shore_slug(zone_slug):
        from .shore_escort import place_talbron_at_camp

        out = place_talbron_at_camp(out, data_dir)
    elif zone_slug == GROTTO_DUNGEON_SLUG:
        from .grotto_followup import without_old_ambush
        from .water import GROTTO_POOL_LADDER_IID, GROTTO_POOL_LADDER_SPAWN

        out = without_old_ambush(out)
        if not any(h[12:28] == GROTTO_POOL_LADDER_IID.hex() and h[28:32] == "8083"
                   for entry in out for h, _ in entry["pieces"]):
            out = [*out, GROTTO_POOL_LADDER_SPAWN]
    _NPC_AUGMENTED[zone_slug] = out
    return out


def _load_stream(path: Path) -> list[dict]:
    key = str(path.resolve())
    if key in _STREAM_CACHE:
        return _STREAM_CACHE[key]
    if not path.exists():
        return []
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        data = json.load(fh)
    if isinstance(data, list):
        data, _removed = drop_incomplete_fragments(data)
    _STREAM_CACHE[key] = data
    return data


# Property IDs that define a character's 3D head, hair/horns/crest meshes, skin/eye/hair colors & name
_APPEARANCE_AND_NAME_PIDS = {
    0x0000011C,  # Name
    0x000003B5,  # Appearance_InstanceList (HeadMesh, CrestMesh, BeardMesh!)
    0x10001633,  # Av_Face_Mouth_Variant
    0x10001634,  # Av_Face_Eye_Variant
    0x10001639,  # Av_Face_FacialHair_Variant
    0x1000163A,  # Av_Face_Eye_Color
    0x1000163B,  # Av_Face_Brow_Variant
    0x1000163D,  # Av_Hair_Color
    0x1000163E,  # Av_Skin_Base_Color
    0x100018AA,  # Name_Qualified
    0x10001906,  # Av_Face_Detail_Variant
    0x100030DE,  # Av_Face_Dragonmark_Variant
}


def _extract_raw_props_from_roster_34(roster_34_blob: bytes) -> dict[int, bytes]:
    """Extract raw wire-encoded `(prop_id -> raw_bytes)` for appearance & name from a `0x34` blob."""
    from .wire_properties import (
        PropertySchemaCache,
        read_packed_uint,
        read_prop_id,
        read_prop_value,
    )

    out: dict[int, bytes] = {}
    if not roster_34_blob or len(roster_34_blob) < 20:
        return out
    schema = PropertySchemaCache.get()
    try:
        pos = 9  # skip flag(1B) + iid(8B)
        nlen, pos = read_packed_uint(roster_34_blob, pos)
        pos += nlen * 2 + 5  # name UTF-16LE + entity_did(4B) + unk0(1B)
        pcnt, pos = read_packed_uint(roster_34_blob, pos)
        for _ in range(pcnt):
            start = pos
            pid, pos = read_prop_id(roster_34_blob, pos)
            info = schema.get(pid)
            if info is None:
                break
            _, pos = read_prop_value(roster_34_blob, pos, info[1], schema)
            if pid in _APPEARANCE_AND_NAME_PIDS:
                out[pid] = roster_34_blob[start:pos]
    except Exception:
        pass
    return out


def _patch_8083_player_appearance(
    hdr: bytes,
    data: bytes,
    entity_did: int,
    char_name: str,
    gender_enum: int,
    roster_34_blob: Optional[bytes],
) -> tuple[bytes, bytes]:
    """Patch `#00751` (`0x8083`) with the player's real `entity_did`, 3D head/hair/horn meshes,
    Av_* colors/variants, and name — keeping all other properties byte-identical!
    """
    from .wire_properties import (
        PropertySchemaCache,
        read_prop_id,
        read_prop_value,
    )

    # Patch 4-byte Avatar Entity DID at offset 9..13
    patched = data
    if _REF_ENTITY_DID in patched:
        patched = patched.replace(_REF_ENTITY_DID, struct.pack("<I", entity_did & 0xFFFFFFFF))

    roster_props = _extract_raw_props_from_roster_34(roster_34_blob) if roster_34_blob else {}
    if roster_props and len(patched) >= 39 and patched[21] == 0x73:
        inner_len = struct.unpack_from("<I", patched, 22)[0]
        pc_start = 26
        pc_end = pc_start + inner_len
        if pc_end <= len(patched):
            schema = PropertySchemaCache.get()
            pc = patched[pc_start:pc_end]
            cnt = struct.unpack_from(">H", pc, 0)[0]
            pos = 2
            kept_chunks: list[bytes] = []
            ok = True
            for _ in range(cnt):
                p_start = pos
                try:
                    pid, pos = read_prop_id(pc, pos)
                    info = schema.get(pid)
                    if info is None:
                        ok = False
                        break
                    _, pos = read_prop_value(pc, pos, info[1], schema)
                except Exception:
                    ok = False
                    break
                if pid not in _APPEARANCE_AND_NAME_PIDS:
                    kept_chunks.append(pc[p_start:pos])
            if ok and pos == len(pc):
                # Splice in the character's REAL Appearance_InstanceList, Av_* colors/variants & Name!
                for pid in sorted(roster_props):
                    kept_chunks.append(roster_props[pid])
                new_pc = struct.pack(">H", len(kept_chunks)) + b"".join(kept_chunks)
                new_data = patched[:22] + struct.pack("<I", len(new_pc)) + new_pc + patched[pc_end:]
                n = len(new_data)
                if n >= 0x80:
                    new_hdr = hdr[:8] + bytes([0x80 | ((n >> 8) & 0x7F), n & 0xFF])
                else:
                    new_hdr = hdr[:8] + struct.pack("<H", n)
                return new_hdr, new_data

    # Fallback when roster_34_blob isn't available: patch name + inner 0x73 length cleanly
    clean = (char_name.strip() or "Hero")[:20]
    gtag = "F" if gender_enum == 0x2000 else "M"
    full_u16 = _encode_turbine_utf16(f"{clean} [{gtag}]")
    if _REF_NAME_FULL in patched:
        old_len = len(patched)
        patched = patched.replace(_REF_NAME_FULL, full_u16)
        delta = len(patched) - old_len
        if len(patched) >= 26 and patched[21] == 0x73:
            inner_len = struct.unpack_from("<I", patched, 22)[0]
            patched = patched[:22] + struct.pack("<I", inner_len + delta) + patched[26:]
    n = len(patched)
    if n >= 0x80:
        new_hdr = hdr[:8] + bytes([0x80 | ((n >> 8) & 0x7F), n & 0xFF])
    else:
        new_hdr = hdr[:8] + struct.pack("<H", n)
    return new_hdr, patched


def _patch_sub_object_for_player(
    hdr: bytes,
    data: bytes,
    char_iid: bytes,
    entity_did: int,
    char_name: str,
    gender_enum: int,
    subscription: str,
    roster_34_blob: Optional[bytes] = None,
    class_did: int = 0,
) -> tuple[bytes, bytes]:
    """Safely patch player IID, Avatar Entity DID, Class properties, 3D head/appearance, and account name."""
    from .wire_properties import CLASS_DID_INFO, encode_prop_id

    new_data = data
    new_hdr = hdr

    # 1. Fixed-width 8-byte player IID replacement (exact 8B -> 8B, never alters length!)
    for ref_iid in _REF_IIDS:
        if ref_iid in new_data:
            new_data = new_data.replace(ref_iid, char_iid[:8])
        if len(new_hdr) >= 14 and ref_iid in new_hdr:
            new_hdr = new_hdr.replace(ref_iid, char_iid[:8])

    # 2. Account name replacement in classic `01 02` `81 0E` (e.g. #00781 on :9001)
    if (
        len(new_hdr) == 14
        and new_hdr[:2] == b"\x01\x02"
        and new_hdr[10:12] == b"\x81\x0E"
        and _REF_ACCT in new_data
    ):
        new_data = new_data.replace(_REF_ACCT, _encode_turbine_utf16(subscription or "DDO_OFFLINE_SUB"))
        new_hdr = new_hdr[:12] + struct.pack("<H", len(new_data))

    # 3. Player spawn object (`04 40 ... 80 83` #00751): full Entity DID + 3D Head/Hair/Horns/Av_* + Name!
    if len(new_hdr) >= 10 and new_hdr[:2] == b"\x04\x40" and new_hdr[6:8] == b"\x80\x83":
        new_hdr, new_data = _patch_8083_player_appearance(
            new_hdr,
            new_data,
            entity_did=entity_did,
            char_name=char_name,
            gender_enum=gender_enum,
            roster_34_blob=roster_34_blob,
        )

    # 3b. Character sheet class sync (`Character_PrimaryClass_Cache` 0x10003F88 on `02 40 .. 5e`
    #     and initial 1-level `Character_<Class>Level` in `01 10 01 00` player-create fragments).
    if class_did:
        if (
            len(new_hdr) >= 7
            and new_hdr[:2] == b"\x02\x40"
            and new_hdr[6] == 0x5E
            and len(new_data) == 7
            and new_data[:3] == b"\x00\x7F\x88"
        ):
            new_data = b"\x00\x7F\x88" + struct.pack("<I", class_did & 0xFFFFFFFF)
        elif len(new_hdr) >= 4 and new_hdr[:4] == b"\x01\x10\x01\x00":
            cls_info = CLASS_DID_INFO.get(class_did)
            if cls_info is not None:
                target_enc = encode_prop_id(cls_info[0])
                if len(target_enc) == 2:
                    for old_enc in (b"\x47\x51", b"\x47\x58"):  # Rogue 0x10000751, Sorcerer 0x10000758
                        if old_enc + b"\x01" in new_data:
                            new_data = new_data.replace(old_enc + b"\x01", target_enc + b"\x01")

    # 4. Never freeze player movement on beach spawn (`Movement_Frozen` 0x2AC = False!)
    if (
        len(new_hdr) >= 7
        and new_hdr[:2] == b"\x04\x40"
        and new_hdr[6] == 0x5F
        and new_data == b"\x00\x02\xac\x01"
    ):
        new_data = b"\x00\x02\xac\x00"

    # 5. Synchronize embedded 8-byte LE physics/spawn timestamps with live turbine_server_time()!
    now_le = struct.pack("<d", turbine_server_time())
    if (
        len(new_hdr) >= 7
        and new_hdr[0] == 0x03
        and new_hdr[1] in (0x00, 0x40)
        and (new_hdr[5] == 0x53 if new_hdr[1] == 0x40 else (len(new_hdr) >= 14 and new_hdr[13] == 0x53))
        and len(new_data) >= 10
        and new_data[0] == 0x00
        and new_data[1] in (0x04, 0x34, 0x74)
    ):
        new_data = new_data[:2] + now_le + new_data[10:]
    elif (
        len(new_hdr) >= 8
        and new_hdr[0] == 0x04
        and new_hdr[1] in (0x00, 0x40)
        and (new_hdr[6] == 0x4D if new_hdr[1] == 0x40 else (len(new_hdr) >= 16 and new_hdr[14] == 0x4D))
    ):
        # Synchronize embedded 8-byte LE Turbine timestamps (`... 85 41`) in 18B/19B/29B `0x4D` updates
        for ts_off in (8, 9, 19):
            if ts_off + 8 <= len(new_data) and new_data[ts_off + 6 : ts_off + 8] == b"\x85\x41":
                new_data = new_data[:ts_off] + now_le + new_data[ts_off + 8 :]
                break

    return new_hdr, new_data


def _is_other_online_player_sub_object(hdr: bytes, char_iid: bytes) -> bool:
    """Return True if a sub-object addresses another live online player from the capture (not our character).

    In DDO, player character IIDs always have high 32-bit `0x022A0000` (bytes `4..8 == 00 00 2a 02`)
    and low 32-bit `>= 0x0100`. Filtering other online players keeps Stormreach cleanly single-player!
    """
    iid = b""
    if len(hdr) >= 16 and hdr[0] == 0x04 and hdr[1] in (0x10, 0x14):
        iid = hdr[8:16]  # fragmented: <fidx> <fcnt> come before the instance id
    elif len(hdr) >= 14 and hdr[0] == 0x04 and hdr[1] in (0x00, 0x04):
        iid = hdr[6:14]
    elif len(hdr) >= 13 and hdr[:2] == b"\x03\x00":
        iid = hdr[5:13]
    if len(iid) != 8:
        return False
    if iid[4:8] != b"\x00\x00\x2A\x02":
        return False
    if iid in _REF_IIDS or iid == char_iid[:8]:
        return False
    lo_id = struct.unpack_from("<I", iid, 0)[0]
    return lo_id >= 0x0100


def _repack_stream_entry(
    session: TurbineSession,
    entry: dict,
    transfer: PendingZoneTransfer,
    include_server_time: bool = False,
    zone_init_word: Optional[bytes] = None,
    filter_other_players: bool = True,
) -> Optional[bytes]:
    """Re-pack one extracted stream entry with live player IID/Entity/Name and exact split checksum."""
    pieces_raw: list[list[str]] = entry["pieces"]
    out_body = bytearray()
    act = bytearray(ACTION_DATA)

    if zone_init_word is not None:
        act[2] |= 0x01
        out_body.extend(zone_init_word[:4])
    if include_server_time:
        act[0] |= 0x01
        out_body.extend(struct.pack(">d", turbine_server_time()))

    kept_any = False
    for h_hex, d_hex in pieces_raw:
        h = bytes.fromhex(h_hex)
        d = bytes.fromhex(d_hex)
        if filter_other_players and _is_other_online_player_sub_object(h, transfer.char_iid):
            continue
        kept_any = True
        h, d = _patch_sub_object_for_player(
            h,
            d,
            char_iid=transfer.char_iid,
            entity_did=transfer.entity_did,
            char_name=transfer.char_name,
            gender_enum=transfer.gender_enum,
            subscription=transfer.subscription,
            roster_34_blob=transfer.roster_34_blob,
            class_did=transfer.class_did,
        )
        out_body.extend(h)
        out_body.extend(d)

    if not kept_any and not include_server_time and zone_init_word is None:
        return None
    return pack_world_packet(session, bytes(act), bytes(out_body))


def build_enter_world_logon_packets(
    session: TurbineSession,
    transfer: PendingZoneTransfer,
    zone_ip: str = "127.0.0.1",
    zone_port: int = 9001,
    data_dir: Path = DEFAULT_DATA_DIR,
) -> list[bytes]:
    """Build the complete `:9000` Enter World burst (`#00750..#00852`) including `00000802` Zone Handoff!"""
    stream = _load_stream(data_dir / "enter_world_logon.json.gz")
    if not stream:
        # Minimal fallback: just send the Zone Handoff packet so client connects to :9001!
        return [build_zone_handoff_packet(session, transfer.handoff_token, zone_ip=zone_ip, zone_port=zone_port)]

    packets: list[bytes] = []
    for entry in stream:
        if entry.get("kind") == "handoff":
            packets.append(
                build_zone_handoff_packet(
                    session,
                    transfer.handoff_token,
                    zone_ip=zone_ip,
                    zone_port=zone_port,
                    flags=bytes.fromhex(entry.get("flags_hex", "360000d7")),
                )
            )
        else:
            pkt = _repack_stream_entry(session, entry, transfer, filter_other_players=False)
            if pkt is not None:
                packets.append(pkt)
    return packets


# "the_grotto" has always meant the *starting beach* (Shipwreck Shore wake-up, grotto_zone_spawn.json.gz)
# and is the launcher's default start zone. The Grotto *dungeon* (data/zones/the_grotto.json.gz, imported
# from the real capture) needs its own name, otherwise entering the dungeon reloaded the beach.
GROTTO_DUNGEON_SLUG = "the_grotto_dungeon"


def is_shipwreck_shore_slug(zone_slug: str) -> bool:
    """True for any stream slug that spawns on Shipwreck Shore (starting beach)."""
    return (zone_slug or "").strip().lower() in ("", "the_grotto", "grotto", "shipwreck_shore")


def catalog_zone_slug(stream_slug: str) -> str:
    """Zone name used by the zone catalog (spawns, portals) for a server stream slug."""
    slug = (stream_slug or "").strip().lower()
    if slug == GROTTO_DUNGEON_SLUG:
        return "the_grotto"          # the catalog's "the_grotto" rows are the dungeon
    if is_shipwreck_shore_slug(slug):
        return "shipwreck_shore"     # the starting beach
    return slug


# Zone streams built at runtime for areas never recorded (areas.prepare_area_zone): slug -> path.
SYNTHETIC_STREAMS: dict[str, Path] = {}


def resolve_zone_stream_path(zone_slug: str, data_dir: Path = DEFAULT_DATA_DIR) -> Path:
    """Resolve the `.json.gz` world-stream path for `zone_slug` (defaulting to The Grotto starter)."""
    slug = (zone_slug or "the_grotto").strip().lower()
    if slug in SYNTHETIC_STREAMS:
        return SYNTHETIC_STREAMS[slug]
    if slug == GROTTO_DUNGEON_SLUG:
        dungeon = data_dir / "zones" / "the_grotto.json.gz"
        if dungeon.exists():
            return dungeon
    if is_shipwreck_shore_slug(slug):
        return data_dir / "grotto_zone_spawn.json.gz"
    candidate = data_dir / "zones" / f"{slug}.json.gz"
    if candidate.exists():
        return candidate
    return data_dir / "grotto_zone_spawn.json.gz"

# Entity movement/transform: `03 00 02 <u16 seq> <8B iid> 53 <u16 len>` (per-entity sequence).
# Body: `00 <flags> <f64 server_time> <mode> [fields by flags] <landblock u32> <pos_flags u8>
#        [room u16 if pos_flags & 8] <f32 x y z> <yaw u8 | quaternion f32x4 if mode & 0x10> <pos_seq u8>`
# flags: 0x08 u8 motion state, 0x10 vx, 0x20 vy, 0x40 vz (f32 each, in that order), 0x01 u32 (players),
#        0x02 / 0x04 carry no data. mode 0x04 = attach to a parent object instead of a world position.
# Verified on 14,424 live messages (every one consumed exactly, all coordinates in range).
ENTITY_53_STATE = 0x08
ENTITY_53_VX = 0x10
ENTITY_53_VY = 0x20
ENTITY_53_VZ = 0x40
ENTITY_53_U01 = 0x01


def position_extra_len(landblock: int) -> int:
    """Bytes between the position byte and x in a position block (`<u32 landblock> <u8> <extra> <xyz>`).

    Set by bits 6-7 of the landblock's low byte, measured on every reply in the zone recordings and
    the 2026-12 live captures: `..df` (outdoors) 0, `..9f` 1, `..5f` (dungeons/interiors: the u16
    room) 2, `..1f` 3."""
    return 3 - ((landblock >> 6) & 0x03)


def parse_entity_53(data: bytes) -> Optional[dict[str, object]]:
    """Decode the body of a `03 00 02 <seq> <iid> 53` entity movement/transform update."""
    try:
        if len(data) < 11 or data[0] != 0:
            return None
        f = data[1]
        out: dict[str, object] = {"flags": f, "time": struct.unpack_from("<d", data, 2)[0], "mode": data[10]}
        p = 11
        if data[10] & 0x04:
            out["parent_iid"] = data[p : p + 8].hex()
            out["attach"] = data[p + 8 :].hex()
            return out
        if f & ENTITY_53_STATE:
            out["state"] = data[p]
            p += 1
        for bit, key in ((ENTITY_53_VX, "vx"), (ENTITY_53_VY, "vy"), (ENTITY_53_VZ, "vz")):
            if f & bit:
                out[key] = struct.unpack_from("<f", data, p)[0]
                p += 4
        if f & ENTITY_53_U01:
            out["u01"] = struct.unpack_from("<I", data, p)[0]
            p += 4
        landblock = struct.unpack_from("<I", data, p)[0]
        out["landblock"] = landblock
        pos_flags = data[p + 4]
        out["pos_flags"] = pos_flags
        p += 5
        extra = position_extra_len(landblock)
        out["pos_extra"] = data[p : p + extra].hex()
        if extra == 2:
            out["room"] = struct.unpack_from("<H", data, p)[0]
        p += extra
        out["x"], out["y"], out["z"] = struct.unpack_from("<fff", data, p)
        p += 12
        if data[10] & 0x10:
            out["quat"] = struct.unpack_from("<ffff", data, p)
            p += 16
        else:
            out["yaw"] = data[p]
            p += 1
        if p < len(data):
            out["pos_seq"] = data[p]
        return out
    except (struct.error, IndexError):
        return None


def build_entity_move_53(
    seq_u16: int,
    iid: bytes,
    landblock: int,
    x: float,
    y: float,
    z: float,
    yaw_byte: int,
    *,
    pos_flags: int = 0,
    room: Optional[int] = None,
    vx: Optional[float] = None,
    vy: Optional[float] = None,
    vz: Optional[float] = None,
    state: Optional[int] = None,
    game_time: Optional[float] = None,
    pos_seq: int = 0,
) -> bytes:
    """Build a `03 00 02 <seq> <iid> 53` movement update (an NPC walking, a monster chasing)."""
    flags = 0x04
    body = b""
    if state is not None:
        flags |= ENTITY_53_STATE
        body += bytes([state & 0xFF])
    for bit, val in ((ENTITY_53_VX, vx), (ENTITY_53_VY, vy), (ENTITY_53_VZ, vz)):
        if val is not None:
            flags |= bit
            body += struct.pack("<f", float(val))
    if room is not None:
        pos_flags |= 0x08
    pos = struct.pack("<I", landblock & 0xFFFFFFFF) + bytes([pos_flags & 0xFF])
    if pos_flags & 0x08:
        pos += struct.pack("<H", (room or 0) & 0xFFFF)
    pos += struct.pack("<fff", float(x), float(y), float(z)) + bytes([yaw_byte & 0xFF, pos_seq & 0xFF])
    t_val = float(game_time) if game_time is not None else turbine_server_time()
    data = bytes([0x00, flags]) + struct.pack("<d", t_val) + b"\x00" + body + pos
    hdr = b"\x03\x00\x02" + struct.pack("<H", seq_u16 & 0xFFFF) + iid[:8] + b"\x53" + struct.pack("<H", len(data))
    return hdr + data


_TRAILER_ANCHOR = b"\x10\x01"
_LADDER_TRAILER_ANCHOR = b"\x00\x03\x02"
_STANCE_TRAILER_ANCHOR = b"\x00\x02\x08"


def parse_physics_75(data: bytes) -> Optional[dict[str, object]]:
    """Decode the body of a server `03 40 05 <seq> 75` physics reply.

    Layout (verified against `dndclient64.exe` `FUN_1404f5090` and live captures):
      `<u8 0><u8 vel_flags> <u32 tick> <u32 landblock> <u8 pos_flags> <pos_extra>`
      `<f32 x> <f32 y> <f32 z> <u8 yaw> <u8 contact> <f32 per velocity flag bit 0x02..0x40> <trailer>`
    Velocity bits: 0x01 boolean ground flag, 0x02 vx, 0x04 vy, 0x08 ladder climb_vz,
    0x10/0x20 correction/speed floats, 0x40 vertical speed (jump/fall/swim).
    Trailers: `10 01 ...` (20/21/22/24/25B standard), `00 03 02 ...` (25B ladder climb),
    `00 02 08 ...` (17B stance/airborne).
    """
    if len(data) < 26:
        return None
    vel_flags = data[1]
    tick, landblock = struct.unpack_from("<II", data, 2)
    pos_flags = data[10]
    nvel = sum(1 for bit in (0x02, 0x04, 0x08, 0x10, 0x20, 0x40) if vel_flags & bit)
    default_extra = position_extra_len(landblock)
    extra = default_extra
    for cand in [default_extra] + [k for k in range(0, 5) if k != default_extra]:
        t = 11 + cand + 14 + 4 * nvel
        rem = len(data) - t
        if t + 3 <= len(data) and (
            (data[t : t + 2] == _TRAILER_ANCHOR and rem in (20, 21, 22, 24, 25))
            or (data[t : t + 3] == _LADDER_TRAILER_ANCHOR and rem == 25)
            or (data[t : t + 3] == _STANCE_TRAILER_ANCHOR and rem == 17)
        ):
            extra = cand
            break
    p = 11
    if len(data) < p + extra + 14:
        return None
    pos_extra = bytes(data[p : p + extra])
    room: Optional[int] = struct.unpack_from("<H", pos_extra)[0] if extra == 2 else None
    p += extra
    x, y, z = struct.unpack_from("<fff", data, p)
    p += 12
    yaw = data[p]
    contact = data[p + 1]
    p += 2
    vel_floats: dict[int, float] = {}
    for bit in (0x02, 0x04, 0x08, 0x10, 0x20, 0x40):
        if vel_flags & bit:
            if p + 4 <= len(data):
                vel_floats[bit] = float(struct.unpack_from("<f", data, p)[0])
            p += 4
    trailer = bytes(data[p:])
    is_ladder = len(trailer) == 25 and trailer[:3] == _LADDER_TRAILER_ANCHOR
    if is_ladder:
        airborne = False
    elif len(trailer) >= 10:
        airborne = trailer[9] == 0x03
    else:
        airborne = bool(vel_flags & 0x40)
    return {
        "vel_flags": vel_flags,
        "ground_flag": bool(vel_flags & 0x01),
        "tick": tick,
        "landblock": landblock,
        "pos_flags": pos_flags,
        "pos_extra": pos_extra,
        "room": room,
        "x": float(x),
        "y": float(y),
        "z": float(z),
        "yaw": yaw,
        "contact": contact,
        "vx": vel_floats.get(0x02),
        "vy": vel_floats.get(0x04),
        "vel_10": vel_floats.get(0x10),
        "vel_20": vel_floats.get(0x20),
        "trailer": trailer,
        "vz": vel_floats.get(0x40),
        "swim_vz": vel_floats.get(0x40) if len(trailer) >= 20 and trailer[9] == 0x06 else None,
        "climb_vz": vel_floats.get(0x08) if is_ladder else None,
        "airborne": airborne,
    }


def inspect_zone_stream_state(zone_slug: str, data_dir: Path = DEFAULT_DATA_DIR, *, _augmented: bool = True) -> dict[str, object]:
    """Scan a zone stream to extract exact ending sub-channel sequence counters and player spawn pose.

    Also returns the zone's physics-reply template (position flags, room, contact byte, trailers)
    and every (room, x, y, z) the real server reported along the captured walkthrough, which the
    server uses to know which dungeon room the player is in and how high the floor is.
    """
    raw_stream = _load_stream(resolve_zone_stream_path(zone_slug, data_dir=data_dir))
    stream = with_map_note_npcs(zone_slug, raw_stream, data_dir) if _augmented else raw_stream
    max_0440 = 0
    max_0240 = 0
    max_0340_05 = 0
    entity_max: dict[bytes, int] = {}
    entity_channels: dict[bytes, int] = {}
    entity_0300_max: dict[bytes, int] = {}
    cell_id = 0x578C65DF
    x, y, z = 48.0, 121.0, 208.5
    yaw = 0xEA
    pos_flags = 0
    pos_extra: Optional[bytes] = None
    room: Optional[int] = None
    contact: Optional[int] = None
    ground_trailer: Optional[bytes] = None
    move_trailer: Optional[bytes] = None
    path_samples: list[tuple[Optional[int], float, float, float]] = []
    ground_samples: list[tuple[int, float, float, float]] = []  # (landblock, x, y, z) where the player stood
    ground_counts: dict[bytes, int] = {}
    have_pose = False
    for entry in stream:
        for hh, dh in entry.get("pieces", []):
            h = bytes.fromhex(hh)
            d = bytes.fromhex(dh)
            if len(h) >= 6 and h[:4] == b"\x04\x40\x01\x00":
                max_0440 = max(max_0440, struct.unpack_from("<H", h, 4)[0])
            elif len(h) >= 6 and h[:4] in (b"\x02\x40\x01\x00", b"\x02\x50\x01\x00"):
                max_0240 = max(max_0240, struct.unpack_from("<H", h, 4)[0])
            elif len(h) >= 14 and h[:2] == b"\x04\x00" and h[2:4] in (b"\x01\x00", b"\x02\x00"):
            # `04 00 01 00` world objects / zone starter items, `04 00 02 00` inventory items (loot, quest rewards)
                eiid = h[6:14]
                entity_channels[eiid] = h[2]
                eseq = struct.unpack_from("<H", h, 4)[0]
                # `-1` default: an entity whose only update is #0 must still be recorded (next = 1).
                if eseq > entity_max.get(eiid, -1):
                    entity_max[eiid] = eseq
            elif len(h) >= 13 and h[:3] == b"\x03\x00\x02":
                eiid = h[5:13]
                eseq = struct.unpack_from("<H", h, 3)[0]
                if eseq > entity_0300_max.get(eiid, -1):
                    entity_0300_max[eiid] = eseq
                if len(h) >= 14 and h[13] == 0x53:
                    # NPCs and monsters mostly stand on the ground: extra samples for terrain calibration.
                    mv = parse_entity_53(d)
                    if mv is not None and "x" in mv and all(abs(float(mv[k])) < 1e5 for k in ("x", "y", "z")):  # type: ignore[arg-type]
                        ground_samples.append((int(mv["landblock"]), float(mv["x"]), float(mv["y"]), float(mv["z"])))  # type: ignore[arg-type]
            elif len(h) >= 6 and h[:3] == b"\x03\x40\x05":
                max_0340_05 = max(max_0340_05, struct.unpack_from("<H", h, 3)[0])
                if h[5] == 0x75:
                    ph = parse_physics_75(d)
                    if ph is not None and all(abs(float(ph[k])) < 1e5 for k in ("x", "y", "z")):
                        # Only standing/running positions are floor heights; mid-jump ones are up to
                        # ~1.25 m in the air and would lift the player off the ground.
                        if not ph["airborne"]:
                            path_samples.append((ph["room"], ph["x"], ph["y"], ph["z"]))  # type: ignore[arg-type]
                            ground_samples.append((int(ph["landblock"]), float(ph["x"]), float(ph["y"]), float(ph["z"])))  # type: ignore[arg-type]
                        if not have_pose:
                            have_pose = True
                            cell_id = int(ph["landblock"])  # type: ignore[arg-type]
                            x, y, z = float(ph["x"]), float(ph["y"]), float(ph["z"])  # type: ignore[arg-type]
                            yaw = int(ph["yaw"])  # type: ignore[arg-type]
                            pos_flags = int(ph["pos_flags"])  # type: ignore[arg-type]
                            pos_extra = ph["pos_extra"]  # type: ignore[assignment]
                            room = ph["room"]  # type: ignore[assignment]
                            contact = int(ph["contact"])  # type: ignore[arg-type]
                        tr = ph["trailer"]
                        if ph["airborne"] or len(tr) != 20:  # type: ignore[arg-type]
                            pass
                        elif ph["vel_flags"] == 0:
                            ground_counts[tr] = ground_counts.get(tr, 0) + 1  # type: ignore[index]
                        elif ph["vel_flags"] in (0x02, 0x04, 0x06) and move_trailer is None:
                            move_trailer = tr  # type: ignore[assignment]
            elif len(h) >= 6 and h[:3] == b"\x03\x40\x02" and h[5] == 0x53 and len(d) >= 27:
                # Fallback player spawn pose from `03 40 02 ... 53`
                if not have_pose:
                    cell_id = struct.unpack_from("<I", d, 11)[0]
                    x, y, z = struct.unpack_from("<fff", d, 16)
    if ground_counts:
        # The standing reply the real server sent most often (one sent mid-stop can still carry
        # the moving bit 0x10 in byte 6).
        ground_trailer = max(ground_counts.items(), key=lambda kv: kv[1])[0]
    if ground_trailer is not None and len(ground_trailer) >= 20:
        g = bytearray(ground_trailer)
        g[6] &= ~0x10 & 0xFF
        ground_trailer = bytes(g)
    return {
        "next_0440": (max_0440 + 1) & 0xFFFF or 1,
        "next_0240": (max_0240 + 1) & 0xFFFF or 1,
        "next_0340_05": (max_0340_05 + 1) & 0xFFFF or 1,
        "entity_next": {k: ((v + 1) & 0xFFFF or 1) for k, v in entity_max.items()},
        "entity_channels": entity_channels,
        "entity_0300_next": {k: ((v + 1) & 0xFFFF or 1) for k, v in entity_0300_max.items()},
        "cell_id": cell_id,
        "x": float(x),
        "y": float(y),
        "z": float(z),
        "yaw": int(yaw),
        "pos_flags": pos_flags,
        "pos_extra": pos_extra,
        "room": room,
        "contact": contact,
        "ground_trailer": ground_trailer,
        "move_trailer": move_trailer,
        "path_samples": path_samples,
        "ground_samples": ground_samples,
    }


def _extract_player_attach_entries(data_dir: Path = DEFAULT_DATA_DIR) -> list[dict]:
    """Extract the 4 `0x8084` player-character attachment fragments from `grotto_zone_spawn.json.gz`
    so fresh logins into any non-starter Stormreach zone still attach the player avatar cleanly!
    """
    base = _load_stream(data_dir / "grotto_zone_spawn.json.gz")
    if len(base) < 5:
        return []
    attach: list[dict] = []
    # Packets 2, 3, 4 are frags 0, 1, 2; packet 1's first piece is frag 3
    for idx in (2, 3, 4):
        attach.append(base[idx])
    if base[1].get("pieces"):
        attach.append({"kind": "data", "seq": 0, "pieces": [base[1]["pieces"][0]]})
    return attach


def _stream_has_8084(stream: list[dict]) -> bool:
    for entry in stream[:10]:
        for hh, _dh in entry.get("pieces", []):
            if "8084" in hh:
                return True
    return False


def build_zone_stage_packets(
    session: TurbineSession,
    transfer: PendingZoneTransfer,
    stage: int,
    batch_size: int = 48,
    data_dir: Path = DEFAULT_DATA_DIR,
) -> tuple[list[bytes], bool]:
    """Build Zone Instance (`:9001`) spawn packets for ANY imported zone in clean paced batches.

    - `stage == 0` (immediately on Zone ACK): Sends the first 18 packets (Account init `0x810E`,
      player attachment `0x8084` on initial login if not already in the zone stream, terrain/landblocks,
      and player spawn coordinates).
    - `stage >= 1`: Streams remaining NPCs, quests, doors, and world objects in `batch_size` batches.
    """
    stream_path = resolve_zone_stream_path(transfer.zone_slug, data_dir=data_dir)
    stream = with_map_note_npcs(transfer.zone_slug, _load_stream(stream_path), data_dir)
    if not stream:
        return [], True

    stage0_count = 18
    if stage == 0:
        subset = stream[:stage0_count]
        packets: list[bytes] = []
        needs_attach = transfer.initial_login and not _stream_has_8084(stream)
        for idx, entry in enumerate(subset):
            if idx == 0:
                pkt0 = _repack_stream_entry(
                    session,
                    entry,
                    transfer,
                    include_server_time=True,
                    zone_init_word=bytes.fromhex("02000080"),
                )
                if pkt0 is not None:
                    packets.append(pkt0)
                if needs_attach:
                    for att_entry in _extract_player_attach_entries(data_dir=data_dir):
                        apkt = _repack_stream_entry(session, att_entry, transfer, filter_other_players=False)
                        if apkt is not None:
                            packets.append(apkt)
            else:
                pkt = _repack_stream_entry(session, entry, transfer)
                if pkt is not None:
                    packets.append(pkt)
        return packets, len(stream) <= stage0_count

    start = stage0_count + (stage - 1) * batch_size
    if start >= len(stream):
        return [], True
    subset = stream[start : start + batch_size]
    packets = [p for entry in subset if (p := _repack_stream_entry(session, entry, transfer)) is not None]
    done = (start + len(subset)) >= len(stream)
    return packets, done


def build_grotto_zone_stage_packets(
    session: TurbineSession,
    transfer: PendingZoneTransfer,
    stage: int,
    batch_size: int = 48,
    data_dir: Path = DEFAULT_DATA_DIR,
) -> tuple[list[bytes], bool]:
    """Backwards-compatible alias for `build_zone_stage_packets()`."""
    return build_zone_stage_packets(
        session=session,
        transfer=transfer,
        stage=stage,
        batch_size=batch_size,
        data_dir=data_dir,
    )


JEETS_SHIMIS_IID = bytes.fromhex("3ad517b004002a03")
_JEETS_STEPS_CACHE: Optional[list[list[dict]]] = None
_JEETS_WALK_CACHE: Optional[list[dict]] = None


def load_jeets_walk_to_camp_entries(data_dir: Path = DEFAULT_DATA_DIR) -> list[dict]:
    """Load the 48 verified Jeets beach-to-camp movement & voiceover entries (`#5129..#5540`)."""
    global _JEETS_WALK_CACHE
    if _JEETS_WALK_CACHE is None:
        path = data_dir / "jeets_walk_to_camp.json.gz"
        if not path.exists():
            _JEETS_WALK_CACHE = []
        else:
            with gzip.open(path, "rt", encoding="utf-8") as fh:
                _JEETS_WALK_CACHE = json.load(fh)
    return list(_JEETS_WALK_CACHE or [])


def build_npc_script_entry_packet(
    session: TurbineSession,
    transfer: PendingZoneTransfer,
    entry: dict,
    combat_state: Optional[object] = None,
) -> Optional[bytes]:
    """Repack one scripted NPC walk/speech entry with renumbered sub-channels & live timestamps."""
    renum = _renumber_entry_subchannels(entry, combat_state, {})
    return _repack_stream_entry(session, renum, transfer, filter_other_players=False)


def _renumber_entry_subchannels(
    entry: dict,
    combat_state: Optional[object],
    frag_0250_map: dict[int, int],
    seq_0240_map: Optional[dict[int, int]] = None,
) -> dict:
    """Renumber ordered sub-channel sequence IDs (`02 40`, `02 50`, `04 40`, `04 00`) in a captured
    dialogue/quest entry so DDO's ordered channels execute them immediately without buffering!
    """
    if combat_state is None:
        return entry
    new_pieces: list[list[str]] = []
    for hh, dh in entry.get("pieces", []):
        h = bytearray(bytes.fromhex(hh))
        if len(h) >= 6 and h[:4] == b"\x02\x40\x01\x00":
            orig_id = struct.unpack_from("<H", h, 4)[0]
            if seq_0240_map is not None and orig_id in seq_0240_map:
                struct.pack_into("<H", h, 4, seq_0240_map[orig_id])
            else:
                struct.pack_into("<H", h, 4, combat_state.next_chat_seq())
        elif len(h) >= 6 and h[:4] == b"\x02\x50\x01\x00":
            orig_id = struct.unpack_from("<H", h, 4)[0]
            if seq_0240_map is not None and orig_id in seq_0240_map:
                struct.pack_into("<H", h, 4, seq_0240_map[orig_id])
            else:
                if orig_id not in frag_0250_map:
                    frag_0250_map[orig_id] = combat_state.next_chat_seq()
                struct.pack_into("<H", h, 4, frag_0250_map[orig_id])
        elif len(h) >= 6 and h[:4] == b"\x04\x40\x01\x00":
            struct.pack_into("<H", h, 4, combat_state.next_sub_seq())
        elif len(h) >= 14 and h[:4] == b"\x04\x00\x01\x00":
            eiid = bytes(h[6:14])
            orig_seq = struct.unpack_from("<H", h, 4)[0]
            if eiid not in combat_state.entity_seqs:
                # Brand-new entity created by this script (e.g. Jeets' starter weapon + ammo). Its
                # per-entity channel MUST start at the captured value (0x0000 for a fresh 0x8081 create);
                # renumbering it to 1 made the client wait forever for update #0, so the item never appeared.
                combat_state.entity_seqs[eiid] = (orig_seq + 1) & 0xFFFF
            else:
                struct.pack_into("<H", h, 4, combat_state.next_entity_seq(eiid))
        elif len(h) >= 13 and h[:3] == b"\x03\x00\x02":
            eiid = bytes(h[5:13])
            orig_seq = struct.unpack_from("<H", h, 3)[0]
            seq_map = getattr(combat_state, "entity_0300_seqs", None)
            if isinstance(seq_map, dict):
                if eiid not in seq_map:
                    seq_map[eiid] = (orig_seq + 1) & 0xFFFF or 1
                else:
                    struct.pack_into("<H", h, 3, combat_state.next_entity_0300_seq(eiid))
        new_pieces.append([h.hex(), dh])
    return {"kind": entry.get("kind", "data"), "seq": entry.get("seq", 0), "pieces": new_pieces}


# Jeets' starter-weapon grant (dialogue step 6 in jeets_dialogue.json.gz). The capture picked the
# "Light Crossbow and Bolts" option, so the recorded packets create these two items:
JEETS_WEAPON_GRANT_STEP = 6
JEETS_GRANT_WEAPON_IID = bytes.fromhex("d9db17b004002a03")
JEETS_GRANT_AMMO_IID = bytes.fromhex("dadb17b004002a03")
CAPTURED_CROSSBOW_DID = 0x7001580E
CAPTURED_CROSSBOW_ICON_DID = 0x410022A9
CAPTURED_BOLTS_DID = 0x700033FB
CAPTURED_BOLTS_ICON_DID = 0x41009995
# Order of Jeets' 7-weapon menu as shown in-game.
JEETS_WEAPON_MENU = [
    "Great Axe",
    "Heavy Mace",
    "Long Sword",
    "Quarterstaff",
    "Light Crossbow and Bolts",
    "Longbow and Arrows",
    "Rapier",
]

# Official Korthos starter-weapon defaults extracted from client_gamelogic.dat
_DEFAULT_STARTER_WEAPONS: dict[str, dict[str, Optional[int]]] = {
    "Great Axe": {"did": 0x7000B8F0, "icon_did": 0x410051BB, "ammo_did": None, "ammo_icon_did": None},
    "Heavy Mace": {"did": 0x7000B8F2, "icon_did": 0x410050DC, "ammo_did": None, "ammo_icon_did": None},
    "Long Sword": {"did": 0x7000B8F3, "icon_did": 0x410051A8, "ammo_did": None, "ammo_icon_did": None},
    "Quarterstaff": {"did": 0x7000B8F1, "icon_did": 0x4100516A, "ammo_did": None, "ammo_icon_did": None},
    "Light Crossbow and Bolts": {
        "did": CAPTURED_CROSSBOW_DID,
        "icon_did": CAPTURED_CROSSBOW_ICON_DID,
        "ammo_did": CAPTURED_BOLTS_DID,
        "ammo_icon_did": CAPTURED_BOLTS_ICON_DID,
    },
    "Longbow and Arrows": {
        "did": 0x70018C06,
        "icon_did": 0x410050F8,
        "ammo_did": 0x700033FA,
        "ammo_icon_did": 0x410022F0,
    },
    "Rapier": {"did": 0x7000B8F4, "icon_did": 0x4100517A, "ammo_did": None, "ammo_icon_did": None},
}


def load_starter_weapon_map(data_dir: Path = DEFAULT_DATA_DIR) -> dict[str, dict]:
    """Return {menu name: {"did", "icon_did", "ammo_did", "ammo_icon_did"}} from data/starter_weapons.json."""
    out: dict[str, dict] = {name: dict(vals) for name, vals in _DEFAULT_STARTER_WEAPONS.items()}
    p = data_dir / "starter_weapons.json"
    if p.exists():
        try:
            saved = json.loads(p.read_text(encoding="utf-8"))
            for name, v in (saved.get("weapons") or {}).items():
                if name in out and isinstance(v, dict):
                    def _p(key: str) -> Optional[int]:
                        raw_v = v.get(key)
                        if raw_v is None:
                            return None
                        return int(raw_v, 0) if isinstance(raw_v, str) else int(raw_v)

                    out[name] = {
                        "did": _p("did"),
                        "icon_did": _p("icon_did") or out[name].get("icon_did"),
                        "ammo_did": _p("ammo_did"),
                        "ammo_icon_did": _p("ammo_icon_did") or out[name].get("ammo_icon_did"),
                    }
        except (OSError, ValueError, TypeError):
            pass
    return out


def resolve_jeets_weapon_choice(choice_idx: int, data_dir: Path = DEFAULT_DATA_DIR) -> tuple[str, Optional[int], Optional[int]]:
    """Map the clicked option of Jeets' weapon menu to (name, weapon_did, ammo_did)."""
    # The client reports the clicked option's position (0 = "Take the Great Axe.") for options that
    # lead on (dialog 29) and -1 for the menu's one exit-type option (dialog 7), which in Jeets' menu
    # is "Take a Rapier." (string table 0x25007FFC; option records in jeets_dialogue step 5).
    if 0 <= choice_idx < len(JEETS_WEAPON_MENU):
        name = JEETS_WEAPON_MENU[choice_idx]
    elif choice_idx == -1:
        name = "Rapier"
    else:
        name = "Light Crossbow and Bolts"
    info = load_starter_weapon_map(data_dir).get(name) or {}
    return name, info.get("did"), info.get("ammo_did")


# StringInfo labels `10 7f 00 00 <token> <table>` in string table 0x25007FFC (Jeets / Cellimas lines).
_JEETS_SHOOT_LINE = bytes.fromhex("107f0000") + struct.pack("<II", 0x0AE40152, 0x25007FFC)  # "Go ahead, see if you can shoot it."
_JEETS_SWING_LINE = bytes.fromhex("107f0000") + struct.pack("<II", 0x0AE40153, 0x25007FFC)  # "Go ahead, give it a few swings."


def _apply_weapon_choice_to_entry(
    entry: dict,
    weapon_did: int,
    ammo_did: Optional[int],
    weapon_icon_did: Optional[int] = None,
    ammo_icon_did: Optional[int] = None,
) -> dict:
    """Swap the captured crossbow (and icon) for `weapon_did`; drop or swap bolts depending on `ammo_did`."""
    cross_le = struct.pack("<I", CAPTURED_CROSSBOW_DID)
    cross_ico_le = struct.pack("<I", CAPTURED_CROSSBOW_ICON_DID)
    bolts_le = struct.pack("<I", CAPTURED_BOLTS_DID)
    bolts_ico_le = struct.pack("<I", CAPTURED_BOLTS_ICON_DID)
    new_pieces: list[list[str]] = []
    for hh, dh in entry.get("pieces", []):
        h = bytes.fromhex(hh)
        d = bytes.fromhex(dh)
        touches_ammo = JEETS_GRANT_AMMO_IID in h or JEETS_GRANT_AMMO_IID in d
        if touches_ammo and ammo_did is None:
            continue  # melee weapon: no bolts
        if JEETS_GRANT_WEAPON_IID in h and cross_le in d:
            d = d.replace(cross_le, struct.pack("<I", weapon_did), 1)
            if weapon_icon_did is not None and cross_ico_le in d:
                d = d.replace(cross_ico_le, struct.pack("<I", weapon_icon_did), 1)
        if touches_ammo and ammo_did is not None and bolts_le in d:
            d = d.replace(bolts_le, struct.pack("<I", ammo_did), 1)
            if ammo_icon_did is not None and bolts_ico_le in d:
                d = d.replace(bolts_ico_le, struct.pack("<I", ammo_icon_did), 1)
        if ammo_did is None and _JEETS_SHOOT_LINE in d:
            # Jeets' grant line is a client string token; melee picks get his melee line.
            d = d.replace(_JEETS_SHOOT_LINE, _JEETS_SWING_LINE)
        new_pieces.append([h.hex(), d.hex()])
    return {"kind": entry.get("kind", "data"), "seq": entry.get("seq", 0), "pieces": new_pieces}


def build_jeets_dialogue_step_packets(
    session: TurbineSession,
    transfer: PendingZoneTransfer,
    step: int,
    combat_state: Optional[object] = None,
    data_dir: Path = DEFAULT_DATA_DIR,
    weapon_did: Optional[int] = None,
    ammo_did: Optional[int] = None,
    weapon_icon_did: Optional[int] = None,
    ammo_icon_did: Optional[int] = None,
) -> tuple[list[bytes], bool]:
    """Build checksum-verified Jeets Shimis dialogue & quest-advancement packets for `step` (0..10).

    For the weapon-grant step, pass `weapon_did` (and `ammo_did` for ranged picks, None for melee)
    to hand out the weapon the player actually chose instead of the captured crossbow.
    """
    global _JEETS_STEPS_CACHE
    if _JEETS_STEPS_CACHE is None:
        path = data_dir / "jeets_dialogue.json.gz"
        if not path.exists():
            return [], True
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            _JEETS_STEPS_CACHE = json.load(fh)
    steps = _JEETS_STEPS_CACHE or []
    if step < 0 or step >= len(steps):
        return [], True
    if step == JEETS_WEAPON_GRANT_STEP and weapon_did is not None and weapon_icon_did is None:
        for info in load_starter_weapon_map(data_dir).values():
            if info.get("did") == weapon_did:
                weapon_icon_did = info.get("icon_did")
                if ammo_did is not None and ammo_icon_did is None:
                    ammo_icon_did = info.get("ammo_icon_did")
                break
    frag_0250_map: dict[int, int] = {}
    seq_0240_map: dict[int, int] = {}
    if combat_state is not None:
        orig_chat_seqs: set[int] = set()
        for entry in steps[step]:
            for hh, _dh in entry.get("pieces", []):
                hb = bytes.fromhex(hh)
                if len(hb) >= 6 and hb[:4] in (b"\x02\x40\x01\x00", b"\x02\x50\x01\x00"):
                    orig_chat_seqs.add(struct.unpack_from("<H", hb, 4)[0])
        for orig_s in sorted(orig_chat_seqs):
            seq_0240_map[orig_s] = combat_state.next_chat_seq()
    pkts: list[bytes] = []
    for entry in steps[step]:
        if step == JEETS_WEAPON_GRANT_STEP and weapon_did is not None:
            entry = _apply_weapon_choice_to_entry(
                entry,
                weapon_did,
                ammo_did,
                weapon_icon_did=weapon_icon_did,
                ammo_icon_did=ammo_icon_did,
            )
            if not entry["pieces"]:
                continue
        renum = _renumber_entry_subchannels(entry, combat_state, frag_0250_map, seq_0240_map=seq_0240_map)
        p = _repack_stream_entry(session, renum, transfer, filter_other_players=False)
        if p is not None:
            pkts.append(p)
    return pkts, (step + 1) >= len(steps)


def _packed_len(n: int) -> bytes:
    return bytes([n]) if n < 0x80 else struct.pack(">H", 0x8000 | n)


def build_npc_dialogue_packets(
    session: TurbineSession,
    transfer: PendingZoneTransfer,
    npc_iid: bytes,
    body: Optional[bytes],
    combat_state: Optional[object] = None,
    data_dir: Path = DEFAULT_DATA_DIR,
) -> list[bytes]:
    """Send a dialogue RPC and update its talk target. A missing body closes the window."""
    if body is None:
        entry = {"kind": "data", "seq": 0, "pieces": [
            ["0240010000005e0b", "00507f0000000000000000"],
            ["02400100000080bd0900", "000a00738500000000"],
        ]}
        packet = build_npc_script_entry_packet(session, transfer, entry, combat_state=combat_state)
        return [packet] if packet is not None else []
    global _JEETS_STEPS_CACHE
    if _JEETS_STEPS_CACHE is None:
        path = data_dir / "jeets_dialogue.json.gz"
        if not path.exists():
            return []
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            _JEETS_STEPS_CACHE = json.load(fh)
    template = (_JEETS_STEPS_CACHE or [[]])[4][0]
    (h0, d0), (h1, _d1) = template["pieces"][:2]
    from .dialogue_builder import show_dialogue_rpc

    rpc = show_dialogue_rpc(body)
    d0b = bytes.fromhex(d0)
    d0b = d0b[:3] + npc_iid + d0b[11:]
    h1b = bytes.fromhex(h1)
    h1b = h1b[: h1b.find(b"\x80\xbd") + 2] + _packed_len(len(rpc))
    entry = {"kind": template.get("kind", "data"), "seq": template.get("seq", 0),
             "pieces": [[h0, d0b.hex()], [h1b.hex(), rpc.hex()]]}
    renum = _renumber_entry_subchannels(entry, combat_state, {})
    pkt = _repack_stream_entry(session, renum, transfer, filter_other_players=False)
    return [pkt] if pkt is not None else []


def parse_say_chat_message(sub_body: bytes) -> Optional[str]:
    """Extract UTF-16LE local `/say` chat text from a C->S `0x80BD` `00 8e 00 a5 83` RPC."""
    idx = sub_body.find(b"\x00\x8e\x00\xa5\x83")
    if idx == -1:
        return None
    # Format after 5B RPC header: <u32 len> <flag 0x01> <u32 seq> <00 00 00> <u16 0x1097> <u8 char_cnt> <UTF-16LE>
    marker = sub_body.find(b"\x10\x97\x00", idx)
    if marker == -1 or marker + 4 >= len(sub_body):
        return None
    char_cnt = sub_body[marker + 3]
    text_start = marker + 4
    text_end = text_start + char_cnt * 2
    if char_cnt == 0 or text_end > len(sub_body):
        return None
    try:
        return sub_body[text_start:text_end].decode("utf-16-le", errors="ignore").strip()
    except Exception:
        return None


_ZONE_SHORT_ALIASES: dict[str, str] = {
    "grotto": GROTTO_DUNGEON_SLUG,
    "grotto_dungeon": GROTTO_DUNGEON_SLUG,
    "the_grotto_dungeon": GROTTO_DUNGEON_SLUG,
    "start": "the_grotto",
    "shore": "shipwreck_shore",
    "beach": "shipwreck_shore",
    "korthos": "korthos_village",
    "harbor": "the_harbor",
    "market": "the_marketplace",
    "marketplace": "the_marketplace",
    "jorasco": "house_jorasco_enclave",
    "kundarak": "house_kundarak_enclave",
    "cannith": "house_cannith_enclave",
    "deneith": "house_deneith_enclave",
    "phiarlan": "house_phiarlan_enclave",
    "inspired": "the_inspired_quarter",
    "gate": "the_gatekeepers_grove",
    "gatekeepers": "the_gatekeepers_grove",
    "hall": "hall_of_heroes_eberron",
    "heroes": "hall_of_heroes_eberron",
    "heyton": "heyton_s_rest",
    "heytons": "heyton_s_rest",
    "storehouse": "the_storehouse_s_secret",
    "crystal": "the_cannith_crystal",
    "cannith_crystal": "the_cannith_crystal",
    "collaborator": "the_collaborator",
    "sahuagin": "stopping_the_sahuagin",
    "stopping": "stopping_the_sahuagin",
    "wavecrest": "the_wavecrest_tavern",
    "island": "korthos_island",
    "korthos_island": "korthos_island",
    "dinghy": "the_leaky_dinghy",
    "tavern": "the_leaky_dinghy",
}


def resolve_zone_alias(query: str, data_dir: Path = DEFAULT_DATA_DIR) -> Optional[str]:
    """Resolve a user-friendly zone name or alias to an available zone slug."""
    q = (query or "").strip().lower().replace("-", "_").replace(" ", "_")
    if not q:
        return None
    if q in _ZONE_SHORT_ALIASES:
        return _ZONE_SHORT_ALIASES[q]
    zones_dir = data_dir / "zones"
    available = sorted(p.stem.replace(".json", "") for p in zones_dir.glob("*.json.gz")) if zones_dir.exists() else []
    if q in available:
        return q
    for slug in available:
        if q in slug:
            return slug
    return None

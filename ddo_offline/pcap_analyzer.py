"""Offline Turbine v2 .pcap / .pcapng / .jsonl Packet Dissector & Opcode Cataloger.

Zero external dependencies (Python standard library only). Reads standard Wireshark
`.pcap` and `.pcapng` files (as well as local `captures/ddo_udp_*.jsonl` logs) completely
offline, tracks Turbine v2 UDP sessions (`SYN` -> `SYNACK` -> `ACK`), derives ISAAC
checksum tables, decompresses BOTH C->S (`32,496` leaves) and S->C (`32,628` leaves)
Huffman bitstreams via `client_general.dat`, splits `00 00 00 06` DataObject fragments,
extracts UTF-16LE/ASCII strings, and cross-references DDO's 51,035 binary properties.
"""

from __future__ import annotations

import json
import re
import struct
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Optional

from .huffman import DDO_WORLD_C2S_GUID, DDO_WORLD_S2C_GUID, TurbineHuffmanDecoder
from .rules_db import OfflineRulesDB
from .turbine_protocol import (
    ACTION_ACK,
    ACTION_SYN,
    ACTION_SYNACK,
    IsaacGenerator,
    TurbineHeader,
    parse_data_objects,
    turbine_data_checksum,
    turbine_header_checksum,
)
from .udp_server import inspect_turbine_datagram

TURBINE_DEFAULT_PORT_RANGES = ((9000, 9100), (2900, 2910))


@dataclass(slots=True)
class UdpDatagram:
    index: int
    timestamp: float
    src_ip: str
    src_port: int
    dst_ip: str
    dst_port: int
    payload: bytes


def _is_turbine_port(port: int) -> bool:
    for lo, hi in TURBINE_DEFAULT_PORT_RANGES:
        if lo <= port <= hi:
            return True
    return False


def _format_ipv4(raw4: bytes) -> str:
    return f"{raw4[0]}.{raw4[1]}.{raw4[2]}.{raw4[3]}"


_LLC_SNAP_IPV4 = b"\xaa\xaa\x03\x00\x00\x00\x08\x00"


def _wifi_ip_offset(frame: bytes) -> Optional[int]:
    """Offset of the IPv4 header in an 802.11 data frame (LLC/SNAP encapsulated), else None.

    Header is 24 bytes, +6 with four addresses (ToDS+FromDS), +2 for QoS data, +4 with HT control.
    """
    if len(frame) < 32:
        return None
    fc0, fc1 = frame[0], frame[1]
    if (fc0 & 0x0C) != 0x08:  # not a data frame
        return None
    hdr = 24
    if (fc1 & 0x03) == 0x03:
        hdr += 6
    if fc0 & 0x80:
        hdr += 2
        if fc1 & 0x80:
            hdr += 4
    if frame[hdr : hdr + 8] == _LLC_SNAP_IPV4:
        return hdr + 8
    return None


def _extract_udp_from_frame(frame: bytes, linktype: int) -> Optional[tuple[str, int, str, int, bytes]]:
    """Extract `(src_ip, src_port, dst_ip, dst_port, udp_payload)` from a link-layer frame."""
    off = 0
    if linktype == 105:  # IEEE 802.11
        off = _wifi_ip_offset(frame)
        if off is None:
            return None
    elif linktype == 1:  # Ethernet (DLT_EN10MB)
        if len(frame) < 14:
            return None
        eth_type = struct.unpack_from(">H", frame, 12)[0]
        off = 14
        while eth_type in (0x8100, 0x88A8) and off + 4 <= len(frame):
            eth_type = struct.unpack_from(">H", frame, off + 2)[0]
            off += 4
        if eth_type != 0x0800:
            # Windows pktmon on a Wi-Fi adapter writes raw 802.11 frames but labels them Ethernet.
            wifi_off = _wifi_ip_offset(frame)
            if wifi_off is None:
                return None
            off = wifi_off
    elif linktype in (0, 108):  # BSD/Npcap Loopback (4-byte AF family)
        if len(frame) < 4:
            return None
        af_le = struct.unpack_from("<I", frame, 0)[0]
        af_be = struct.unpack_from(">I", frame, 0)[0]
        if af_le != 2 and af_be != 2:
            return None
        off = 4
    elif linktype in (101, 228):  # Raw IP / IPv4
        off = 0
    elif linktype == 113:  # Linux SLL
        if len(frame) < 16 or struct.unpack_from(">H", frame, 14)[0] != 0x0800:
            return None
        off = 16
    elif linktype == 276:  # Linux SLL2
        if len(frame) < 20 or struct.unpack_from(">H", frame, 0)[0] != 0x0800:
            return None
        off = 20
    else:
        return None

    if off + 20 > len(frame):
        return None
    ver_ihl = frame[off]
    if (ver_ihl >> 4) != 4:
        return None
    ihl = (ver_ihl & 0x0F) * 4
    if ihl < 20 or off + ihl + 8 > len(frame):
        return None
    proto = frame[off + 9]
    if proto != 17:  # UDP
        return None
    ip_total_len = struct.unpack_from(">H", frame, off + 2)[0]
    ip_end = min(len(frame), off + ip_total_len) if ip_total_len >= ihl + 8 else len(frame)
    src_ip = _format_ipv4(frame[off + 12 : off + 16])
    dst_ip = _format_ipv4(frame[off + 16 : off + 20])

    udp_off = off + ihl
    if udp_off + 8 > ip_end:
        return None
    src_port, dst_port, udp_len = struct.unpack_from(">HHH", frame, udp_off)
    data_start = udp_off + 8
    data_end = min(ip_end, udp_off + udp_len) if udp_len >= 8 else ip_end
    return src_ip, src_port, dst_ip, dst_port, frame[data_start:data_end]


def iter_pcap_udp(path: str | Path) -> Iterator[UdpDatagram]:
    """Yield `UdpDatagram` records from a classic `.pcap`, `.pcapng`, or `.jsonl` file."""
    p = Path(path)
    if p.suffix.lower() == ".jsonl":
        for idx, line in enumerate(p.read_text(encoding="utf-8").splitlines()):
            if not line.strip():
                continue
            row = json.loads(line)
            raw = bytes.fromhex(row["raw_hex"])
            ch = row.get("channel", "world")
            srv_port = 9000 if ch == "world" else 2900
            rem_ip = row.get("remote_ip", "127.0.0.1")
            rem_port = int(row.get("remote_port", 50000))
            if row.get("direction") == "S->C":
                yield UdpDatagram(idx, float(idx) * 0.01, "127.0.0.1", srv_port, rem_ip, rem_port, raw)
            else:
                yield UdpDatagram(idx, float(idx) * 0.01, rem_ip, rem_port, "127.0.0.1", srv_port, raw)
        return

    blob = p.read_bytes()
    if len(blob) < 24:
        return

    magic = blob[:4]
    # 1. PCAPNG (Section Header Block magic = 0x0A0D0D0A)
    if magic == b"\x0a\x0d\x0d\x0a":
        pos = 0
        end = len(blob)
        endian = "<"
        ifaces: list[tuple[int, float]] = []
        pkt_idx = 0
        while pos + 12 <= end:
            btype = struct.unpack_from(endian + "I", blob, pos)[0]
            blen = struct.unpack_from(endian + "I", blob, pos + 4)[0]
            if btype == 0x0A0D0D0A:
                bom = blob[pos + 8 : pos + 12]
                endian = "<" if bom == b"\x4d\x3c\x2b\x1a" else ">"
                blen = struct.unpack_from(endian + "I", blob, pos + 4)[0]
                ifaces = []
            if blen < 12 or pos + blen > end:
                break
            body = blob[pos + 8 : pos + blen - 4]
            if btype == 0x00000001 and len(body) >= 8:  # IDB
                linktype = struct.unpack_from(endian + "H", body, 0)[0]
                ifaces.append((linktype, 1e-6))
            elif btype == 0x00000006 and len(body) >= 20:  # EPB
                iface_id, ts_hi, ts_lo, cap_len, _orig_len = struct.unpack_from(endian + "5I", body, 0)
                frame = body[20 : 20 + cap_len]
                lt, scale = ifaces[iface_id] if iface_id < len(ifaces) else (1, 1e-6)
                ts = ((ts_hi << 32) | ts_lo) * scale
                udp = _extract_udp_from_frame(frame, lt)
                if udp is not None:
                    yield UdpDatagram(pkt_idx, ts, *udp)
                    pkt_idx += 1
            elif btype == 0x00000003 and len(body) >= 4:  # SPB
                frame = body[4:]
                lt = ifaces[0][0] if ifaces else 1
                udp = _extract_udp_from_frame(frame, lt)
                if udp is not None:
                    yield UdpDatagram(pkt_idx, 0.0, *udp)
                    pkt_idx += 1
            pos += blen
        return

    # 2. Classic PCAP
    if magic == b"\xd4\xc3\xb2\xa1":
        endian, ts_div = "<", 1_000_000.0
    elif magic == b"\xa1\xb2\xc3\xd4":
        endian, ts_div = ">", 1_000_000.0
    elif magic == b"\x4d\x3c\xb2\xa1":
        endian, ts_div = "<", 1_000_000_000.0
    elif magic == b"\xa1\xb2\x3c\x4d":
        endian, ts_div = ">", 1_000_000_000.0
    else:
        raise ValueError(f"Unrecognized capture file format (magic={magic.hex()})")

    _ver_maj, _ver_min, _tz, _sigfigs, _snaplen, linktype = struct.unpack_from(
        endian + "HHiiii", blob, 4
    )
    pos = 24
    end = len(blob)
    pkt_idx = 0
    while pos + 16 <= end:
        ts_sec, ts_sub, incl_len, _orig_len = struct.unpack_from(endian + "4I", blob, pos)
        pos += 16
        if pos + incl_len > end:
            break
        frame = blob[pos : pos + incl_len]
        pos += incl_len
        udp = _extract_udp_from_frame(frame, linktype)
        if udp is not None:
            yield UdpDatagram(pkt_idx, ts_sec + ts_sub / ts_div, *udp)
            pkt_idx += 1


def _extract_strings_preview(data: bytes) -> list[str]:
    out: list[str] = []
    for m in re.finditer(rb"(?:[\x20-\x7e]\x00){3,}", data):
        s = m.group().decode("utf-16-le", errors="ignore").strip()
        if s and s not in out:
            out.append(s)
    for m in re.finditer(rb"[\x20-\x7e]{4,}", data):
        s = m.group().decode("ascii", errors="ignore").strip()
        if s and s not in out:
            out.append(s)
    return out[:8]


def _scan_property_hints(data: bytes, prop_map: dict[int, str]) -> list[str]:
    """Spot likely DDO 2-byte big-endian property IDs (e.g. 0x0919 Account_IPAddr) in payloads."""
    if not prop_map or len(data) < 4:
        return []
    found: list[str] = []
    # Check 00 <hi> <lo> (Turbine wire property update prefix) & 4-byte LE DIDs
    for i in range(0, min(len(data) - 2, 128)):
        if data[i] == 0x00:
            pid16 = (data[i + 1] << 8) | data[i + 2]
            if pid16 >= 0x0100 and pid16 in prop_map:
                label = f"0x{pid16:04X}:{prop_map[pid16]}"
                if label not in found:
                    found.append(label)
    return found[:6]


def _strip_transport_prefixes(action: bytes, payload: bytes) -> bytes:
    """Skip leading ConfirmSequence / TimeSync / ServerTime / Telemetry fields before DataObjects."""
    pos = 0
    end = len(payload)
    # ConfirmSequence (bit 0x40 in action[2]) -> 4B uint32
    if (action[2] & 0x40) and pos + 4 <= end:
        pos += 4
    # ServerTime (0x01 in action[0], without 0x02) -> 8B IEEE-754 double
    if (action[0] & 0x03) == 0x01 and pos + 8 <= end:
        pos += 8
    # Client TimeSync (0x03 in action[0]) -> 8B double + 4B ms
    elif (action[0] & 0x03) == 0x03 and pos + 12 <= end:
        pos += 12
    # Client byte-count telemetry (0x08 in action[0]) -> 6B
    if (action[0] & 0x08) and pos + 6 <= end:
        pos += 6
    # If fragment header `01 <dir> <ch> 04 ... 00 06` starts slightly later, locate it cleanly
    if pos + 10 <= end and payload[pos] == 0x01 and payload[pos + 8 : pos + 10] == b"\x00\x06":
        return payload[pos:]
    idx = payload.find(b"\x00\x00\x00\x00\x00\x06", pos)
    if idx >= 4 and payload[idx - 4] == 0x01:
        return payload[idx - 4 :]
    return payload[pos:]


@dataclass
class FlowState:
    client_ep: tuple[str, int]
    server_ep: tuple[str, int]
    channel: str = "world"
    client_version: str = ""
    subscription: str = ""
    server_id: int = 0
    client_sid: int = 0
    seed_server: int = 0
    seed_client: int = 0
    s2c_guid: str = ""
    isaac_server: Optional[IsaacGenerator] = None
    isaac_client: Optional[IsaacGenerator] = None
    packets_c2s: int = 0
    packets_s2c: int = 0


def analyze_capture(
    capture_path: str | Path,
    general_dat_path: Optional[str | Path] = None,
    db_path: Optional[str | Path] = None,
    port_filter: Optional[int] = None,
    include_packets: bool = False,
) -> dict[str, Any]:
    """Dissect a `.pcap`, `.pcapng`, or `.jsonl` capture into a structured Turbine v2 report."""
    c2s_dec: Optional[TurbineHuffmanDecoder] = None
    s2c_dec: Optional[TurbineHuffmanDecoder] = None
    if general_dat_path and Path(general_dat_path).exists():
        c2s_dec = TurbineHuffmanDecoder.from_client_general_dat(general_dat_path, guid=DDO_WORLD_C2S_GUID)
        s2c_dec = TurbineHuffmanDecoder.from_client_general_dat(general_dat_path, guid=DDO_WORLD_S2C_GUID)

    prop_map: dict[int, str] = {}
    if db_path and Path(db_path).exists():
        with OfflineRulesDB(db_path) as db:
            prop_map = {
                int(r["prop_id"]): str(r["name"])
                for r in db.conn.execute("SELECT prop_id, name FROM ddo_properties").fetchall()
            }

    flows: dict[frozenset[tuple[str, int]], FlowState] = {}
    opcode_catalog: dict[str, dict[str, Any]] = {}
    packets_out: list[dict[str, Any]] = []
    stats: dict[str, int] = defaultdict(int)

    for dgram in iter_pcap_udp(capture_path):
        if port_filter is not None:
            if dgram.src_port != port_filter and dgram.dst_port != port_filter:
                continue
        else:
            if not (_is_turbine_port(dgram.src_port) or _is_turbine_port(dgram.dst_port)):
                # Still accept if payload looks like a Turbine SYN
                if not (len(dgram.payload) >= 22 and dgram.payload[:2] == b"\x00\x00" and dgram.payload[6:10] == ACTION_SYN):
                    continue

        stats["udp_packets"] += 1
        src_ep = (dgram.src_ip, dgram.src_port)
        dst_ep = (dgram.dst_ip, dgram.dst_port)
        fkey = frozenset((src_ep, dst_ep))
        raw = dgram.payload

        # 1. Check unencrypted session-setup packets (SYN / SYNACK / ACK)
        uhdr = TurbineHeader.unpack_unencrypted(raw)
        if uhdr is not None and uhdr.action in (ACTION_SYN, ACTION_SYNACK, ACTION_ACK):
            body = raw[22 : 22 + uhdr.data_length]
            if uhdr.action == ACTION_SYN:
                cr = inspect_turbine_datagram(raw, channel="world", remote_addr=src_ep).connect_request or {}
                ver = str(cr.get("version_string", ""))
                ch = "chat" if "chat" in ver.lower() or (2900 <= dgram.dst_port <= 2910) else "world"
                flow = FlowState(
                    client_ep=src_ep,
                    server_ep=dst_ep,
                    channel=ch,
                    client_version=ver,
                    subscription=str(cr.get("subscription", "")),
                )
                flow.packets_c2s += 1
                flows[fkey] = flow
                stats["syn"] += 1
                if include_packets:
                    packets_out.append({"idx": dgram.index, "dir": "C->S", "ch": ch, "type": "SYN", "version": ver, "sub": flow.subscription})
                continue

            flow = flows.get(fkey)
            if uhdr.action == ACTION_SYNACK and len(body) >= 28:
                if flow is None:
                    ch = "chat" if (2900 <= dgram.src_port <= 2910) else "world"
                    flow = FlowState(client_ep=dst_ep, server_ep=src_ep, channel=ch)
                    flows[fkey] = flow
                _z, assigned_sid, seed_srv, seed_cli = struct.unpack_from(">HHII", body, 16)
                flow.server_id = uhdr.session_id
                flow.client_sid = assigned_sid
                flow.seed_server = seed_srv
                flow.seed_client = seed_cli
                flow.s2c_guid = body[28:44].hex() if len(body) >= 44 else ""
                flow.isaac_server = IsaacGenerator(seed_srv)
                flow.isaac_client = IsaacGenerator(seed_cli)
                flow.packets_s2c += 1
                stats["synack"] += 1
                if include_packets:
                    packets_out.append({
                        "idx": dgram.index,
                        "dir": "S->C",
                        "ch": flow.channel,
                        "type": "SYNACK",
                        "sid": assigned_sid,
                        "seed_server": f"0x{seed_srv:08X}",
                        "seed_client": f"0x{seed_cli:08X}",
                        "s2c_guid": flow.s2c_guid,
                    })
                continue

            if uhdr.action == ACTION_ACK:
                if flow is not None:
                    flow.packets_c2s += 1
                stats["ack"] += 1
                if include_packets:
                    packets_out.append({"idx": dgram.index, "dir": "C->S", "ch": flow.channel if flow else "world", "type": "ACK"})
                continue

        # 2. In-session packet (raw20 OR Huffman-compressed!)
        flow = flows.get(fkey)
        if flow is None:
            # Infer direction from port
            if _is_turbine_port(dgram.dst_port):
                flow = FlowState(client_ep=src_ep, server_ep=dst_ep, channel="chat" if dgram.dst_port < 3000 else "world")
            else:
                flow = FlowState(client_ep=dst_ep, server_ep=src_ep, channel="chat" if dgram.src_port < 3000 else "world")
            flows[fkey] = flow

        direction = "C->S" if src_ep == flow.client_ep else "S->C"
        if direction == "C->S":
            flow.packets_c2s += 1
        else:
            flow.packets_s2c += 1

        # Decode framing: raw20 -> sid+00 -> Huffman
        uncomp: Optional[tuple[TurbineHeader, bytes]] = None
        framing = "unknown"
        if len(raw) >= 20:
            rhdr = TurbineHeader.unpack_raw20(raw[:20])
            if rhdr is not None and rhdr.data_length == len(raw) - 20:
                uncomp = (rhdr, raw[20:])
                framing = "raw20"
        if uncomp is None:
            u2 = TurbineHeader.unpack_session_uncompressed(raw)
            if u2 is not None:
                uncomp = u2
                framing = "sid+00"
        if uncomp is None and flow.channel == "world":
            dec = c2s_dec if direction == "C->S" else s2c_dec
            if dec is not None:
                de = dec.decompress(raw)
                if de is not None and len(de) >= 20:
                    dhdr = TurbineHeader.unpack_raw20(de[:20])
                    if dhdr is not None and dhdr.data_length == len(de) - 20:
                        uncomp = (dhdr, de[20:])
                        framing = "huffman"

        if uncomp is None:
            stats["undecoded"] += 1
            continue

        shdr, spayload = uncomp
        stats[f"decoded_{framing}"] += 1

        # Optional ISAAC checksum verification
        chk_ok: Optional[bool] = None
        uses_isaac = bool(shdr.action[3] & 0x02)
        gen = flow.isaac_client if direction == "C->S" else flow.isaac_server
        if gen is not None and not (shdr.action[3] & 0x04):
            xor_v = gen.xor_for_sequence(shdr.sequence_number) if uses_isaac else 0
            exp = turbine_header_checksum(
                shdr.session_id,
                shdr.data_length,
                shdr.action,
                shdr.sequence_number,
                turbine_data_checksum(spayload),
                shdr.ack_nr,
                xor_value=xor_v,
            )
            chk_ok = exp == shdr.checksum

        frags: list[dict[str, Any]] = []
        if shdr.action[3] & 0x04:  # DataObject bit!
            frag_bytes = _strip_transport_prefixes(shdr.action, spayload)
            frags = parse_data_objects(frag_bytes)
            stats["data_packets"] += 1
            stats["fragments"] += len(frags)
            for fobj in frags:
                raw_data = bytes.fromhex(str(fobj["data_hex"]))
                strs = _extract_strings_preview(raw_data)
                prop_hints = _scan_property_hints(raw_data, prop_map)
                fobj["strings"] = strs
                fobj["property_hints"] = prop_hints

                key = f"{direction}:{flow.channel}:0x{str(fobj['ident_hex']).upper()}"
                cat = opcode_catalog.get(key)
                if cat is None:
                    cat = {
                        "direction": direction,
                        "channel": flow.channel,
                        "ident_hex": str(fobj["ident_hex"]).upper(),
                        "count": 0,
                        "min_len": fobj["length"],
                        "max_len": fobj["length"],
                        "channels": [],
                        "sample_strings": [],
                        "property_hints": [],
                        "sample_hex": str(fobj["data_hex"])[:96],
                    }
                    opcode_catalog[key] = cat
                cat["count"] += 1
                cat["min_len"] = min(cat["min_len"], int(fobj["length"]))
                cat["max_len"] = max(cat["max_len"], int(fobj["length"]))
                ch_b = int(fobj["channel"])
                if ch_b not in cat["channels"]:
                    cat["channels"].append(ch_b)
                for s in strs:
                    if s not in cat["sample_strings"] and len(cat["sample_strings"]) < 6:
                        cat["sample_strings"].append(s)
                for ph in prop_hints:
                    if ph not in cat["property_hints"] and len(cat["property_hints"]) < 8:
                        cat["property_hints"].append(ph)

        if include_packets:
            packets_out.append(
                {
                    "idx": dgram.index,
                    "dir": direction,
                    "ch": flow.channel,
                    "framing": framing,
                    "act": shdr.action.hex(),
                    "seq": shdr.sequence_number,
                    "ack": f"0x{shdr.ack_nr:08X}",
                    "len": shdr.data_length,
                    "chk_ok": chk_ok,
                    "fragments": frags,
                }
            )

    flows_summary = [
        {
            "channel": f.channel,
            "client": f"{f.client_ep[0]}:{f.client_ep[1]}",
            "server": f"{f.server_ep[0]}:{f.server_ep[1]}",
            "version": f.client_version,
            "subscription": f.subscription,
            "client_sid": f.client_sid,
            "s2c_guid": f.s2c_guid,
            "packets_c2s": f.packets_c2s,
            "packets_s2c": f.packets_s2c,
        }
        for f in flows.values()
    ]

    result: dict[str, Any] = {
        "capture_file": str(capture_path),
        "codebooks": {
            "c2s_leaves": c2s_dec.leaf_count if c2s_dec else 0,
            "s2c_leaves": s2c_dec.leaf_count if s2c_dec else 0,
        },
        "stats": dict(stats),
        "flows": flows_summary,
        "opcodes": sorted(opcode_catalog.values(), key=lambda x: (-x["count"], x["direction"], x["ident_hex"])),
    }
    if include_packets:
        result["packets"] = packets_out
    return result

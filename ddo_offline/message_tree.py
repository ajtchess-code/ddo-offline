"""Message tree for decoded captures: packet -> sub-objects -> decoded fields.

Modelled on aclogview (the Asheron's Call log viewer): every packet is a node with its header flags
(named after AC2's NetPacket flags, see `ddo_world_flow.PACKET_FLAG_NAMES`), and every sub-object is
a child named after what it is (physics reply, movement frame, object creation...) with the fields
this project can decode. Works on the records written by the capture tool, so it needs no game files.
"""

from __future__ import annotations

import struct
from typing import Any, Iterable, Optional

from .ddo_world_flow import packet_flag_names, parse_entity_53, parse_physics_75

MAX_HEX = 512  # bytes of data hex kept per sub-object


def _hexcut(b: bytes) -> str:
    return b[:MAX_HEX].hex() + ("..." if len(b) > MAX_HEX else "")


def classify_piece(header: bytes, data: bytes, direction: str) -> dict[str, Any]:
    """Name a sub-object and decode what is known about it."""
    from .capture_decode import (
        CLIENT_REQUEST_TYPES,
        OBJECT_OPS,
        PLAYER_CHANNEL_OPS,
        decode_move_frame,
        decode_ui_message,
    )

    h, d = header, data
    node: dict[str, Any] = {"header": h.hex(), "size": len(d)}
    fields: dict[str, Any] = {}
    name = "sub-object"
    if not d and len(h) in (4, 6, 8):
        name = "optional header"
    elif h[:3] == b"\x03\x40\x05" and len(h) > 5 and h[5] == 0x75:
        name = "physics reply (03 40 05 .. 75)"
        ph = parse_physics_75(d)
        if ph:
            fields = {k: (v.hex() if isinstance(v, (bytes, bytearray)) else v) for k, v in ph.items()}
            fields["landblock"] = f"0x{int(ph['landblock']):08x}"  # type: ignore[arg-type]
    elif h[:3] == b"\x03\x40\x02" and len(h) > 5 and h[5] == 0x27:
        name = "movement frame (03 40 02 .. 27)"
        fields = decode_move_frame(d) or {}
    elif h[:3] == b"\x03\x00\x02" and len(h) >= 14 and h[13] == 0x53:
        name = "object move (03 00 02 .. 53)"
        mv = parse_entity_53(d)
        if mv:
            fields = {k: v for k, v in mv.items() if k != "time"}
            if "landblock" in fields:
                fields["landblock"] = f"0x{int(fields['landblock']):08x}"
        fields["iid"] = h[5:13].hex()
    elif h[:2] in (b"\x04\x10", b"\x04\x14"):
        name = "object message fragment (04 10)"
        if len(h) >= 17:
            fields = {"channel": struct.unpack_from("<H", h, 2)[0], "fragment": f"{h[6]}/{h[7]}", "iid": h[8:16].hex()}
    elif h[:2] in (b"\x04\x00", b"\x04\x04") and len(h) >= 15:
        op = h[14:16].hex() if h[14] >= 0x80 and len(h) >= 16 else h[14:15].hex()
        name = f"object {OBJECT_OPS.get(op, 'op ' + op)} ({h[:2].hex(' ')} .. {op})"
        fields = {"channel": struct.unpack_from("<H", h, 2)[0], "seq": struct.unpack_from("<H", h, 4)[0], "iid": h[6:14].hex()}
        if op == "8083" and len(d) >= 13:
            fields["did"] = f"0x{struct.unpack_from('<I', d, 9)[0]:08x}"
    elif h[:2] == b"\x04\x40" and len(h) >= 7:
        op = h[6:8].hex() if h[6] >= 0x80 and len(h) >= 8 else h[6:7].hex()
        name = f"own object {OBJECT_OPS.get(op, 'op ' + op)} (04 40 .. {op})"
    elif h[:2] in (b"\x02\x40", b"\x02\x50"):
        op = h[6:8].hex() if len(h) >= 8 and h[6] >= 0x80 else (h[6:7].hex() if len(h) > 6 else "")
        kind = PLAYER_CHANNEL_OPS.get(op, f"op {op}")
        name = f"private channel {kind} ({h[:2].hex(' ')} .. {op})"
        if direction == "S->C":
            ui = decode_ui_message(h, d)
            if ui:
                name = f"UI message: {ui['kind']}"
                fields = dict(ui)
        elif op == "80bd" and len(d) >= 5:
            rtype = struct.unpack_from("<H", d, 1)[0]
            name = f"client request: {CLIENT_REQUEST_TYPES.get(rtype, hex(rtype))}"
            fields = {"type": rtype}
    elif h[:3] == b"\x03\x40\x02" and len(h) > 5 and h[5] == 0x53:
        name = "own move (03 40 02 .. 53)"
        mv = parse_entity_53(d)
        if mv:
            fields = {k: v for k, v in mv.items() if k != "time"}
            if "landblock" in fields:
                fields["landblock"] = f"0x{int(fields['landblock']):08x}"
    elif h[:2] in (b"\x01\x40", b"\x01\x50", b"\x01\x00", b"\x01\x10"):
        op = h[2:4].hex() if len(h) >= 4 and h[2] >= 0x80 else h[2:3].hex()
        name = f"session channel {OBJECT_OPS.get(op, 'op ' + op)} ({h[:2].hex(' ')} .. {op})"
    elif h[:2] == b"\x03\x00":
        name = f"object event (03 00 .. {h[13:14].hex() if len(h) > 13 else '?'})"
    elif h[:2] == b"\x03\x40":
        name = f"own event ({h.hex(' ')[:17]})"
    node["name"] = name
    if fields:
        node["fields"] = fields
    node["data"] = _hexcut(d)
    return node


def build_tree(
    rows: Iterable[dict[str, Any]],
    *,
    start: Optional[float] = None,
    end: Optional[float] = None,
    port: Optional[int] = None,
    direction: Optional[str] = None,
    grep: Optional[str] = None,
    limit: int = 2000,
) -> dict[str, Any]:
    """A `message_tree` report for the Research page."""
    packets: list[dict[str, Any]] = []
    truncated = False
    needle = (grep or "").lower()
    for r in rows:
        t = float(r.get("t", 0.0))
        if start is not None and t < start:
            continue
        if end is not None and t > end:
            break
        if port is not None and r.get("port") != port:
            continue
        if direction and r.get("dir") != direction:
            continue
        act = bytes.fromhex(r["act"]) if r.get("act") else b""
        children = [classify_piece(bytes.fromhex(h), bytes.fromhex(d), str(r.get("dir"))) for h, d in r.get("pieces") or []]
        node = {
            "i": r.get("i"),
            "t": t,
            "dir": r.get("dir"),
            "port": r.get("port"),
            "seq": r.get("seq"),
            "flags": packet_flag_names(act) if act else [str(r.get("framing", ""))],
            "children": children,
        }
        for extra in ("texts", "strings", "marker", "split_error"):
            if r.get(extra):
                node[extra] = r[extra]
        if needle:
            blob = " ".join([*node["flags"], *(c["name"] for c in children), *(node.get("strings") or []),
                             *(node.get("texts") or []), *(c.get("data", "") for c in children)]).lower()
            if needle not in blob:
                continue
        if len(packets) >= limit:
            truncated = True
            break
        packets.append(node)
    return {"schema_version": 1, "kind": "message_tree", "packets": packets, "truncated": truncated,
            "filters": {"start": start, "end": end, "port": port, "dir": direction, "grep": grep, "limit": limit}}

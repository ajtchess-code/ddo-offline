"""Build the Conversation.show_dialogue RPC (interface 0x8573, method 06) from scratch.

Decoded from the recorded Jeets Shimis conversation (December 2026); the builder reproduces every
recorded step byte for byte (tests/test_dialogue_builder.py). Body layout:

    u64 0, f64 180.0                       (interaction range)
    u8 id count, u32 ids                   root id, then per option: option id, record id, label id
    00 00 00 10 72 00
    u32 option count, u32 option ids
    u32 0
    per option:
        7b 05 <record id>
        01000000 <i32 value>               sent back by the client when clicked (0, 1, 2 ... or -1)
        02000000 00000000
        02000000 <u32 dialog>              29 = carry on, 7 = close the window
        02000000 <label id>
        01000000 <u32 closes>              1 when the option ends the conversation
        02000000 <i32 order>               1, 2, 3 ... (-1 for the closing option)
        02000000 <text>                    the option's label
        01000000 00000000 10 0c 00 00, then 00 * 7 between options, 00 00 00 01 after the last
    <text id> <text> 01000000 00          the NPC's line
    01 <text id> <text> 01000000          a second line (window title)
    where <text> = 00 00 00 10 7f 00 00 <u32 token> <u32 table>
    01 01 43 53 00 00 00 <name token> <name table> 01000000 00     the NPC's name
    <u64 NPC object id>

Texts are client string tokens (StringInfo `10 7f 00 00 <token> <table>`), so any line in the
string tables can be shown. The RPC goes out as `00 06 00 73 85 <u32 body length> body` on the
`80 bd` channel, like the recorded steps.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Iterator, Optional

INTERACTION_RANGE = 180.0
DIALOG_CONTINUE = 0x1D
DIALOG_CLOSE = 0x07
# Second text line of every recorded step: token 0x049AE2D5 in table 0x250002F9.
DEFAULT_TITLE = (0x049AE2D5, 0x250002F9)


@dataclass
class Option:
    token: int
    table: int
    value: int
    closes: bool = False

    @property
    def dialog(self) -> int:
        return DIALOG_CLOSE if self.closes else DIALOG_CONTINUE


def _text(token: int, table: int) -> bytes:
    return b"\x00\x00\x00\x10\x7f\x00\x00" + struct.pack("<II", token, table)


def build_show_dialogue_body(
    npc_iid: bytes,
    name: tuple[int, int],
    line: tuple[int, int],
    options: list[Option],
    ids: Optional[Iterator[int]] = None,
    title: tuple[int, int] = DEFAULT_TITLE,
    orders: Optional[list[int]] = None,
    flags: Optional[list[int]] = None,
) -> bytes:
    """`ids` yields fresh object ids (root, then option/record/label per option, then the two text
    ids); `orders` and `flags` override the per-option order / closes fields."""
    if ids is None:
        ids = iter(range(0x00500000, 0x00600000))
    root = next(ids)
    per = [(next(ids), next(ids), next(ids)) for _ in options]
    text_ids = (next(ids), next(ids))
    out = bytearray(b"\x00" * 8 + struct.pack("<d", INTERACTION_RANGE))
    all_ids = [root] + [i for trio in per for i in trio]
    out += bytes([len(all_ids)]) + b"".join(struct.pack("<I", i) for i in all_ids)
    out += bytes.fromhex("000000107200")
    out += struct.pack("<I", len(options)) + b"".join(struct.pack("<I", o) for o, _r, _l in per)
    out += b"\x00" * 4
    for k, (opt, (_oid, rec, lab)) in enumerate(zip(options, per)):
        order = orders[k] if orders else (-1 if opt.closes else k + 1)
        closes = flags[k] if flags else int(opt.closes)
        out += b"\x7b\x05" + struct.pack("<I", rec)
        out += struct.pack("<Ii", 1, opt.value)
        out += struct.pack("<II", 2, 0)
        out += struct.pack("<II", 2, opt.dialog)
        out += struct.pack("<II", 2, lab)
        out += struct.pack("<II", 1, closes)
        out += struct.pack("<Ii", 2, order)
        out += struct.pack("<I", 2) + _text(opt.token, opt.table)
        out += struct.pack("<II", 1, 0) + b"\x10\x0c\x00\x00"
        out += b"\x00" * 7 if k + 1 < len(options) else b"\x00\x00\x00\x01"
    out += struct.pack("<I", text_ids[0]) + _text(*line) + struct.pack("<I", 1) + b"\x00"
    out += b"\x01" + struct.pack("<I", text_ids[1]) + _text(*title) + struct.pack("<I", 1)
    out += bytes.fromhex("01014353000000") + struct.pack("<II", *name) + struct.pack("<I", 1) + b"\x00"
    out += npc_iid
    return bytes(out)


def show_dialogue_rpc(body: bytes) -> bytes:
    """The RPC as it sits in a message after `80 bd`."""
    return b"\x00\x06\x00\x73\x85" + struct.pack("<I", len(body)) + body


def parse_show_dialogue_body(body: bytes) -> dict:
    """Inverse of build_show_dialogue_body (used to check recorded steps)."""
    p = 16
    n = body[p]
    p += 1
    ids = list(struct.unpack_from(f"<{n}I", body, p))
    p += 4 * n + 6
    nopt = struct.unpack_from("<I", body, p)[0]
    p += 4 + 4 * nopt + 4
    options, orders, flags = [], [], []
    for k in range(nopt):
        assert body[p : p + 2] == b"\x7b\x05"
        p += 6
        _, value, _, _, _, dialog, _, _lab, _, closes, _, order = struct.unpack_from("<IiIIIIIIIIIi", body, p)
        p += 48 + 4 + 7
        token, table = struct.unpack_from("<II", body, p)
        p += 8 + 12
        p += 7 if k + 1 < nopt else 4
        options.append(Option(token, table, value, closes=dialog == DIALOG_CLOSE))
        orders.append(order)
        flags.append(closes)
    t0 = struct.unpack_from("<I", body, p)[0]
    line = struct.unpack_from("<II", body, p + 11)
    p += 11 + 8 + 4 + 1
    assert body[p] == 1
    t1 = struct.unpack_from("<I", body, p + 1)[0]
    title = struct.unpack_from("<II", body, p + 12)
    p += 12 + 8 + 4
    assert body[p : p + 7] == bytes.fromhex("01014353000000")
    name = struct.unpack_from("<II", body, p + 7)
    p += 7 + 8 + 4 + 1
    return {
        "ids": ids + [t0, t1],
        "options": options,
        "orders": orders,
        "flags": flags,
        "line": tuple(line),
        "title": tuple(title),
        "name": tuple(name),
        "npc_iid": body[p : p + 8],
        "end": p + 8,
    }

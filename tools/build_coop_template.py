"""Build data/coop_player_template.json: how the live server shows ANOTHER player's character.

Live creates other players with a different message than the one a player gets for their own
character: a multi-fragment `04 10 .. 80 83` whose property collection starts `00 <count>` and holds
~90-165 "remote view" properties (run/attack speeds, cosmetic slots, Ki, stealth, HP...), followed by
a `74` section listing worn equipment. This picks a captured player wearing no equipment, keeps the
properties every player had, and removes everything personal to that player (name, appearance,
instance ids, chat rooms, currency, auctions, text). At runtime coop_world fills in the guest's own
name, head/hair/colours, level and hit points.

Usage: python tools/build_coop_template.py --db <db with ddo_properties> <session dir> [...]
"""

from __future__ import annotations

import gzip
import json
import struct
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ddo_offline.capture_decode import resplit_records  # noqa: E402
from ddo_offline.wire_properties import PropertySchemaCache, read_packed_uint, read_prop_id, read_prop_value  # noqa: E402

OUT = ROOT / "data" / "coop_player_template.json"
# Personal / per-player properties never copied from the captured player.
DROP_SUBSTRINGS = ("Communication_", "Auction_", "Currency_", "Guild", "Friend", "Account", "LFG", "Character_IID",
                   "Character_IsReturning", "Advancement_", "Name")
DROP_TYPES = ("InstanceID", "String", "StringInfo")


def _player_creations(folder: Path) -> list[tuple[str, bytes]]:
    records = []
    for part in sorted(folder.glob("packets.part*.jsonl.gz")):
        with gzip.open(part, "rt", encoding="utf-8") as fh:
            records.extend(json.loads(line) for line in fh if line.strip())
    if not any(r.get("messages") for r in records):
        resplit_records(records)
    out = []
    for r in records:
        for m in r.get("messages", []):
            iid = m.get("iid", "")
            if m["form"] == "0410" and m["op"] == "8083" and iid.endswith("00002a02"):
                out.append((iid, bytes.fromhex(m["data"])))
    return out


def _parse(body: bytes, schema) -> tuple[list[tuple[int, str, str, bytes]], bytes] | None:
    inner = struct.unpack_from("<I", body, 22)[0]
    pc = body[26 : 26 + inner]
    try:
        cnt, pos = read_packed_uint(pc, 1)
        props = []
        for _ in range(cnt):
            start = pos
            pid, pos = read_prop_id(pc, pos)
            name, ptype = schema[pid]
            _v, pos = read_prop_value(pc, pos, ptype, schema)
            props.append((pid, name, ptype, pc[start:pos]))
    except (KeyError, ValueError, IndexError, struct.error):
        return None
    if pos != len(pc) or body[21] != 0x73:
        return None
    return props, body[26 + inner :]


def main(argv: list[str]) -> int:
    if argv[:1] != ["--db"] or len(argv) < 3:
        print(__doc__)
        return 2
    schema = PropertySchemaCache.get(Path(argv[1]))
    parsed = []
    for folder in argv[2:]:
        for iid, body in _player_creations(Path(folder)):
            res = _parse(body, schema)
            if res is not None:
                parsed.append((iid, body, res[0], res[1]))
    if not parsed:
        print("No other-player creations could be parsed.")
        return 1
    seen = Counter(name for _i, _b, props, _t in parsed for name in {p[1] for p in props})
    common = {n for n, c in seen.items() if c == len(parsed)}
    # The barest player: no equipment section, fewest properties.
    iid, body, props, tail = min(parsed, key=lambda x: (len(x[3]), len(x[2])))
    keep = [
        (pid, name, ptype, raw.hex()) for pid, name, ptype, raw in props
        if name in common and ptype not in DROP_TYPES and not any(s in name for s in DROP_SUBSTRINGS)
    ]
    template = {
        "source": "live other-player creation (scrubbed), tools/build_coop_template.py",
        "header": body[:9].hex() + "00000000" + body[13:21].hex(),  # entity DID filled in per guest
        "props": [[pid, name, ptype, raw] for pid, name, ptype, raw in keep],
        "tail": tail.hex() if len(tail) <= 16 else "7402000000000000020e15",
    }
    OUT.write_text(json.dumps(template, indent=1) + "\n", encoding="utf-8")
    print(f"{len(parsed)} players parsed; template from one with {len(props)} properties, kept {len(keep)} -> {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

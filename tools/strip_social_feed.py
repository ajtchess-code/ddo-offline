"""Remove the server-wide social/"who" feed from shipped capture data.

`01 40 80 bd <len> 00 <type> 00 af 85 ...` messages list other real players (character names, levels,
areas). The offline server never needs them, and they must not be shipped. They sit on the unordered
`01 40` channel, so removing them cannot stall the client's ordered channels.

Usage: python tools/strip_social_feed.py [files...]   (default: every data/*.json.gz stream)
"""

from __future__ import annotations

import gzip
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def is_social_feed(h: str, d: str) -> bool:
    return h.startswith("0140") and len(d) >= 10 and d[6:10] == "af85"


def _strip(node):
    removed = 0
    if isinstance(node, dict) and isinstance(node.get("pieces"), list):
        keep = [p for p in node["pieces"] if not (isinstance(p, list) and len(p) == 2 and is_social_feed(p[0], p[1]))]
        removed += len(node["pieces"]) - len(keep)
        node["pieces"] = keep
    if isinstance(node, dict):
        for v in node.values():
            removed += _strip(v)
    elif isinstance(node, list):
        for v in node:
            removed += _strip(v)
    return removed


def main(argv: list[str]) -> int:
    files = [Path(a) for a in argv] or sorted((ROOT / "data").rglob("*.json.gz"))
    total = 0
    for f in files:
        with gzip.open(f, "rt", encoding="utf-8") as fh:
            data = json.load(fh)
        n = _strip(data)
        if n:
            with gzip.open(f, "wt", encoding="utf-8") as fh:
                json.dump(data, fh, separators=(",", ":"))
            print(f"  {f.relative_to(ROOT)}: removed {n}")
            total += n
    print(f"removed {total} social-feed messages")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

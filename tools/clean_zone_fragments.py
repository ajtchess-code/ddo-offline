"""Remove fragments the client can never assemble from the shipped zone/quest streams.

Earlier captures were split with a bug that lost fragment 0 of every fragmented entity message, so
the streams built from them carry fragments 1.. of objects with no fragment 0 (and, because the
other-player filter read their ids at the wrong offset, other players' objects). The server already
skips these at load time (`ddo_world_flow.drop_incomplete_fragments`); this removes them from the
files too, so no other player's data is shipped.

Usage: python tools/clean_zone_fragments.py [files...]   (default: every data/**/*.json.gz stream)
"""

from __future__ import annotations

import gzip
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ddo_offline.ddo_world_flow import drop_incomplete_fragments  # noqa: E402


def main(argv: list[str]) -> int:
    files = [Path(a) for a in argv] or sorted((ROOT / "data").rglob("*.json.gz"))
    total = 0
    for path in files:
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, list):
            continue
        cleaned, removed = drop_incomplete_fragments(data)
        if removed:
            with gzip.open(path, "wt", encoding="utf-8") as fh:
                json.dump(cleaned, fh, separators=(",", ":"))
            print(f"{path.relative_to(ROOT)}: removed {removed} fragment pieces")
            total += removed
    print(f"done: {total} pieces removed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

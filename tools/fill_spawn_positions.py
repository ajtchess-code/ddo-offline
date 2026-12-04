"""Fill object positions missing from data/zone_catalog.json.gz from the zone streams.

Objects in dungeons and interiors were imported without a position (only the plain outdoor form of
the `03 00 02 .. 53` move update was read). Their first move update is in the zone's own stream in
data/zones/, so this reads it from there. Items (iids ending 2a03 etc.) have no world position and
stay at (0, 0, 0).

    python tools/fill_spawn_positions.py
"""

from __future__ import annotations

import gzip
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ddo_offline.ddo_world_flow import _load_stream, parse_entity_53  # noqa: E402


def first_positions(stream_path: Path) -> dict[str, tuple[int, float, float, float]]:
    out: dict[str, tuple[int, float, float, float]] = {}
    for entry in _load_stream(stream_path):
        for hh, dh in entry.get("pieces", []):
            h = bytes.fromhex(hh)
            if h[:3] != b"\x03\x00\x02" or len(h) < 14 or h[13] != 0x53:
                continue
            mv = parse_entity_53(bytes.fromhex(dh))
            if mv and "x" in mv and all(abs(float(mv[k])) < 5000 for k in ("x", "y", "z")):
                out.setdefault(h[5:13].hex(), (int(mv["landblock"]), float(mv["x"]), float(mv["y"]), float(mv["z"])))
    return out


def main() -> int:
    cat_path = ROOT / "data" / "zone_catalog.json.gz"
    cat = json.load(gzip.open(cat_path, "rt", encoding="utf-8"))
    cache: dict[str, dict[str, tuple[int, float, float, float]]] = {}
    filled = 0
    for s in cat["zone_spawns"]:
        if (s["x"], s["y"], s["z"]) != (0.0, 0.0, 0.0):
            continue
        stream = ROOT / "data" / "zones" / f"{s['zone_slug']}.json.gz"
        if s["zone_slug"] not in cache:
            cache[s["zone_slug"]] = first_positions(stream) if stream.exists() else {}
        pos = cache[s["zone_slug"]].get(s["entity_iid"])
        if pos:
            s["cell_id"], s["x"], s["y"], s["z"] = pos
            filled += 1
    with gzip.open(cat_path, "wt", encoding="utf-8") as fh:
        json.dump(cat, fh, separators=(",", ":"))
    print(f"Filled {filled} object positions in {cat_path.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

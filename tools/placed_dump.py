"""List the objects and patrol routes placed in one block of the DDO world.

    python tools/placed_dump.py "C:/.../Dungeons & Dragons Online" 0x80223b05
    python tools/placed_dump.py <ddo dir> 0x80211008 --routes

The id is a cell record 0x802N XXYY (N = region 1-4). Output stays on your machine.
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ddo_offline import templates  # noqa: E402
from ddo_offline.dat_reader import TurbineDatArchive  # noqa: E402
from ddo_offline.placed_objects import parse_placed_objects, patrol_routes  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("ddo_dir", type=Path)
    ap.add_argument("block", type=lambda s: int(s, 16))
    ap.add_argument("--routes", action="store_true", help="only the patrol routes")
    args = ap.parse_args()

    region = (args.block >> 16) & 0xF
    templates.configure(args.ddo_dir)
    defs = templates.property_definitions()
    with TurbineDatArchive(args.ddo_dir / f"client_cell_{region}.dat") as arch:
        entry = arch.find_entry(args.block)
        if entry is None:
            print(f"no record 0x{args.block:08x} in client_cell_{region}.dat")
            return 1
        objs = parse_placed_objects(arch.read_entry_data(entry), args.block, defs)

    print(f"0x{args.block:08x}: {len(objs)} placed objects, groups {dict(Counter(o.group for o in objs))}")
    if not args.routes:
        for o in objs:
            x, y, z = o.position
            print(f"  #{o.id:<5} g{o.group:<3} ({x:8.2f} {y:8.2f} {z:8.2f})  {o.name}")
    for route in patrol_routes(objs):
        pts = " -> ".join(f"({p.position[0]:.0f},{p.position[1]:.0f})" for p in route)
        print(f"  route {route[0].name} [{len(route)}]: {pts}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

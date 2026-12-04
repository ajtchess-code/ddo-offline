"""Check DDO terrain records against the real server's recorded ground positions.

For every zone recording in data/zones/ (and any decoded capture sessions you pass), groups the
ground positions the official server sent by landblock, reads the matching terrain record from each
client_cell_N.dat in your DDO folder, and reports how well `value / 50` (and a fitted line) matches.
Run it on the PC with DDO installed; it reads client_cell_1.dat, which is too big to copy elsewhere.

    python tools/terrain_probe.py "C:/Program Files (x86)/StandingStoneGames/Dungeons & Dragons Online"
    python tools/terrain_probe.py DDO_DIR --sessions captures/sessions/* --output terrain_probe.json

Share the JSON (it holds statistics only, no game data) to help finish decoding the height scale.
"""

from __future__ import annotations

import argparse
import gzip
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ddo_offline.ddo_world_flow import _load_stream, parse_entity_53, parse_physics_75  # noqa: E402
from ddo_offline.terrain import REGIONS, TerrainReader, is_outdoor, landblock_xy  # noqa: E402


def _collect(pieces, add) -> None:
    for hh, dh in pieces:
        h, d = bytes.fromhex(hh), bytes.fromhex(dh)
        if h[:3] == b"\x03\x40\x05" and len(h) > 5 and h[5] == 0x75:
            ph = parse_physics_75(d)
            if ph and not ph["airborne"]:
                add(int(ph["landblock"]), float(ph["x"]), float(ph["y"]), float(ph["z"]))
        elif h[:3] == b"\x03\x00\x02" and len(h) >= 14 and h[13] == 0x53:
            mv = parse_entity_53(d)
            if mv and "x" in mv:
                add(int(mv["landblock"]), float(mv["x"]), float(mv["y"]), float(mv["z"]))


def gather(sessions: list[Path]) -> dict[str, dict[tuple[int, int], set]]:
    out: dict[str, dict[tuple[int, int], set]] = defaultdict(lambda: defaultdict(set))
    for path in sorted((ROOT / "data" / "zones").glob("*.json.gz")):
        zone = path.name[:-8]

        def add(lb, x, y, z, zone=zone):
            if is_outdoor(lb):
                out[zone][landblock_xy(lb)].add((round(x, 1), round(y, 1), round(z, 2)))

        for entry in _load_stream(path):
            _collect(entry.get("pieces", []), add)
    for folder in sessions:
        for part in sorted(Path(folder).glob("packets.part*.jsonl.gz")):
            with gzip.open(part, "rt", encoding="utf-8") as fh:
                for line in fh:
                    r = json.loads(line)
                    if r.get("dir") != "S->C":
                        continue
                    zone = f"{Path(folder).name}:{r.get('port')}"

                    def add(lb, x, y, z, zone=zone):
                        if is_outdoor(lb):
                            out[zone][landblock_xy(lb)].add((round(x, 1), round(y, 1), round(z, 2)))

                    _collect(r.get("pieces") or [], add)
    return out


def fit_line(xs: list[float], ys: list[float]) -> tuple[float, float]:
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    var = sum((x - mx) ** 2 for x in xs) or 1e-9
    a = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / var
    return a, my - a * mx


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("ddo_dir", type=Path)
    ap.add_argument("--sessions", nargs="*", type=Path, default=[], help="Decoded capture session folders")
    ap.add_argument("--min-points", type=int, default=8)
    ap.add_argument("--output", type=Path)
    args = ap.parse_args()
    reader = TerrainReader(args.ddo_dir)
    report = []
    for zone, blocks in sorted(gather(args.sessions).items()):
        for (x, y), pts in sorted(blocks.items()):
            if len(pts) < args.min_points:
                continue
            row = {"zone": zone, "landblock": f"{x:02x}{y:02x}", "points": len(pts), "regions": {}}
            for region in REGIONS:
                grid = reader.grid(region, x, y)
                if grid is None:
                    continue
                raw = [grid.raw_at(px, py) for px, py, _ in pts]
                zs = [pz for _, _, pz in pts]
                err50 = [abs(r / 50.0 - z) for r, z in zip(raw, zs)]
                a, b = fit_line(raw, zs)
                errfit = [abs(a * r + b - z) for r, z in zip(raw, zs)]
                row["regions"][str(region)] = {
                    "within_0.5m_div50": round(sum(e < 0.5 for e in err50) / len(pts), 3),
                    "median_offset_div50": round(statistics.median(z - r / 50.0 for r, z in zip(raw, zs)), 2),
                    "fit_scale": round(a, 6),
                    "fit_offset": round(b, 3),
                    "within_0.5m_fit": round(sum(e < 0.5 for e in errfit) / len(pts), 3),
                    "raw_range": [min(grid.values), max(grid.values)],
                }
            report.append(row)
            best = max(row["regions"].items(), key=lambda kv: kv[1]["within_0.5m_div50"], default=None)
            print(f"{zone:40} {row['landblock']} n={len(pts):4} "
                  + (f"best region {best[0]}: {best[1]['within_0.5m_div50'] * 100:.0f}% within 0.5 m, "
                     f"offset {best[1]['median_offset_div50']:+.1f} m" if best else "no terrain record in any region"))
    reader.close()
    if args.output:
        args.output.write_text(json.dumps(report, indent=1), encoding="utf-8")
        print(f"Saved {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

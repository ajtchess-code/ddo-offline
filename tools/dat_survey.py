r"""Survey the DDO game data files: what record types each holds, where the collision (Havok),
pathfinding (Kynapse) and dungeon-room data live, with small samples to decode.

Run on the PC with DDO installed, from the DDO Offline folder:

    python dat_survey.py "C:\Program Files (x86)\StandingStoneGames\Dungeons & Dragons Online" --out dat_survey

Writes, in dat_survey/:
  summary.json             counts and sizes per record type, per file, and where the room meshes are
  samples/                 a few decompressed records per type (64 KB each, about 60 MB in all)
  envcells_regionN.json    every dungeon/interior room: position, rotation, mesh id, doorways
  cellmesh/                the room meshes (0x01xxxxxx records) those rooms use
  whole/                   game-logic scripts, property definitions and enum names, unabridged
and packs it all into dat_survey.zip. These are pieces of your own game files for decoding here;
don't share them publicly.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import zipfile
from collections import defaultdict
from pathlib import Path

_here = Path(__file__).resolve().parent
ROOT = _here if (_here / 'ddo_offline').is_dir() else _here.parent
sys.path.insert(0, str(ROOT))

from ddo_offline.dat_reader import TurbineDatArchive  # noqa: E402
from ddo_offline.envcells import iter_envcell_blocks  # noqa: E402

HAVOK = bytes.fromhex("57e0e05710c0c010")  # hkPackfileHeader magic
MARKERS = {
    "havok_packfile": HAVOK,
    "havok_class_names": b"hkpBvCompressedMeshShape",
    "havok_static_compound": b"hkpStaticCompoundShape",
    "kynapse": b"Kynapse",
    "kaim": b"Kaim",
    "dds": b"DDS |",
}
# Saved whole, whatever their size: the game-logic script library (WLIB), the property
# definitions (MASTER_PROPERTY) and the enum name tables (ENUM_MAPPER).
WHOLE_TYPES = {0x56, 0x34, 0x23}
SKIP = {"client_sound.dat", "client_sound_aux_1.datx", "client_highres.dat", "client_highres_aux_1.datx"}


def did_type(did: int) -> str:
    """Group ids by their top byte, and by the top 12 bits for the 0x80 region-style ids."""
    top = did >> 24
    return f"0x{did >> 16:04x}xxxx" if top == 0x80 else f"0x{top:02x}xxxxxx"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("ddo_dir", type=Path)
    ap.add_argument("--out", type=Path, default=Path("dat_survey"))
    ap.add_argument("--samples-per-type", type=int, default=3)
    ap.add_argument("--scan-per-type", type=int, default=40, help="Records per type checked for Havok/Kynapse markers")
    ap.add_argument("--budget-mb", type=float, default=60.0)
    ap.add_argument("--mesh-budget-mb", type=float, default=250.0, help="Cap on room meshes saved")
    ap.add_argument("--include-media", action="store_true", help="Also survey sound/high-res texture files")
    args = ap.parse_args()
    out = args.out
    (out / "samples").mkdir(parents=True, exist_ok=True)
    budget = int(args.budget_mb * 1024 * 1024)
    used = 0
    summary: dict = {"generated": time.strftime("%Y-%m-%d %H:%M:%S"), "files": {}}
    for path in sorted(args.ddo_dir.glob("client_*.dat*")):
        if path.name in SKIP and not args.include_media:
            continue
        print(f"Surveying {path.name} ...", flush=True)
        try:
            arch = TurbineDatArchive(path)
            arch.__enter__()
            entries = list(arch.iter_entries())
        except Exception as exc:  # unknown layout: note it and move on
            summary["files"][path.name] = {"error": f"{type(exc).__name__}: {exc}"}
            continue
        types: dict[str, dict] = {}
        by_type: dict[str, list] = defaultdict(list)
        for e in entries:
            by_type[did_type(e.did)].append(e)
        for t, ents in sorted(by_type.items()):
            sizes = sorted(e.size for e in ents)
            info = {"count": len(ents), "total_bytes": sum(sizes), "min": sizes[0], "median": sizes[len(sizes) // 2],
                    "max": sizes[-1], "first": [f"0x{e.did:08x}" for e in ents[:5]], "markers": {}}
            step = max(1, len(ents) // max(1, args.scan_per_type))
            for k, e in enumerate(ents[::step][: args.scan_per_type]):
                try:
                    data = arch.read_entry_data(e)
                except Exception:
                    continue
                for mname, m in MARKERS.items():
                    if m in data:
                        info["markers"][mname] = info["markers"].get(mname, 0) + 1
                if k < args.samples_per_type and used < budget:
                    blob = data[:65536]
                    (out / "samples" / f"{path.stem}_{e.did:08x}.bin").write_bytes(blob)
                    used += len(blob)
            types[t] = info
        summary["files"][path.name] = {"size": path.stat().st_size, "records": len(entries), "types": types}
        arch.__exit__(None, None, None)
    # Dungeon and interior rooms: every room record in every region, and the room meshes they use.
    mesh_dids: set[int] = set()
    for path in sorted(args.ddo_dir.glob("client_cell_*.dat")):
        region = int(path.stem.rsplit("_", 1)[1])
        print(f"Reading rooms from {path.name} ...", flush=True)
        blocks = {}
        with TurbineDatArchive(path) as arch:
            for did, rooms in iter_envcell_blocks(arch, region):
                blocks[f"0x{did:08x}"] = [r.to_dict() for r in rooms]
                mesh_dids.update(r.mesh_did for r in rooms if r.mesh_did)
        (out / f"envcells_region{region}.json").write_text(json.dumps(blocks, separators=(",", ":")), encoding="utf-8")
        summary.setdefault("envcells", {})[path.name] = {"blocks": len(blocks), "rooms": sum(map(len, blocks.values()))}
    summary["room_meshes"] = {"count": len(mesh_dids), "found": {}}
    (out / "cellmesh").mkdir(exist_ok=True)
    mesh_budget = int(args.mesh_budget_mb * 1024 * 1024)
    mesh_used = 0
    for path in sorted(args.ddo_dir.glob("client_*.dat")):
        if path.name in SKIP or path.name.startswith(("client_cell_", "client_map_")):
            continue
        with TurbineDatArchive(path) as arch:
            for e in arch.iter_entries():
                if (e.did >> 24) in WHOLE_TYPES:
                    (out / "whole").mkdir(exist_ok=True)
                    try:
                        (out / "whole" / f"{e.did:08x}.bin").write_bytes(arch.read_entry_data(e))
                    except Exception:
                        pass
                    continue
                if e.did not in mesh_dids:
                    continue
                summary["room_meshes"]["found"].setdefault(path.name, 0)
                summary["room_meshes"]["found"][path.name] += 1
                if mesh_used < mesh_budget:
                    try:
                        blob = arch.read_entry_data(e)
                    except Exception:
                        continue
                    (out / "cellmesh" / f"{e.did:08x}.bin").write_bytes(blob)
                    mesh_used += len(blob)
    summary["room_meshes"]["saved_bytes"] = mesh_used
    (out / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    bundle = out.with_suffix(".zip")
    with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(out.rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(out).as_posix())
    print(f"Saved {out} ({used / 1e6:.1f} MB samples, {mesh_used / 1e6:.1f} MB room meshes) and {bundle} "
          f"({bundle.stat().st_size / 1e6:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

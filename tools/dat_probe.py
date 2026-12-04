r"""Save the raw directory structure of DDO data files, to debug the file reader.

    python dat_probe.py "C:\Program Files (x86)\StandingStoneGames\Dungeons & Dragons Online" --out dat_probe.zip

For client_anim.dat, client_mesh.dat and client_gamelogic.dat it saves the header (first 1 KB),
the root directory node and up to 40 child nodes (4 KB each, raw), and for client_gamelogic.dat
the raw stored bytes of a few templates that don't read back correctly. No game content beyond
these few records is copied.
"""

from __future__ import annotations

import argparse
import json
import struct
import sys
import zipfile
from pathlib import Path

_here = Path(__file__).resolve().parent
ROOT = _here if (_here / "ddo_offline").is_dir() else _here.parent
sys.path.insert(0, str(ROOT))

from ddo_offline.dat_reader import TurbineDatArchive  # noqa: E402

FILES = ("client_anim.dat", "client_mesh.dat", "client_gamelogic.dat")
BAD_TEMPLATES = (0x79028A87, 0x79007B34, 0x790274B3, 0x79027FE1, 0x79008368, 0x7901B9ED, 0x79027FC2)
NODE_BYTES = 4096


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("ddo_dir", type=Path)
    ap.add_argument("--out", type=Path, default=Path("dat_probe.zip"))
    ap.add_argument("--fragments", action="store_true",
                    help="Only check how records stored in pieces read back, and count records per file")
    args = ap.parse_args(argv)
    if args.fragments:
        return check_fragments(args.ddo_dir)
    info = {}
    with zipfile.ZipFile(args.out, "w", zipfile.ZIP_DEFLATED) as z:
        for name in FILES:
            path = args.ddo_dir / name
            if not path.is_file():
                continue
            with open(path, "rb") as fp:
                head = fp.read(1024)
                z.writestr(f"{name}/header.bin", head)
                with TurbineDatArchive(path) as arch:
                    sb = arch._require_open()[1]  # noqa: SLF001
                    info[name] = sb.summary()
                    queue = [sb.root_offset]
                    seen = []
                    while queue and len(seen) < 41:
                        off = queue.pop(0)
                        if not off or off in seen or off >= sb.actual_file_size:
                            continue
                        seen.append(off)
                        fp.seek(off)
                        raw = fp.read(NODE_BYTES)
                        z.writestr(f"{name}/node_{off:010x}.bin", raw)
                        for i in range(62):
                            if 8 + 8 * i + 8 > len(raw):
                                break
                            _sz, sub = struct.unpack_from("<II", raw, 8 + 8 * i)
                            if 0 < sub < sb.actual_file_size:
                                queue.append(sub)
                    info[name]["nodes_saved"] = len(seen)
                    info[name]["entries_seen_by_reader"] = sum(1 for _ in arch.iter_entries(limit=200000))
                    if name == "client_gamelogic.dat":
                        for did in BAD_TEMPLATES:
                            e = arch.find_entry(did)
                            if e is None:
                                continue
                            fp.seek(e.offset)
                            z.writestr(f"{name}/raw_{did:08x}.bin", fp.read(e.size + 64))
                            info.setdefault("bad_templates", {})[f"0x{did:08x}"] = {
                                "offset": e.offset, "size": e.size, "allocated": e.allocated_size, "flags": e.flags}
        z.writestr("info.json", json.dumps(info, indent=2, default=str))
    print(f"Saved {args.out}")
    print(json.dumps(info, indent=2, default=str))
    return 0


def check_fragments(ddo_dir: Path) -> int:
    from ddo_offline.property_schema import parse_property_definitions_bytes
    from ddo_offline.weenie_reader import parse_weenie_properties

    for name in ("client_anim.dat", "client_mesh.dat"):
        with TurbineDatArchive(ddo_dir / name) as arch:
            print(f"{name}: {sum(1 for _ in arch.iter_entries()):,} records")
    with TurbineDatArchive(ddo_dir / "client_gamelogic.dat") as arch:
        defs = parse_property_definitions_bytes(arch.read_entry_data(arch.find_entry(0x34000000)))
        for mode in (True, False):
            arch.FRAGMENT_HEADERS = mode
            full = 0
            for did in BAD_TEMPLATES:
                r = parse_weenie_properties(arch.read_entry_data(arch.find_entry(did)), defs)
                full += r.get("decoded_properties") == r.get("declared_properties") and r.get("bytes_consumed") == r.get("total_bytes")
            print(f"pieces {'with' if mode else 'without'} headers: {full} of {len(BAD_TEMPLATES)} templates read completely")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

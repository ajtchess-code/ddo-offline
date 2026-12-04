r"""Export every object template from your own DDO install as readable JSON.

    python template_dump.py "C:\Program Files (x86)\StandingStoneGames\Dungeons & Dragons Online" --out templates

Writes templates/<kind>.jsonl.gz (one template per line: id, kind, name, properties with names,
English text and enum names) for creatures, items, quests, spells, feats, treasure, recipes and
the rest, plus templates/index.json with counts. Takes a few minutes. These are your own game
files; don't share the output publicly.
"""

from __future__ import annotations

import argparse
import gzip
import json
import sys
import time
from collections import Counter
from pathlib import Path

_here = Path(__file__).resolve().parent
ROOT = _here if (_here / "ddo_offline").is_dir() else _here.parent
sys.path.insert(0, str(ROOT))

from ddo_offline.dat_reader import TurbineDatArchive  # noqa: E402
from ddo_offline.enum_reader import parse_enum_mapper_bytes  # noqa: E402
from ddo_offline.gamelogic_records import parse_template_header  # noqa: E402
from ddo_offline.property_schema import MASTER_PROPERTY_LIST_DID, parse_property_definitions_bytes  # noqa: E402
from ddo_offline.string_table import iter_localized_strings  # noqa: E402
from ddo_offline.weenie_reader import parse_weenie_properties  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("ddo_dir", type=Path)
    ap.add_argument("--out", type=Path, default=Path("templates"))
    ap.add_argument("--language", default="English")
    args = ap.parse_args(argv)
    started = time.time()
    args.out.mkdir(parents=True, exist_ok=True)

    print("Reading text and enum names ...", flush=True)
    strings = {(t, k): s for t, k, s in iter_localized_strings(args.ddo_dir / f"client_local_{args.language}.dat")}
    enums: dict[int, dict[int, str]] = {}
    with TurbineDatArchive(args.ddo_dir / "client_general.dat") as gen:
        for e in gen.iter_entries():
            if e.did >> 24 == 0x23:
                did, items = parse_enum_mapper_bytes(gen.read_entry_data(e))
                enums[did] = dict(items)

    print("Reading templates ...", flush=True)
    files: dict[str, gzip.GzipFile] = {}
    counts: Counter = Counter()
    incomplete = 0
    with TurbineDatArchive(args.ddo_dir / "client_gamelogic.dat") as gl:
        defs = parse_property_definitions_bytes(gl.read_entry_data(gl.find_entry(MASTER_PROPERTY_LIST_DID)))
        headers = {}
        for e in gl.iter_entries():
            if e.did >> 24 == 0x70:
                h = parse_template_header(gl.read_entry_data(e))
                if h:
                    headers[e.did & 0xFFFFFF] = h
        for e in gl.iter_entries():
            if e.did >> 24 != 0x79:
                continue
            try:
                r = parse_weenie_properties(gl.read_entry_data(e), defs, strings, enums)
            except Exception:
                continue
            if r.get("decoded_properties") != r.get("declared_properties"):
                incomplete += 1
            props = r.get("properties", {})
            h = headers.get(e.did & 0xFFFFFF)
            kind = h.kind if h else "unknown"
            name = props.get("Name") or props.get("Quest_Name")
            if isinstance(name, dict):
                name = name.get("text")
            row = {"id": f"0x{0x70000000 | (e.did & 0xFFFFFF):08X}", "kind": kind, "name": name,
                   "links": [f"0x{x:08X}" for x in (h.links if h else [])], "properties": props}
            if kind not in files:
                files[kind] = gzip.open(args.out / f"{kind}.jsonl.gz", "wt", encoding="utf-8")
            files[kind].write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
            counts[kind] += 1
            total = sum(counts.values())
            if total % 20000 == 0:
                print(f"  {total:,} templates ...", flush=True)
    for f in files.values():
        f.close()
    (args.out / "index.json").write_text(json.dumps({"counts": dict(counts.most_common()), "incomplete": incomplete},
                                                    indent=2), encoding="utf-8")
    print(f"Saved {sum(counts.values()):,} templates in {len(files)} files to {args.out} "
          f"in {time.time() - started:.0f} s ({incomplete} only partly decoded)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

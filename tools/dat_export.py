r"""Copy every record of chosen types out of one DDO data file into a zip, for decoding.

    python dat_export.py "C:\Program Files (x86)\StandingStoneGames\Dungeons & Dragons Online\client_gamelogic.dat" 70 79 07 0c 47 78 76 --out gamelogic_templates.zip

Types are the top byte of the record id, in hex. Each record is stored decompressed as
<id>.bin inside the zip. These are pieces of your own game files for decoding here; don't share
them publicly.
"""

from __future__ import annotations

import argparse
import sys
import time
import zipfile
from pathlib import Path

_here = Path(__file__).resolve().parent
ROOT = _here if (_here / "ddo_offline").is_dir() else _here.parent
sys.path.insert(0, str(ROOT))

from ddo_offline.dat_reader import TurbineDatArchive  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dat", type=Path, help="The .dat file to read")
    ap.add_argument("types", nargs="+", help="Record types to copy (top byte of the id, hex)")
    ap.add_argument("--out", type=Path, default=Path("dat_export.zip"))
    ap.add_argument("--every", type=int, default=1, help="Keep only every Nth record of each type")
    args = ap.parse_args(argv)

    wanted = {int(t, 16) for t in args.types}
    counts: dict[int, int] = {t: 0 for t in wanted}
    seen: dict[int, int] = {t: 0 for t in wanted}
    failed = 0
    started = time.time()
    with TurbineDatArchive(args.dat) as arch, zipfile.ZipFile(args.out, "w", zipfile.ZIP_DEFLATED) as z:
        for e in arch.iter_entries():
            t = e.did >> 24
            if t not in wanted:
                continue
            seen[t] += 1
            if (seen[t] - 1) % args.every:
                continue
            try:
                z.writestr(f"{t:02x}/{e.did:08x}.bin", arch.read_entry_data(e))
            except Exception:
                failed += 1
                continue
            counts[t] += 1
            total = sum(counts.values())
            if total % 20000 == 0:
                print(f"  {total:,} records ...", flush=True)
    summary = ", ".join(f"0x{t:02x}: {n:,}" for t, n in sorted(counts.items()))
    print(f"Saved {args.out} ({args.out.stat().st_size / 1e6:.1f} MB) in {time.time() - started:.0f} s: {summary}"
          + (f"; {failed} unreadable" if failed else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

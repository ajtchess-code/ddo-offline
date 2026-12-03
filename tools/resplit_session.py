"""Re-split recorded capture sessions with the current packet splitter.

Older decodes silently left some packets unsplit (fragment 0 of split entity messages, `04 04`
messages, chat-server fragments, `f0 00` objects...). This re-splits every packet from the `hex` the
session already stores, re-annotates it, joins fragmented messages (`messages` / `spawn` notes),
scrubs login tokens, and rewrites the session's `packets.partNN.jsonl.gz` in place. No game files
are needed.

Usage: python tools/resplit_session.py <session dir> [<session dir> ...]
"""

from __future__ import annotations

import gzip
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ddo_offline.capture_decode import resplit_records, write_records  # noqa: E402


def resplit_session(folder: Path) -> dict[str, int]:
    parts = sorted(folder.glob("packets.part*.jsonl.gz"))
    if not parts:
        raise SystemExit(f"No packets.partNN.jsonl.gz in {folder}")
    records = []
    for p in parts:
        with gzip.open(p, "rt", encoding="utf-8") as fh:
            records.extend(json.loads(line) for line in fh if line.strip())
    stats = resplit_records(records)
    for p in parts:
        p.unlink()
    write_records(records, folder)
    readme = folder / "README.md"
    if readme.exists():
        text = readme.read_text(encoding="utf-8")
        note = (
            f"- **Re-split:** {stats['split']:,} of {stats['packets']:,} packets split into messages, "
            f"{stats['split_errors']:,} could not be; {stats['reassembled']:,} fragmented messages joined\n"
        )
        lines = [ln for ln in text.splitlines(keepends=True) if not ln.startswith("- **Re-split:**")]
        idx = next((i for i, ln in enumerate(lines) if ln.startswith("- **Packets:**")), None)
        if idx is not None:
            lines.insert(idx + 1, note)
            readme.write_text("".join(lines), encoding="utf-8")
    return stats


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    for arg in argv:
        stats = resplit_session(Path(arg))
        print(f"{arg}: {stats}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

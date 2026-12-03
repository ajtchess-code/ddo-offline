"""Build data/action_templates.json.gz: one real action-script bundle per action, from a live capture.

Usage: python tools/build_action_templates.py <session dir>

Each template is a live `04 40 .. 4d` bundle body (see ddo_offline/action_script.py) with the
recording character's id replaced by zeros and the position zeroed; `patch_action_template` fills
in the offline character, position, target, instance and time when the server uses it. Also records,
for each action the client requests (`5a 75 <did>` in its movement frame), which action the live
server actually ran (e.g. the generic attack 0x700056b7 -> the weapon's combo action).
"""

from __future__ import annotations

import gzip
import json
import struct
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import build_zone_streams as Z  # noqa: E402
from ddo_offline.action_script import scrub_template  # noqa: E402

LIVE_PLAYER_IID = bytes.fromhex("2817080000002a02")


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    recs = Z.load_records([Path(argv[0])])
    groups: dict[int, Counter] = defaultdict(Counter)  # action -> Counter of (bundle templates...)
    followups: dict[int, Counter] = defaultdict(Counter)
    requests: list[tuple[float, int]] = []
    starts: list[tuple[float, int]] = []
    open_action: Optional[tuple[int, float]] = None
    for r in recs:
        if r["dir"] == "C->S":
            for h, d in r.get("pieces", []):
                b = bytes.fromhex(d)
                if h.startswith("0340") and h[10:12] == "27":
                    j = b.find(b"\x5a\x75")
                    if j >= 0 and j + 6 <= len(b) and b[j + 5] == 0x70:
                        requests.append((r["t"], struct.unpack_from("<I", b, j + 2)[0]))
            continue
        set_action = None
        bundles: list[bytes] = []
        for h, d in r.get("pieces", []):
            if not h.startswith("04400100"):
                continue
            b = bytes.fromhex(d)
            if h[12:14] == "5f" and b[:3] == b"\x00\x5a\x74":
                v = struct.unpack_from("<I", b, 3)[0]
                if v:
                    set_action = v
            elif h[12:14] == "4d" and b[6:8] == b"\x1b\x83":
                tmpl = scrub_template(b, LIVE_PLAYER_IID)
                if tmpl is not None:
                    bundles.append(tmpl)
        if set_action is not None and bundles:
            groups[set_action][tuple(x.hex() for x in bundles)] += 1
            starts.append((r["t"], set_action))
            open_action = (set_action, r["t"])
        elif bundles and open_action is not None and r["t"] - open_action[1] < 1.0:
            followups[open_action[0]][bundles[0].hex()] += 1
            open_action = None
    templates = {
        f"{a:08x}": {
            "bundles": list(c.most_common(1)[0][0]),
            "followup": followups[a].most_common(1)[0][0] if followups.get(a) else None,
        }
        for a, c in groups.items()
    }
    # requested action -> action the server ran (most common within 1 s)
    import bisect

    req_t = [t for t, _ in requests]
    resolved: dict[int, Counter] = defaultdict(Counter)
    for t, act in starts:
        i = bisect.bisect_right(req_t, t) - 1
        if i >= 0 and t - req_t[i] < 1.0:
            resolved[requests[i][1]][act] += 1
    run_as = {f"{req:08x}": [f"{a:08x}" for a, _ in c.most_common()] for req, c in resolved.items()}
    out = ROOT / "data" / "action_templates.json.gz"
    with gzip.open(out, "wt", encoding="utf-8") as fh:
        json.dump({"templates": templates, "run_as": run_as}, fh, separators=(",", ":"), sort_keys=True)
    print(f"{len(templates)} action templates, {len(run_as)} requested actions mapped -> {out.relative_to(ROOT)}")
    for req, acts in sorted(run_as.items()):
        print(f"  {req} -> {', '.join(acts[:6])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

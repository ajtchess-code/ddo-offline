"""Native function signatures from a Ghidra export of the client (see ExportDecomp.java).

    python tools/ghidra_natives.py ghidra_export/functions.c --out native_signatures.json
    python tools/ghidra_natives.py wlib_natives_decomp.json --out native_signatures.json

Reads the decompiled bodies of the natives (named `native_<group>_<index>` in the export) and
records, for each, how many stack cells it pushes back (0 = returns nothing, 1, or 2 for 64-bit
values) and the type tag of the result (1 object, 2 int/bool, 3 float, 4 string?, 0x82 int64,
0x83 double). `tools/wlib_dump.py --natives native_signatures.json` uses it so calls whose result
is unused print as statements and two-cell results are counted correctly. Output stays local.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

TYPE_NAMES = {1: "object", 2: "int", 3: "float", 4: "string", 0x82: "int64", 0x83: "double"}


def parse_export(text: str) -> dict[int, dict]:
    out: dict[int, dict] = {}
    for part in re.split(r"^// ==== ", text, flags=re.M)[1:]:
        head, body = part.split("\n", 1)
        m = re.match(r"native_([0-9a-f]+)_([0-9a-f]+)", head)
        if not m:
            continue
        nid = int(m.group(1), 16) << 16 | int(m.group(2), 16)
        cells = 2 if "*param_1 = *param_1 + 0x10" in body else (1 if "*param_1 = *param_1 + 8" in body else 0)
        tags = re.findall(r"CONCAT44\((0x[0-9a-f]+|\d+),", body)
        tag = int(tags[-1], 0) if tags and cells else None
        address = head.split(" @ ")[1].strip() if " @ " in head else ""
        out[nid] = {"cells": cells, "type": TYPE_NAMES.get(tag, tag), "address": address}
    return out



# A positive stack adjustment is evidence of a return value. An absent adjustment
# can also mean that the decompilation is incomplete or uses a different form.
STACK_PUSH = re.compile(r"(?m)^\s*\*param_1\s*=\s*\*param_1\s*\+\s*(8|16|0x8|0x10)\s*;")
RESULT_TAG = re.compile(r"(?m)^\s*\*\w+\s*=\s*CONCAT44\((0x[0-9a-f]+|\d+),")


def parse_antigravity_export(text: str) -> tuple[dict[int, dict], int]:
    """Read native IDs and decompiled stubs from Antigravity's local JSON export."""
    report = json.loads(text)
    if not isinstance(report, dict) or any(
        not isinstance(report.get(field), dict) for field in ("nid_to_addr", "stub_decomp")
    ):
        raise ValueError("expected the Antigravity nid_to_addr and stub_decomp objects")
    stubs = {int(address, 16): body for address, body in report["stub_decomp"].items()}
    signatures = {}
    unresolved = 0
    for native_id, address in report["nid_to_addr"].items():
        nid, va = int(native_id, 16), int(address, 16)
        body = stubs.get(va)
        if not isinstance(body, str):
            unresolved += 1
            continue
        pushes = STACK_PUSH.findall(body)
        if len(pushes) != 1:
            unresolved += 1
            continue
        tags = {int(tag, 0) for tag in RESULT_TAG.findall(body)}
        tag = tags.pop() if len(tags) == 1 else None
        signatures[nid] = {"cells": int(pushes[0], 0) // 8, "type": TYPE_NAMES.get(tag, tag), "address": f"0x{va:x}"}
    return signatures, unresolved

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("export", type=Path)
    ap.add_argument("--out", type=Path, default=Path("native_signatures.json"))
    args = ap.parse_args()
    text = args.export.read_text(encoding="utf-8-sig", errors="replace")
    unresolved = 0
    if text.lstrip().startswith("{") or args.export.suffix.lower() == ".json":
        try:
            sigs, unresolved = parse_antigravity_export(text)
        except (ValueError, TypeError) as exc:
            ap.error(str(exc))
    else:
        sigs = parse_export(text)
    args.out.write_text(json.dumps({f"0x{k:x}": v for k, v in sorted(sigs.items())}, indent=0))
    void = sum(1 for v in sigs.values() if v["cells"] == 0)
    print(f"{len(sigs)} natives: {void} return nothing, {len(sigs) - void} return a value -> {args.out}")
    if unresolved:
        print(f"{unresolved} Antigravity registrations had insufficient return evidence")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

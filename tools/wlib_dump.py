"""Disassemble or decompile the client's compiled script library (WLIB 0x56000000).

    python tools/wlib_dump.py WLIB.bin --props 34000000.bin --out wlib.txt [--asm] [--grep Combat_]

WLIB.bin is the raw 0x56000000 record (tools/dat_export.py writes it); 34000000.bin is the
property definition record, used to name property ids and accessor functions. Output stays on
your machine: it is derived from the game client and is not to be redistributed.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ddo_offline import wlib_disasm as w  # noqa: E402
from ddo_offline.gamelogic_records import parse_wlib  # noqa: E402
from ddo_offline.property_schema import parse_property_definitions_bytes  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("wlib", type=Path)
    ap.add_argument("--props", type=Path, help="property definitions record (0x34000000)")
    ap.add_argument("--out", type=Path, help="output file (default: stdout)")
    ap.add_argument("--asm", action="store_true", help="instruction listing instead of pseudo-code")
    ap.add_argument("--grep", help="only functions whose output contains this text")
    ap.add_argument("--function", type=lambda s: int(s, 16), action="append",
                    help="only this function offset (hex); repeatable")
    ap.add_argument("--natives", type=Path, help="native_signatures.json from tools/ghidra_natives.py")
    ap.add_argument("--depth", type=int, default=0,
                    help="with --function: also show the functions it calls, this many levels deep")
    ap.add_argument("--rpc-table", action="store_true",
                    help="dump resolved S->C (0x8xxx, method) -> fn_<offset> static-ifun entries")
    args = ap.parse_args()

    data = args.wlib.read_bytes()
    lib = parse_wlib(data)
    if lib is None or "bytecode" not in lib.sections:
        print("not a WLIB record", file=sys.stderr)
        return 1
    off, size = lib.sections["bytecode"]
    funcs = w.functions(w.decode(data[off + 4: off + size]))
    by_off = {f.offset: f for f in funcs}
    prop_defs = parse_property_definitions_bytes(args.props.read_bytes()) if args.props else {}
    prop_names = {pid: d.name for pid, d in prop_defs.items()}
    names = w.auto_names(funcs, prop_defs) if prop_defs else {}
    methods = {}
    packages = {}
    if "functions" in lib.sections:
        c_off, c_size = lib.sections["functions"]
        try:
            packages = w.parse_section16_packages(data[c_off : c_off + c_size])
            tables = [(p.pkg_id, tuple(m & 0xFFFFFFFF for m in p.methods)) for p in packages.values()]
        except ValueError:
            tables = w.vtables(data[c_off + 4: c_off + c_size], funcs)
        methods = w.method_signatures(tables, by_off)

    if args.rpc_table:
        out = open(args.out, "w", encoding="utf-8") if args.out else sys.stdout
        total = 0
        for pkg_id, pkg in sorted(packages.items()):
            iface = 0x8000 | pkg_id
            for meth_idx in range(len(pkg.ifuns)):
                fn_off = w.resolve_sc_rpc(packages, iface, meth_idx)
                if fn_off is not None:
                    fn_name = names.get(fn_off, f"fn_{fn_off:x}")
                    out.write(f"0x{iface:04x}/0x{meth_idx:02x} -> {fn_name} (@{fn_off:x})\n")
                    total += 1
        if args.out:
            out.close()
            print(f"{total} S->C RPC entries ({len(packages)} packages) -> {args.out}", file=sys.stderr)
        return 0

    natives = {}
    if args.natives:
        import json

        natives = {int(k, 16): v["cells"] for k, v in json.loads(args.natives.read_text()).items()}
    wanted = set(args.function or [])
    frontier = set(wanted)
    for _ in range(args.depth):
        nxt = set()
        for off in frontier:
            fn = by_off.get(off)
            if fn is None:
                continue
            for i in fn.instructions:
                if i.opcode == 0x16 and i.operands[0] not in wanted:
                    callee = names.get(i.operands[0], "")
                    if not callee.startswith(("get_", "set_")):  # accessors are self-explanatory
                        nxt.add(i.operands[0])
        wanted |= nxt
        frontier = nxt

    out = open(args.out, "w", encoding="utf-8") if args.out else sys.stdout
    shown = 0
    for fn in funcs:
        if wanted and fn.offset not in wanted:
            continue
        nargs, nret = w.function_signature(fn)
        head = f"{names.get(fn.offset, f'fn_{fn.offset:x}')}  ; @{fn.offset:x} args={nargs} ret={nret}"
        if args.asm:
            body = [w.format_instruction(i, lib.strings, prop_names) for i in fn.instructions]
        else:
            body = w.pseudocode(fn, by_off, prop_names, lib.strings, names, methods, natives)
        text = "\n".join([head, *body])
        if args.grep and args.grep not in text:
            continue
        out.write(text + "\n\n")
        shown += 1
    if args.out:
        out.close()
        print(f"{shown} of {len(funcs)} functions -> {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

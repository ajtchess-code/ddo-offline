"""Disassembler for DDO's compiled script library (WLIB, record 0x56000000 in client_gamelogic.dat).

The instruction set was read from the interpreter in dndclient64.exe (build 8200.0054.6064.4007):
a threaded loop that fetches a 32-bit word, advances by 4 and dispatches on the low byte through a
table of 224 handlers (image offset 0x30a434; 0xc0-0xc3 unused). Word layout:

    bits 0-7 opcode | bits 8-15 tag / small argument | bits 16-31 signed immediate

A few opcodes take operand words after the instruction (table OPERANDS); the switch opcodes
0x57/0xd8 (32-bit cases) and 0x58/0xd9 (64-bit cases) are followed by `default, count` and
`count` case entries. With these lengths the whole library (236,459 instructions, 12,400
functions) decodes with no invalid opcode.

Names are from reading each handler; ones marked "?" are inferred from the handler shape.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Optional

# Operand words after the instruction word.
OPERANDS = {0x01: 1, 0x02: 2, 0x0C: 1, 0x0D: 1, 0x0E: 1, 0x0F: 1, 0x10: 1, 0x14: 1, 0x15: 1, 0x16: 1}
SWITCH32 = (0x57, 0xD8)
SWITCH64 = (0x58, 0xD9)
UNUSED = (0xC0, 0xC1, 0xC2, 0xC3)

def _pairs(base: int, names: list[str]) -> dict[int, str]:
    """Most operations come as a 32-bit opcode followed by its 64-bit twin (`name` / `name64`)."""
    out = {}
    for k, n in enumerate(names):
        out[base + 2 * k] = n
        out[base + 2 * k + 1] = n + "64"
    return out


# `enter` operand: (argument bytes << 16) | local bytes. The null object handle is -1.
# Value cells are 8 bytes (32-bit value + type tag: 1 object, 2 int, 3 float, 0x8x 64-bit halves);
# 64-bit values take two cells. Frame slots: arguments sit below the frame pointer (slot -3..-1),
# locals above (slot 0..3); `load_slot`/`store_slot` take any slot in the immediate.
NAMES = {
    0x00: "nop", 0x01: "push_const", 0x02: "push_const64", 0x03: "push_imm", 0x04: "push_imm64",
    0x05: "push_0", 0x06: "push_0_64", 0x07: "push_1", 0x08: "push_1_64", 0x09: "push_null",
    0x0A: "pop", 0x0B: "popn", 0x0C: "new_object?", 0x0D: "new_native?", 0x0E: "new_package?",
    0x0F: "push_string", 0x10: "enter", 0x11: "return_value", 0x12: "return_value64", 0x13: "return",
    0x14: "call_method", 0x15: "call_native", 0x16: "call",
    # 0x17-0x26: integer arithmetic (32/64 pairs, shifted by one: 0x17 add, 0x18 add64 ...)
    0x17: "add", 0x18: "add64", 0x19: "sub", 0x1A: "sub64", 0x1B: "mul", 0x1C: "mul64",
    0x1D: "div", 0x1E: "div64", 0x1F: "mod", 0x20: "mod64", 0x21: "neg", 0x22: "neg64",
    0x23: "inc", 0x24: "inc64", 0x25: "dec", 0x26: "dec64",
    # float (f) / double (d)
    0x27: "fadd", 0x28: "dadd", 0x29: "fsub", 0x2A: "dsub", 0x2B: "fmul", 0x2C: "dmul",
    0x2D: "fdiv", 0x2E: "ddiv", 0x2F: "fmul_const", 0x30: "dmul_const", 0x31: "fadd_const",
    0x32: "dadd_const", 0x33: "fsub_const", 0x34: "dsub_const",
    0x35: "itof", 0x36: "itod", 0x37: "utof", 0x38: "utod", 0x39: "ftoi", 0x3A: "dtoi",
    0x3B: "sext64", 0x3C: "trunc32", 0x3D: "zext64", 0x3E: "trunc32u?", 0x3F: "ftod", 0x40: "dtof",
    0x41: "ftod_b?", 0x42: "widen64?",
    # frame and member access
    0x43: "load_slot", 0x44: "load_slot128", 0x45: "load_arg-1", 0x46: "store_slot_dyn",
    0x47: "store_slot_dyn128", 0x48: "store_slot", 0x49: "store_slot128",
    0x4A: "load_member", 0x4B: "load_member128", 0x4C: "load_self_member", 0x4D: "load_self_member128",
    0x4E: "store_member", 0x4F: "store_member128", 0x50: "store_self_member", 0x51: "store_self_member128",
    0x52: "slot_ref", 0x53: "member_ref",
    0x54: "jump_if_false", 0x55: "jump_if_false64?", 0x56: "jump",
    0x57: "switch", 0x58: "switch64",
    # comparisons push 0/1
    0x59: "not", 0x5A: "not64", 0x5B: "or_else", 0x5C: "or_else64", 0x5D: "and_also", 0x5E: "and_also64",
    **_pairs(0x5F, ["eq", "ne", "lt", "gt", "le", "ge", "ult", "ugt", "ule", "uge"]),
    0x73: "fnot", 0x74: "dnot", 0x75: "fand", 0x76: "dand", 0x77: "for", 0x78: "dor",
    0x79: "feq", 0x7A: "deq", 0x7B: "fne", 0x7C: "dne", 0x7D: "flt", 0x7E: "dlt",
    0x7F: "fgt", 0x80: "dgt", 0x81: "fle", 0x82: "dle", 0x83: "fge", 0x84: "dge",
    0x85: "ref_eq", 0x86: "ref_ne",
    **_pairs(0x87, ["bnot", "bor", "bxor", "band", "shl", "sar", "shr"]),
    0x95: "inc_slot", 0x96: "inc_slot64", 0x97: "dec_slot", 0x98: "dec_slot64",
    0x99: "jump_if_null", 0x9A: "jump_if_not_null",
    0x9B: "load_arg-3", 0x9C: "load_arg-2", 0x9D: "load_local0", 0x9E: "load_local1",
    0x9F: "load_local2", 0xA0: "load_local3",
    0xA1: "load128_arg-3", 0xA2: "load128_arg-2", 0xA3: "load128_arg-1", 0xA4: "load128_local0",
    0xA5: "load128_local1", 0xA6: "load128_local2", 0xA7: "load128_local3",
    0xA8: "store_arg-3", 0xA9: "store_arg-2", 0xAA: "store_arg-1", 0xAB: "store_local0",
    0xAC: "store_local1", 0xAD: "store_local2", 0xAE: "store_local3",
    0xAF: "store128_arg-3", 0xB0: "store128_arg-2", 0xB1: "store128_arg-1", 0xB2: "store128_local0",
    0xB3: "store128_local1", 0xB4: "store128_local2", 0xB5: "store128_local3",
    0xB6: "push_-1", 0xB7: "push_-1_64", 0xB8: "push_-1.0f", 0xB9: "push_-1.0d",
    0xBA: "push_0.0f", 0xBB: "push_0.0d", 0xBC: "push_1.0f", 0xBD: "push_1.0d",
    0xBE: "dup", 0xBF: "dup64",
    # fused compare-and-branch: jump when the comparison holds
    **{0xC4 + 2 * k + w: n + ("64" if w else "")
       for k, n in enumerate(["jne", "jeq", "jge", "jle", "jgt", "jlt", "juge", "jule", "jugt", "jult"])
       for w in (0, 1)},
    0xD8: "switch_b", 0xD9: "switch_b64", 0xDA: "jump_if_true", 0xDB: "jump_if_true64",
    0xDC: "load_index", 0xDD: "load_index64", 0xDE: "store_index", 0xDF: "store_index64",
}

def switch_targets(ins: "Instruction") -> tuple[int, list[tuple[int, int]]]:
    """(default target, [(case value, target)]) of a switch; offsets count from the end of its table."""
    step = 8 if ins.opcode in SWITCH32 else 12
    end = ins.offset + 12 + step * len(ins.cases)
    return end + ins.operands[0], [(v, end + t) for v, t in ins.cases]


# Relative branches: target = offset of the next word + signed immediate (bytes).
BRANCHES = {0x54, 0x55, 0x56, 0x99, 0x9A, 0xDA, 0xDB, *range(0xC4, 0xD8)}


@dataclass
class Instruction:
    offset: int  # byte offset in the bytecode
    word: int
    operands: tuple[int, ...] = ()
    cases: list[tuple[int, int]] = field(default_factory=list)

    @property
    def opcode(self) -> int:
        return self.word & 0xFF

    @property
    def tag(self) -> int:
        return (self.word >> 8) & 0xFF

    @property
    def imm(self) -> int:
        v = self.word >> 16
        return v - 0x10000 if v & 0x8000 else v

    @property
    def name(self) -> str:
        return NAMES.get(self.opcode, f"op_{self.opcode:02x}")


def decode(code: bytes) -> list[Instruction]:
    """All instructions of a bytecode section (the bytes after its u32 size)."""
    words = struct.unpack(f"<{len(code) // 4}I", code[: len(code) // 4 * 4])
    out: list[Instruction] = []
    i, n = 0, len(words)
    while i < n:
        w = words[i]
        op = w & 0xFF
        if op in UNUSED or op > 0xDF:
            out.append(Instruction(4 * i, w))
            i += 1
            continue
        if op in SWITCH32 or op in SWITCH64:
            if i + 2 >= n:
                break
            default, count = words[i + 1], words[i + 2]
            step = 2 if op in SWITCH32 else 3
            cases = []
            for k in range(count):
                base = i + 3 + step * k
                if base + step > n:
                    break
                if step == 2:
                    cases.append((words[base], words[base + 1]))
                else:
                    cases.append((words[base] | words[base + 1] << 32, words[base + 2]))
            out.append(Instruction(4 * i, w, (default, count), cases))
            i += 3 + step * count
            continue
        k = OPERANDS.get(op, 0)
        out.append(Instruction(4 * i, w, tuple(words[i + 1 : i + 1 + k])))
        i += 1 + k
    return out


@dataclass
class Function:
    offset: int
    instructions: list[Instruction]

    def strings(self, table: list[str]) -> list[str]:
        return [table[ins.operands[0]] for ins in self.instructions
                if ins.opcode == 0x0F and ins.operands and ins.operands[0] < len(table)]

    def property_ids(self) -> list[int]:
        return [ins.operands[0] for ins in self.instructions
                if ins.opcode == 0x01 and ins.operands and ins.operands[0] >> 24 == 0x10]

    def calls(self) -> list[int]:
        return [ins.operands[0] for ins in self.instructions if ins.opcode == 0x16 and ins.operands]


def functions(instructions: list[Instruction]) -> list[Function]:
    """Split at each `enter` (0x10), the function prologue."""
    out: list[Function] = []
    cur: Optional[Function] = None
    for ins in instructions:
        if ins.opcode == 0x10:
            cur = Function(ins.offset, [])
            out.append(cur)
        if cur is not None:
            cur.instructions.append(ins)
    return out


def format_instruction(ins: Instruction, strings: Optional[list[str]] = None,
                       prop_names: Optional[dict[int, str]] = None) -> str:
    text = f"{ins.offset:08x}  {ins.word:08x}  {ins.name}"
    if ins.tag:
        text += f" t{ins.tag}"
    if ins.opcode in BRANCHES:
        text += f" -> {ins.offset + 4 + ins.imm:08x}"
    elif ins.imm:
        text += f" {ins.imm}"
    for v in ins.operands:
        text += f" 0x{v:x}"
    if ins.opcode == 0x0F and strings and ins.operands and ins.operands[0] < len(strings):
        text += f'  "{strings[ins.operands[0]][:80]}"'
    if ins.opcode == 0x01 and prop_names and ins.operands and ins.operands[0] in prop_names:
        text += f"  ; {prop_names[ins.operands[0]]}"
    if ins.cases:
        default, _ = switch_targets(ins)
        text += f"  [{len(ins.cases)} cases, else -> {default:08x}]"
    return text


# ---------------------------------------------------------------------------
# Readable pseudo-code: a stack-to-expression pass over one function. Blocks are
# assumed to start with an empty stack (true for compiled statements). Unused call results
# are written out as statements; reads under an empty stack resolve to frame slots.

_BIN = {"add": "+", "sub": "-", "mul": "*", "div": "/", "mod": "%", "fadd": "+", "fsub": "-",
        "fmul": "*", "fdiv": "/", "dadd": "+", "dsub": "-", "dmul": "*", "ddiv": "/",
        "eq": "==", "ne": "!=", "lt": "<", "gt": ">", "le": "<=", "ge": ">=", "ult": "<u",
        "ugt": ">u", "ule": "<=u", "uge": ">=u", "feq": "==", "fne": "!=", "flt": "<", "fgt": ">",
        "fle": "<=", "fge": ">=", "deq": "==", "dne": "!=", "dlt": "<", "dgt": ">", "dle": "<=",
        "dge": ">=", "or_else": "||", "and_also": "&&", "fand": "&&", "for": "||", "dand": "&&",
        "dor": "||", "bor": "|", "bxor": "^", "band": "&", "shl": "<<", "sar": ">>", "shr": ">>>",
        "ref_eq": "==", "ref_ne": "!="}
_UN = {"neg": "-", "not": "!", "fnot": "!", "dnot": "!", "bnot": "~", "itof": "(float)",
       "itod": "(double)", "utof": "(float)", "utod": "(double)", "ftoi": "(int)", "dtoi": "(int)",
       "ftod": "(double)", "dtof": "(float)", "sext64": "(int64)", "zext64": "(uint64)",
       "trunc32": "(int)", "inc": "1+", "dec": "-1+"}
_JUMP_COND = {"jne": "!=", "jeq": "==", "jge": ">=", "jle": "<=", "jgt": ">", "jlt": "<",
              "juge": ">=u", "jule": "<=u", "jugt": ">u", "jult": "<u"}
_CONST = {0x05: "0", 0x06: "0", 0x07: "1", 0x08: "1", 0x09: "null", 0xB6: "-1", 0xB7: "-1",
          0xB8: "-1.0", 0xB9: "-1.0", 0xBA: "0.0", 0xBB: "0.0", 0xBC: "1.0", 0xBD: "1.0"}
_WIDE_PUSH = {0x02, 0x04, 0x06, 0x08, 0xB7, 0xB9, 0xBB, 0xBD, 0x52, 0x53}


def _slot_name(slot: int) -> str:
    """Slot -1 is the receiver (`this`): member opcodes 0x4c/0x50 read it implicitly."""
    if slot == -1:
        return "this"
    return f"arg{-slot - 1}" if slot < 0 else f"local{slot}"


def _fixed_slot(name: str) -> Optional[int]:
    for prefix, base in (("load_arg-", 0), ("store_arg-", 0), ("load128_arg-", 0), ("store128_arg-", 0)):
        if name.startswith(prefix):
            return -int(name[len(prefix):])
    for prefix in ("load_local", "store_local", "load128_local", "store128_local"):
        if name.startswith(prefix):
            return int(name[len(prefix):])
    return None


def function_signature(fn: Function) -> tuple[int, int]:
    """(argument cells, return cells) from the prologue and return opcodes."""
    head = fn.instructions[0]
    args = (head.operands[0] >> 16) // 8 if head.operands else 0
    ret = 0
    for ins in fn.instructions:
        if ins.opcode == 0x11:
            ret = max(ret, 1)
        elif ins.opcode == 0x12:
            ret = 2
    return args, ret


@dataclass(frozen=True)
class WlibPackage:
    """One package record from WLIB section 16 (`functions`, `FUN_140c4d820` / `FUN_140c4fb10`)."""

    pkg_id: int
    parent_id: int
    n_8byte: int
    fields: tuple[int, ...]
    methods: tuple[int, ...]
    ifuns: tuple[int, ...]


def _read_varint_u32(buf: bytes, pos: int) -> tuple[int, int]:
    val = buf[pos]
    pos += 1
    if val & 0x80:
        if pos >= len(buf):
            return val & 0x7F, pos
        val = ((val & 0x7F) << 8) | buf[pos]
        pos += 1
    return val, pos


def parse_section16_packages(section: bytes) -> dict[int, WlibPackage]:
    """Decode WLIB section 16 (`functions`) into exact `{pkg_id: WlibPackage}` records.

    Matches `dndclient64.exe` `FUN_140c4d820` & `FUN_140c4fb10` (`pos == len(section)` on full `WLIB.bin`).
    """
    if not section:
        return {}
    count, pos = _read_varint_u32(section, 0)
    packages: dict[int, WlibPackage] = {}
    for idx in range(count):
        if pos >= len(section):
            raise ValueError(f"Truncated section 16 at package {idx}/{count}")
        present = section[pos]
        pos += 1
        if present == 0:
            continue
        if present != 1:
            raise ValueError(f"Invalid section 16 present byte {present} at package {idx}, pos={pos - 1}")
        parent_id, n_8byte = struct.unpack_from("<hH", section, pos)
        pos += 4
        (blob_len,) = struct.unpack_from("<I", section, pos)
        pos += 4 + blob_len
        n_fields, pos = _read_varint_u32(section, pos)
        fields = struct.unpack_from(f"<{n_fields}H", section, pos)
        pos += 2 * n_fields
        n_methods, pos = _read_varint_u32(section, pos)
        methods = struct.unpack_from(f"<{n_methods}i", section, pos)
        pos += 4 * n_methods
        n_ifuns, pos = _read_varint_u32(section, pos)
        ifuns = struct.unpack_from(f"<{n_ifuns}h", section, pos)
        pos += 2 * n_ifuns
        packages[idx] = WlibPackage(
            pkg_id=idx,
            parent_id=parent_id,
            n_8byte=n_8byte,
            fields=fields,
            methods=methods,
            ifuns=ifuns,
        )
    if pos != len(section):
        raise ValueError(f"Section 16 trailing bytes: consumed {pos}/{len(section)}")
    return packages


def resolve_sc_rpc(packages: dict[int, WlibPackage], interface: int, method: int) -> Optional[int]:
    """Resolve an S->C `(interface, method)` pair to its WLIB bytecode offset (`FUN_14037c470`)."""
    pkg = packages.get(interface & 0x7FFF)
    if pkg is None or method < 0 or method >= len(pkg.ifuns):
        return None
    slot = pkg.ifuns[method]
    if slot < 0 or slot >= len(pkg.methods):
        return None
    off = pkg.methods[slot]
    return off if off >= 0 else None


def vtables(section: bytes, funcs: list[Function]) -> list[tuple[int, tuple[int, ...]]]:
    """Method tables in the WLIB class section (type 16).

    The section is byte-packed class records; each method table is a count byte followed by that
    many u32 bytecode offsets (-1 for an abstract slot). Found by scanning for runs whose entries
    are all function starts or -1. Returns (position, entries).
    """
    starts = {f.offset for f in funcs}
    out = []
    p = 0
    while p < len(section) - 5:
        n = section[p]
        if n >= 2 and p + 1 + 4 * n <= len(section):
            vals = struct.unpack_from(f"<{n}I", section, p + 1)
            real = sum(v in starts for v in vals)
            if real and real * 2 >= n and all(v in starts or v == 0xFFFFFFFF for v in vals):
                out.append((p, vals))
                p += 1 + 4 * n
                continue
        p += 1
    return out


def method_signatures(tables, by_offset: dict[int, Function]) -> dict[int, list[tuple[int, int]]]:
    """(argument cells, return cells) per method number, most common first, over all classes.

    `call_method` (0x14) dispatches through the receiver's class table, so the callee is unknown
    statically; overrides of one slot share a signature in most classes (740 of 875 for 0x2a).
    The pseudo-code takes the most common signature that fits the values on the stack.
    """
    from collections import Counter

    votes: dict[int, Counter] = {}
    for _, entries in tables:
        for slot, off in enumerate(entries):
            fn = by_offset.get(off)
            if fn is not None:
                votes.setdefault(slot, Counter())[function_signature(fn)] += 1
    return {slot: [sig for sig, _ in c.most_common()] for slot, c in votes.items()}


def pseudocode(fn: Function, by_offset: Optional[dict[int, Function]] = None,
               prop_names: Optional[dict[int, str]] = None, strings: Optional[list[str]] = None,
               func_names: Optional[dict[int, str]] = None,
               methods: Optional[dict[int, list[tuple[int, int]]]] = None,
               natives: Optional[dict[int, int]] = None) -> list[str]:
    """`natives` maps a native id to the stack cells it returns (0 = nothing), from a Ghidra
    export (tools/ghidra_natives.py); without it every native is assumed to return one value."""
    by_offset = by_offset or {}
    methods = methods or {}
    natives = natives or {}
    prop_names = prop_names or {}
    func_names = func_names or {}
    targets = {i.offset + 4 + i.imm for i in fn.instructions if i.opcode in BRANCHES}
    for i in fn.instructions:
        if i.opcode in SWITCH32 or i.opcode in SWITCH64:
            default, cases = switch_targets(i)
            targets.add(default)
            targets.update(t for _, t in cases)
    lines: list[str] = []
    stack: list[tuple[str, int]] = []  # (expression, cells)

    head = fn.instructions[0]
    local_cells = (head.operands[0] & 0xFFFF) // 8 if head.operands else 0
    under = [0]

    def below() -> str:
        # Reading under an empty block stack reaches the frame: the top local, or with no
        # locals the receiver and then the arguments (a constructor's `return this`).
        k = under[0]
        under[0] += 1
        if k < local_cells:
            return _slot_name(local_cells - 1 - k)
        return _slot_name(-(k - local_cells) - 1)

    def pop_cells(n: int) -> list[str]:
        out = []
        while n > 0:
            e, w = stack.pop() if stack else (below(), 1)
            out.append(e)
            n -= w
        return out[::-1]

    def pop() -> str:
        return stack.pop()[0] if stack else below()

    def flush() -> None:
        # Values left at a block boundary are calls whose result nobody used (natives and
        # methods do not declare whether they return anything).
        for e, _ in stack:
            if "(" in e:
                lines.append(f"  {e}")
        stack.clear()
        under[0] = 0

    def fname(off: int) -> str:
        return func_names.get(off, f"fn_{off:x}")

    for ins in fn.instructions[1:]:
        if ins.offset in targets:
            flush()
            lines.append(f"L{ins.offset:x}:")
        name, op = ins.name, ins.opcode
        wide = 2 if name.endswith("64") or "128" in name else 1
        if op in _CONST:
            stack.append((_CONST[op], 2 if op in _WIDE_PUSH else 1))
        elif op in (0x01, 0x02):
            v = ins.operands[0] if op == 0x01 else ins.operands[0] | ins.operands[1] << 32
            if op == 0x01 and v in prop_names:
                text = prop_names[v]
            elif op == 0x01 and ins.tag == 3:
                text = repr(round(struct.unpack("<f", struct.pack("<I", v))[0], 6))
            else:
                text = f"0x{v:x}" if v > 9 else str(v)
            stack.append((text, 1 if op == 0x01 else 2))
        elif op in (0x03, 0x04):
            stack.append((str(ins.imm), 1 if op == 0x03 else 2))
        elif op == 0x0F:
            s = strings[ins.operands[0]] if strings and ins.operands[0] < len(strings) else f"str{ins.operands[0]}"
            stack.append((repr(s), 1))
        elif name in _BIN or name.rstrip("64") in _BIN:
            base = name if name in _BIN else name[:-2]
            b, a = pop(), pop()
            res_w = 1 if base in ("eq", "ne", "lt", "gt", "le", "ge", "ult", "ugt", "ule", "uge") else wide
            stack.append((f"({a} {_BIN[base]} {b})", res_w))
        elif name in _UN or name.rstrip("64") in _UN:
            base = name if name in _UN else name[:-2]
            stack.append((f"{_UN[base]}{pop()}", wide if not base.startswith(("(int)", "(float)")) else 1))
        elif name.endswith("_const") and name[0] in "fd":
            k = name[1:4]
            stack.append((f"({pop()} {_BIN['f' + k]} K)", 1))
        elif (slot := _fixed_slot(name)) is not None:
            if name.startswith("load"):
                stack.append((_slot_name(slot), wide))
            else:
                lines.append(f"  {_slot_name(slot)} = {pop()}")
        elif op in (0x43, 0x44):
            stack.append((_slot_name(ins.imm), wide))
        elif op in (0x48, 0x49):
            lines.append(f"  {_slot_name(ins.imm)} = {pop()}")
        elif op in (0x4A, 0x4B):
            stack.append((f"{pop()}.m{ins.imm}", wide))
        elif op in (0x4C, 0x4D):
            stack.append((f"this.m{ins.imm}", wide))
        # Member, index and dynamic-slot stores are assignment expressions: the value stays
        # on the stack (usually dropped by a following `pop`).
        elif op in (0x4E, 0x4F):
            obj, val = pop(), pop()
            lines.append(f"  {obj}.m{ins.imm} = {val}")
            stack.append((f"{obj}.m{ins.imm}", wide))
        elif op in (0x50, 0x51):
            val = pop()
            lines.append(f"  this.m{ins.imm} = {val}")
            stack.append((f"this.m{ins.imm}", wide))
        elif op in (0x46, 0x47):
            idx, val = pop(), pop()
            lines.append(f"  slot[{idx}] = {val}")
            stack.append((f"slot[{idx}]", wide))
        elif op == 0x52:
            stack.append((f"&{_slot_name(ins.imm)}", 2))
        elif op == 0x53:
            stack.append((f"&{pop()}.m{ins.imm}", 2))
        elif op in (0xDC, 0xDD):
            stack.append((f"*{pop()}[{ins.imm}]", wide))
        elif op in (0xDE, 0xDF):
            ref, val = pop(), pop()
            lines.append(f"  *{ref}[{ins.imm}] = {val}")
            stack.append((f"*{ref}[{ins.imm}]", wide))
        elif op in (0x95, 0x96, 0x97, 0x98):
            lines.append(f"  {_slot_name(ins.imm)} {'+=' if op < 0x97 else '-='} 1")
        elif op in (0xBE, 0xBF):
            e = stack[-1] if stack else ("<stack>", 1)
            stack.append(e)
        elif op == 0x0A:
            e = pop()
            if "(" in e or not e.startswith(("&", "local", "arg", "this", "*", "slot[")):
                lines.append(f"  {e}")
        elif op == 0x0B:
            pop_cells(ins.imm)
        elif op == 0x16:
            target = ins.operands[0]
            callee = by_offset.get(target)
            nargs, nret = function_signature(callee) if callee else (0, 1)
            args = pop_cells(nargs)
            # The last argument is the callee's receiver (`this`).
            call = (f"{args[-1]}.{fname(target)}({', '.join(args[:-1])})" if args
                    else f"{fname(target)}()")
            if nret:
                stack.append((call, nret))
            else:
                lines.append(f"  {call}")
        elif op == 0x15:
            args = pop_cells(ins.imm // 8)
            call = f"{native_name(ins.operands[0])}({', '.join(args)})"
            cells = natives.get(ins.operands[0], 1)
            if cells:
                stack.append((call, cells))
            else:
                lines.append(f"  {call}")
        elif op == 0x14:
            slot = ins.operands[0]
            if slot in methods:
                have = sum(c for _, c in stack)
                fits = [sig for sig in methods[slot] if 0 < sig[0] <= have]
                nargs, nret = fits[0] if fits else methods[slot][0]
                args = pop_cells(nargs)
            else:
                args, nret = [e for e, _ in stack], 1
                stack.clear()
            call = (f"{args[-1]}.method_{slot:x}({', '.join(args[:-1])})" if args
                    else f"method_{slot:x}()")
            if nret:
                stack.append((call, nret))
            else:
                lines.append(f"  {call}")
        elif op in (0x0C, 0x0D, 0x0E):
            stack.append((f"{name}(0x{ins.operands[0]:x})", 1))
        elif op in (0x11, 0x12):
            value = pop()
            flush()
            lines.append(f"  return {value}")
        elif op == 0x13:
            flush()
            lines.append("  return")
        elif op == 0x56:
            flush()
            lines.append(f"  goto L{ins.offset + 4 + ins.imm:x}")
        elif op in (0x54, 0x55):
            lines.append(f"  if not {pop()}: goto L{ins.offset + 4 + ins.imm:x}")
        elif op in (0xDA, 0xDB):
            lines.append(f"  if {pop()}: goto L{ins.offset + 4 + ins.imm:x}")
        elif op == 0x99:
            lines.append(f"  if {pop()} is null: goto L{ins.offset + 4 + ins.imm:x}")
        elif op == 0x9A:
            lines.append(f"  if {pop()} is not null: goto L{ins.offset + 4 + ins.imm:x}")
        elif 0xC4 <= op <= 0xD7:
            base = name[:-2] if name.endswith("64") else name
            b, a = pop(), pop()
            lines.append(f"  if {a} {_JUMP_COND[base]} {b}: goto L{ins.offset + 4 + ins.imm:x}")
        elif op in SWITCH32 or op in SWITCH64:
            v = pop()
            default, cases = switch_targets(ins)
            groups: dict[int, list[int]] = {}
            for c, t in cases:
                groups.setdefault(t, []).append(c)
            lines.append(f"  switch {v}: " + "; ".join(
                f"{','.join(map(str, cs))} -> L{t:x}" for t, cs in groups.items()) + f"; else -> L{default:x}")
        elif op == 0x00:
            pass
        else:
            lines.append(f"  ; {name}")
    return lines


# Native functions are registered by dndclient64.exe with 32-bit ids: high 16 bits group the
# natives into a package, low 16 bits number them. Group 0x53 is the math library; names here
# come from reading each native (CRT import it calls, or its compare / min / max code).
NATIVE_NAMES = {
    0x530001: "math.atan2_deg?", 0x530002: "math.dmax", 0x530003: "math.dmin", 0x530004: "math.abs",
    0x530005: "math.acos", 0x530006: "math.asin", 0x530007: "math.atan", 0x530008: "math.ceil",
    0x530009: "math.cos", 0x53000A: "math.exp", 0x53000B: "math.dabs", 0x53000C: "math.floor",
    0x53000D: "math.fmod", 0x53000E: "math.max", 0x53000F: "math.min", 0x530010: "math.log",
    0x530011: "math.log10", 0x530012: "math.pow", 0x530013: "math.sin", 0x530014: "math.sqrt",
    0x530015: "math.tan", 0x530016: "math.umin", 0x530017: "math.umax", 0x530018: "math.round",
    0x530019: "math.fpow", 0x53001A: "math.ipow", 0x53001B: "math.min64", 0x53001C: "math.max64",
    0x53001D: "math.fmin", 0x53001E: "math.fmax", 0x53001F: "math.dround",
    0x530020: "math.fis_valid", 0x530021: "math.dis_valid", 0x530022: "math.fis_zero",
    0x530023: "math.dis_zero", 0x530024: "math.fnear", 0x530025: "math.dnear",
}


# Other groups, named from how the bytecode uses them (arguments it passes, results it tests)
# and verified against `dndclient64.exe` native handlers (`0x61` RPCBuffer, `0x5b2` NetEngine).
NATIVE_GROUPS = {0x53: "math", 0x61: "rpc", 0x96: "str", 0x97: "text", 0x102: "prop", 0x6D: "rec",
                 0x3C4: "cmd", 0x7F: "sinfo", 0x5B2: "net"}
NATIVE_NAMES.update({
    0x610001: "rpc.write_u32", 0x610002: "rpc.write_f32", 0x610003: "rpc.write_f64",
    0x610004: "rpc.write_u64", 0x610005: "rpc.write_obj_ref",
    0x610006: "rpc.read_u32", 0x610007: "rpc.read_f32", 0x610008: "rpc.read_f64",
    0x610009: "rpc.read_u64", 0x61000A: "rpc.read_obj_or_str", 0x61000B: "rpc.has_more?",
    0x61000D: "rpc.begin_read",
    0x5B20001: "net.send_ifun_1", 0x5B20002: "net.send_ifun_2", 0x5B20003: "net.send_ifun_3",
    0x5B20005: "net.send_ifun_5", 0x5B20006: "net.send_ifun_6", 0x5B20007: "net.send_ifun_7",
    0x5B20008: "net.send_ifun_8", 0x5B20009: "net.send_ifun_9", 0x5B2000A: "net.send_ifun_a",
    0x5B2000B: "net.send_ifun_b", 0x5B2000C: "net.send_ifun_c", 0x5B2000D: "net.send_ifun_d",
    0x960001: "str.from_object?", 0x960002: "str.from_int", 0x960006: "str.concat_int?",
    0x960009: "str.concat", 0x96000D: "str.append",
    0x970005: "text.append_line?", 0x97000D: "text.equals_nocase?",
    0x102003D: "prop.set", 0x1020036: "prop.set_scaled?",
    0x6D0005: "rec.add?", 0x6D000E: "rec.set_field",
    0x3C40002: "cmd.register", 0x3C40004: "cmd.alias",
    0x7F0008: "sinfo.set_var?", 0x7F001B: "sinfo.set_var_prop?",
})


def native_name(nid: int) -> str:
    if nid in NATIVE_NAMES:
        return NATIVE_NAMES[nid]
    group = NATIVE_GROUPS.get(nid >> 16)
    return f"{group}.n{nid & 0xFFFF:x}" if group else f"native_{nid >> 16:x}_{nid & 0xFFFF:x}"


def auto_names(funcs: list[Function], prop_defs: dict) -> dict[int, str]:
    """Name property accessors from how they are used.

    Helpers are called as `helper(default, property_id, object)`; the property type that most
    callers pass names the helper (`get_Int32`, `get_Float` ...): getters call a property method
    (0x14), setters call a native of group 0x102 and return 1. Thin wrappers that pass one
    constant property to a helper take that property's name (`get_Combat_ArmorBonus`); a
    function that stores exactly one property through a setter is `compute_<property>`.
    """
    from collections import Counter, defaultdict

    from .property_schema import PROPERTY_TYPE_NAMES

    by_off = {f.offset: f for f in funcs}
    types: dict[int, Counter] = defaultdict(Counter)
    for f in funcs:
        seq = f.instructions
        for k, ins in enumerate(seq):
            if ins.opcode == 0x16 and k >= 2 and seq[k - 2].opcode == 0x01:
                pdef = prop_defs.get(seq[k - 2].operands[0])
                if pdef is not None:
                    types[ins.operands[0]][pdef.data_type] += 1
    names: dict[int, str] = {}
    for off, counter in types.items():
        fn = by_off.get(off)
        if fn is None or sum(counter.values()) < 5 or len(fn.instructions) > 14:
            continue
        tname = PROPERTY_TYPE_NAMES.get(counter.most_common(1)[0][0], "Value")
        ops = [i.opcode for i in fn.instructions]
        if 0x14 in ops:
            names[off] = f"get_{tname}"
        elif 0x15 in ops:
            names[off] = f"set_{tname}"
    for f in funcs:
        if f.offset in names or len(f.instructions) > 16:
            continue
        props = [i.operands[0] for i in f.instructions if i.opcode == 0x01 and i.operands[0] in prop_defs]
        helpers = [names[i.operands[0]] for i in f.instructions if i.opcode == 0x16 and i.operands[0] in names]
        if len(props) == 1 and len(helpers) == 1:
            verb = "get" if helpers[0].startswith("get_") else "set"
            names[f.offset] = f"{verb}_{prop_defs[props[0]].name}"
    # Larger functions that store exactly one property through a setter compute it.
    for f in funcs:
        if f.offset in names:
            continue
        seq = f.instructions
        stored = {seq[k - 2].operands[0] for k, i in enumerate(seq)
                  if i.opcode == 0x16 and k >= 2 and names.get(i.operands[0], "").startswith("set_")
                  and seq[k - 2].opcode == 0x01 and seq[k - 2].operands[0] in prop_defs}
        if len(stored) == 1:
            names[f.offset] = f"compute_{prop_defs[stored.pop()].name}"
    return names

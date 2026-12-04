import struct

from ddo_offline import wlib_disasm as w
from ddo_offline.property_schema import PropertyDefinition


def word(op, imm=0, tag=0):
    return struct.pack("<I", (imm & 0xFFFF) << 16 | tag << 8 | op)


def u32(v):
    return struct.pack("<I", v)


def enter(args, locals_=0):
    return word(0x10) + u32(args * 8 << 16 | locals_ * 8)


PROP = 0x100008B9
PROP_DEFS = {PROP: PropertyDefinition(prop_id=PROP, name="Combat_InnateArmorBonus", data_type=2)}


def library():
    """getter helper @0, a thin wrapper @0x30, and a formula @0x64 calling it."""
    helper = (enter(3, 1) + word(0x9B) + word(0xAB) + word(0x52) + word(0x9C) + word(0x45)
              + word(0x14) + u32(0x2A) + word(0x0A) + word(0x9D) + word(0x11))
    assert len(helper) == 0x30
    wrapper = (enter(1) + word(0x45) + word(0x99, 0x1C) + word(0x05) + word(0x01, tag=2) + u32(PROP)
               + word(0x45) + word(0x16) + u32(0) + word(0x11) + word(0x05) + word(0x11))
    assert len(wrapper) == 0x34
    formula = (enter(1, 1) + word(0x4C, 5) + word(0x16) + u32(0x30) + word(0x35)
               + word(0x01, tag=3) + u32(struct.unpack("<I", struct.pack("<f", 1.5))[0])
               + word(0x2B) + word(0x15, 8) + u32(0x530018) + word(0xAB)
               + word(0x9D) + word(0x03, 10) + word(0xC8, 8) + word(0x9D) + word(0x11)
               + word(0x03, 10) + word(0x11))
    # the wrapper is called a few times so the helper's property type is known
    callers = b"".join(enter(1) + word(0x05) + word(0x01, tag=2) + u32(PROP) + word(0x45)
                       + word(0x16) + u32(0) + word(0x11) for _ in range(5))
    return helper + wrapper + formula + callers


def test_every_opcode_has_a_name():
    named = set(w.NAMES)
    assert named == set(range(0xE0)) - set(w.UNUSED)
    assert w.NAMES[0x17] == "add" and w.NAMES[0x18] == "add64"
    assert w.NAMES[0xC4] == "jne" and w.NAMES[0xD7] == "jult64"
    assert w.NAMES[0x5F] == "eq" and w.NAMES[0x72] == "uge64"


def test_branch_targets_are_relative_to_next_word():
    ins = w.decode(word(0x56, 8) + word(0x00) + word(0x00) + word(0x13))
    assert ins[0].offset + 4 + ins[0].imm == ins[3].offset
    assert "-> 0000000c" in w.format_instruction(ins[0])


def test_signature_from_prologue():
    funcs = w.functions(w.decode(library()))
    assert w.function_signature(funcs[0]) == (3, 1)
    assert w.function_signature(funcs[2]) == (1, 1)


def test_auto_names_accessors():
    funcs = w.functions(w.decode(library()))
    names = w.auto_names(funcs, PROP_DEFS)
    assert names[0x00] == "get_Int32"
    assert names[0x30] == "get_Combat_InnateArmorBonus"


def test_pseudocode_formula():
    funcs = w.functions(w.decode(library()))
    by_off = {f.offset: f for f in funcs}
    names = w.auto_names(funcs, PROP_DEFS)
    text = w.pseudocode(by_off[0x64], by_off, {PROP: "Combat_InnateArmorBonus"}, None, names)
    assert text[0] == "  local0 = math.round(((float)this.m5.get_Combat_InnateArmorBonus() * 1.5))"
    assert text[1] == "  if local0 >= 10: goto La8"
    assert text[2] == "  return local0"
    assert text[3:] == ["La8:", "  return 10"]
    wrapper = w.pseudocode(by_off[0x30], by_off, {PROP: "Combat_InnateArmorBonus"}, None, names)
    assert wrapper[1] == "  return this.get_Int32(0, Combat_InnateArmorBonus)"


def test_constructor_returns_receiver():
    code = enter(1) + word(0x13) + enter(1) + word(0x45) + word(0x16) + u32(0) + word(0x11)
    funcs = w.functions(w.decode(code))
    by_off = {f.offset: f for f in funcs}
    assert w.pseudocode(funcs[1], by_off) == ["  this.fn_0()", "  return this"]


def test_store_member_keeps_value():
    code = enter(1) + word(0x0F) + u32(0) + word(0x50) + word(0x0A) + word(0x13)
    fn = w.functions(w.decode(code))[0]
    assert w.pseudocode(fn, strings=["Test"]) == ["  this.m0 = 'Test'", "  return"]


def test_native_names():
    assert w.native_name(0x53000E) == "math.max"
    assert w.native_name(0x6D0005) == "rec.add?"
    assert w.native_name(0x960003) == "str.n3"
    assert w.native_name(0x7770001) == "native_777_1"


def test_vtables_and_method_signatures():
    code = enter(2) + word(0x13) + enter(4) + word(0x07) + word(0x11)
    funcs = w.functions(w.decode(code))
    by_off = {f.offset: f for f in funcs}
    section = b"\x00\x01" + bytes([3]) + struct.pack("<3I", 0, 0xFFFFFFFF, 0x0C) + b"\x00"
    tables = w.vtables(section, funcs)
    assert tables == [(2, (0, 0xFFFFFFFF, 0x0C))]
    sigs = w.method_signatures(tables, by_off)
    assert sigs == {0: [(2, 0)], 2: [(4, 1)]}
    caller = enter(1) + word(0x05) + word(0x05) + word(0x05) + word(0x45) + word(0x14) + u32(2) + word(0x11)
    fn = w.functions(w.decode(caller))[0]
    assert w.pseudocode(fn, methods=sigs) == ["  return this.method_2(0, 0, 0)"]

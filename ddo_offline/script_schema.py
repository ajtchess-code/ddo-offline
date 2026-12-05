"""Field lists of the client's script-graph classes, read from the player's dndclient64.exe.

Each script node and port class registers its fields with the client's reflection system in a
static function (found from the class-name string, e.g. "ConversationScriptNode"). A field
registration stores the reflection type at +0x9c (`mov dword [reg+0x9c], imm32`), the game
property id at +0xac and the property data type at +0xa8, and names the field in a call to
0x140c64060 with the name in rdx (`lea rdx, [rip+disp32]`). The parent class is passed as a
function pointer to 0x140c63470. Serialized graphs (0x07, 0x0c) store a node's own fields, then
its parents', then ScriptNode's, in registration order (see GAMELOGIC.md).

Reflection types: 1 enum, 2 data id, 3 bool, 4 int, 5 u32, 10 float, 12/18 vector, 13 color,
14 string, 15 StringInfo, 16 waveform, 17 property id, 20 bit field, 0 (unset) custom: a typed
property value or a property collection.

Pure Python (no disassembler): byte patterns inside each function's .pdata range. Output stays
on the player's machine; nothing from the client is stored in the repository.
"""

from __future__ import annotations

import bisect
import re
import struct
from pathlib import Path

REGISTER_FIELD_NAME = 0x140C64060
REGISTER_PARENT = 0x140C63470
REGISTER_FIELD_DONE = 0x140C63510
NEW_FIELD = 0x140C63090  # allocates a field record; one call per serialized field


class _PE:
    def __init__(self, data: bytes) -> None:
        self.data = data
        pe = struct.unpack_from("<I", data, 0x3C)[0]
        nsec = struct.unpack_from("<H", data, pe + 6)[0]
        opt = struct.unpack_from("<H", data, pe + 20)[0]
        self.base = struct.unpack_from("<Q", data, pe + 48)[0]
        self.secs = {}
        o = pe + 24 + opt
        for _ in range(nsec):
            name = data[o : o + 8].rstrip(b"\0").decode("latin1")
            vs, va, rs, ra = struct.unpack_from("<IIII", data, o + 8)
            self.secs[name] = (va, vs, ra, rs)
            o += 40

    def section(self, name: str) -> tuple[int, bytes]:
        va, vs, ra, rs = self.secs[name]
        return self.base + va, self.data[ra : ra + rs]

    def read(self, va: int, n: int) -> bytes:
        rva = va - self.base
        for sva, vs, ra, rs in self.secs.values():
            if sva <= rva < sva + max(vs, rs):
                return self.data[ra + rva - sva : ra + rva - sva + n]
        return b""

    def cstr(self, va: int) -> str:
        return self.read(va, 96).split(b"\0")[0].decode("latin1", "replace")


def extract_schema(exe: Path) -> dict:
    """{class name: {"parent": name or None, "fields": [[name, reflection type, property id], ...]}}"""
    pe = _PE(Path(exe).read_bytes())
    text_va, text = pe.section(".text")
    rdata_va, rdata = pe.section(".rdata")
    pdata_va, pdata = pe.section(".pdata")
    funcs = []
    for i in range(0, len(pdata) - 12, 12):
        b, e, _ = struct.unpack_from("<III", pdata, i)
        if b == 0:
            break
        funcs.append((pe.base + b, pe.base + e))
    funcs.sort()
    starts = [b for b, _ in funcs]

    # rip-relative LEAs: target -> sites
    leas: dict[int, list[int]] = {}
    for m in re.finditer(rb"[\x48\x4c]\x8d[\x05\x0d\x15\x1d\x25\x2d\x35\x3d]", text):
        i = m.start()
        tgt = text_va + i + 7 + struct.unpack_from("<i", text, i + 3)[0]
        leas.setdefault(tgt, []).append(text_va + i)

    names = {}
    for m in re.finditer(rb"(?<![A-Za-z])[A-Z][A-Za-z]{2,60}(?:ScriptNode|Port|Params|ScriptTarget)\x00", rdata):
        names[rdata_va + m.start()] = m.group()[:-1].decode()

    classes: dict[str, tuple[int, int | None, list]] = {}
    fn_class: dict[int, str] = {}
    for va, name in names.items():
        sites = leas.get(va)
        if not sites:
            continue
        k = bisect.bisect_right(starts, sites[0]) - 1
        if k < 0:
            continue
        fs, fe = funcs[k]
        body = text[fs - text_va : fe - text_va]
        fields, cur, parent, last_rdx, last_lea = [], {}, None, None, None
        segs, seg = [], None
        i = 0
        while i < len(body):
            # mov dword [reg+disp32], imm32  (C7 80..87 disp32 imm32) or disp8 form (C7 40..47 disp8 imm32)
            if body[i] == 0xC7 and i + 1 < len(body):
                modrm = body[i + 1]
                if 0x80 <= modrm <= 0x87 and modrm != 0x84 and i + 10 <= len(body):
                    disp, imm = struct.unpack_from("<iI", body, i + 2)
                    if disp in (0x9C, 0xA8, 0xAC):
                        cur[disp] = imm
                        if seg is not None:
                            seg[disp] = imm
                    i += 10
                    continue
            if body[i] in (0x48, 0x4C) and i + 7 <= len(body) and body[i + 1] == 0x8D and (body[i + 2] & 0xC7) == 0x05:
                tgt = fs + i + 7 + struct.unpack_from("<i", body, i + 3)[0]
                last_lea = tgt
                if body[i] == 0x48 and body[i + 2] == 0x15:
                    last_rdx = tgt
                i += 7
                continue
            if body[i] == 0xE8 and i + 5 <= len(body):
                tgt = fs + i + 5 + struct.unpack_from("<i", body, i + 1)[0]
                if tgt == NEW_FIELD:
                    seg = {}
                    segs.append(seg)
                elif tgt == REGISTER_FIELD_NAME:
                    if seg is not None:
                        seg["named"] = True
                    cur["name"] = pe.cstr(last_rdx) if last_rdx else "?"
                    fields.append(cur)
                    cur = {}
                elif tgt == REGISTER_FIELD_DONE:
                    if cur and fields:
                        for key, val in cur.items():
                            fields[-1].setdefault(key, val)
                    cur = {}
                elif tgt == REGISTER_PARENT and last_lea:
                    parent = last_lea
                i += 5
                continue
            i += 1
        # Fields registered without a name call still serialize; they follow the named ones.
        named = {f.get(0xAC) for f in fields}
        # Only after a named one: a leading unnamed record (ScriptletScriptNode) is not serialized.
        first = next((k for k, sg in enumerate(segs) if sg.get("named")), len(segs))
        for k, sg in enumerate(segs):
            if k > first and not sg.get("named") and sg.get(0xAC) is not None and sg[0xAC] not in named:
                rec = {"name": f"unnamed{k}", 0x9C: sg.get(0x9C), 0xAC: sg[0xAC]}
                # a component of the previous property (CameraShake OffsetY/Z after OffsetX)
                # follows it; anything else is serialized after the named fields
                at = next((i for i, f in enumerate(fields) if f.get(0xAC) == sg[0xAC] - 1), None)
                if at is None:
                    fields.append(rec)
                else:
                    fields.insert(at + 1, rec)
                named.add(sg[0xAC])
        if fields or parent:
            classes[name] = (fs, parent, fields)
            fn_class[fs] = name
    out = {}
    for name, (_fs, parent, fields) in classes.items():
        out[name] = {
            "parent": fn_class.get(parent) if parent else None,
            "fields": [[f.get("name"), f.get(0x9C), f.get(0xAC)] for f in fields if f.get("name")],
        }
    return out

"""Reader for Havok 2011 binary tagfiles, as embedded in DDO's setups (0x04, skeletons) and
animations (0x05).

A tagfile starts with the magic `1E 0D B0 CA CE FA 11 D0`, then a stream of tags. Integers are
LEB128-encoded and zig-zag signed. Tags: 1 file info (version), 2 class definition, 3 object,
4 object (remembered for back-references), 5 back-reference, 6 null object, 7 end of file.

A class definition is: name (string), version, parent class index, member count, then members
as (name, type[, class name for struct/object types][, tuple size]). Member types: 0 void
(not stored), 1 byte, 2 int, 3 real, 4..7 vector of 4/8/12/16 reals, 8 object reference,
9 struct, 10 string; flag 0x10 array, 0x20 tuple.

Strings are length-prefixed; a negative length refers to an earlier string (index -length).
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Any, Optional

MAGIC = b"\x1e\x0d\xb0\xca\xce\xfa\x11\xd0"

T_VOID, T_BYTE, T_INT, T_REAL, T_VEC4, T_VEC8, T_VEC12, T_VEC16, T_OBJECT, T_STRUCT, T_CSTRING = range(11)
T_ARRAY = 0x10
T_TUPLE = 0x20
VEC_SIZES = {T_VEC4: 4, T_VEC8: 8, T_VEC12: 12, T_VEC16: 16}


class TagfileError(ValueError):
    pass


@dataclass
class Member:
    name: str
    type: int
    class_name: str = ""
    tuple_size: int = 0

    @property
    def base(self) -> int:
        return self.type & 0x0F


@dataclass
class HkClass:
    name: str
    version: int
    parent: int
    members: list[Member] = field(default_factory=list)


class TagfileReader:
    def __init__(self, data: bytes, start: int = 0) -> None:
        if data[start : start + 8] != MAGIC:
            raise TagfileError("not a Havok tagfile")
        self.d = data
        self.p = start + 8
        self.strings: list[str] = ["", "", ""]  # back-references count from 3 (checked on DDO data)
        self.classes: list[Optional[HkClass]] = [None]
        self.objects: list[Any] = []
        self.version = 0

    # -- primitives -------------------------------------------------------------------------
    def varint(self) -> int:
        result = shift = 0
        while True:
            b = self.d[self.p]
            self.p += 1
            result |= (b & 0x7F) << shift
            if not b & 0x80:
                break
            shift += 7
        return (result >> 1) ^ -(result & 1)

    def string(self) -> str:
        n = self.varint()
        if n <= 0:
            return self.strings[-n] if -n < len(self.strings) else ""
        s = self.d[self.p : self.p + n].decode("latin-1")
        self.p += n
        self.strings.append(s)
        return s

    def floats(self, n: int) -> tuple:
        v = struct.unpack_from(f"<{n}f", self.d, self.p)
        self.p += 4 * n
        return v

    # -- classes ----------------------------------------------------------------------------
    def read_class(self) -> HkClass:
        name = self.string()
        version = self.varint()
        parent = self.varint()
        n = self.varint()
        cls = HkClass(name, version, parent)
        for _ in range(n):
            mname = self.string()
            mtype = self.varint()
            m = Member(mname, mtype)
            if mtype & T_TUPLE:
                m.tuple_size = self.varint()
            if (mtype & 0x0F) in (T_OBJECT, T_STRUCT):
                m.class_name = self.string()
            cls.members.append(m)
        self.classes.append(cls)
        return cls

    def all_members(self, cls_index: int) -> list[Member]:
        chain = []
        i = cls_index
        while i:
            c = self.classes[i]
            chain.append(c)
            i = c.parent
        out: list[Member] = []
        for c in reversed(chain):
            out.extend(c.members)
        return out

    def class_index(self, name: str) -> int:
        for i, c in enumerate(self.classes):
            if c is not None and c.name == name:
                return i
        raise TagfileError(f"unknown class {name}")

    # -- values -----------------------------------------------------------------------------
    def bitfield(self, n: int) -> list[bool]:
        nbytes = (n + 7) // 8
        raw = self.d[self.p : self.p + nbytes]
        self.p += nbytes
        return [bool(raw[i // 8] >> (i % 8) & 1) for i in range(n)]

    def read_object_body(self, cls_index: int) -> dict:
        members = self.all_members(cls_index)
        present = self.bitfield(len(members))
        obj: dict[str, Any] = {"__class__": self.classes[cls_index].name}
        for m, has in zip(members, present):
            if has:
                obj[m.name] = self.read_value(m)
        return obj

    def read_scalar(self, base: int, class_name: str) -> Any:
        if base == T_BYTE:
            v = self.d[self.p]
            self.p += 1
            return v
        if base == T_INT:
            return self.varint()
        if base == T_REAL:
            return self.floats(1)[0]
        if base in VEC_SIZES:
            return self.floats(VEC_SIZES[base])
        if base == T_OBJECT:
            return ("ref", self.varint())
        if base == T_STRUCT:
            return self.read_object_body(self.class_index(class_name))
        if base == T_CSTRING:
            return self.string()
        raise TagfileError(f"unknown type {base}")

    def read_value(self, m: Member) -> Any:
        if m.type & T_ARRAY:
            return self.read_array(m.base, m.class_name)
        if m.type & T_TUPLE:
            return [self.read_scalar(m.base, m.class_name) for _ in range(m.tuple_size)]
        return self.read_scalar(m.base, m.class_name)

    def read_array(self, base: int, class_name: str) -> list:
        n = self.varint()
        if n == 0:
            return []
        if base == T_BYTE:
            v = list(self.d[self.p : self.p + n])
            self.p += n
            return v
        if base == T_INT:
            # A width code (4 seen: 32-bit ints) followed by one packed value per element. For
            # hkaSkeleton.parentIndices the values aren't plain parent indices (a 167-bone
            # skeleton gives -2, 0, 1, 1, ...); kept as stored.
            _width = self.varint()
            return [self.varint() for _ in range(n)]
        if base == T_REAL:
            v = list(self.floats(n))
            return v
        if base in VEC_SIZES:
            k = VEC_SIZES[base]
            flat = self.floats(n * k)
            return [flat[i * k : (i + 1) * k] for i in range(n)]
        if base == T_STRUCT:
            # Arrays of structs are stored by member: which members are present, then each
            # present member's values for every element.
            ci = self.class_index(class_name)
            members = self.all_members(ci)
            present = self.bitfield(len(members))
            rows: list[dict] = [{"__class__": class_name} for _ in range(n)]
            for m, has in zip(members, present):
                if not has:
                    continue
                if m.type & (T_ARRAY | T_TUPLE) or m.base == T_STRUCT:
                    for r in rows:
                        r[m.name] = self.read_value(m)
                elif m.base in (T_REAL,) or m.base in VEC_SIZES:
                    for r in rows:
                        r[m.name] = self.read_scalar(m.base, m.class_name)
                else:
                    for r in rows:
                        r[m.name] = self.read_scalar(m.base, m.class_name)
            return rows
        return [self.read_scalar(base, class_name) for _ in range(n)]

    # -- stream -----------------------------------------------------------------------------
    def read(self, max_tags: int = 100000) -> list:
        for _ in range(max_tags):
            if self.p >= len(self.d):
                break
            tag = self.varint()
            if tag == 1:
                self.version = self.varint()
            elif tag == 2:
                self.read_class()
            elif tag in (3, 4):
                ci = self.varint()
                obj = self.read_object_body(ci)
                self.objects.append(obj)
            elif tag == 5:
                self.objects.append(("backref", self.varint()))
            elif tag == 6:
                self.objects.append(None)
            elif tag == 7:
                break
            else:
                raise TagfileError(f"unknown tag {tag} at {self.p - 1}")
        return self.objects


def read_tagfile(data: bytes, start: Optional[int] = None) -> TagfileReader:
    if start is None:
        start = data.find(MAGIC)
        if start < 0:
            raise TagfileError("no Havok tagfile in record")
    r = TagfileReader(data, start)
    r.read()
    return r

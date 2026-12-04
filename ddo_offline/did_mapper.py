"""Named-ID tables (0x28 records in client_general.dat): the game's own names for records.

Each 0x28 record maps names to data ids. 0x28000000 is the master list: one entry per category
(SOUND, EMAPPER, UNIQUEDB, UILAYOUT, STRINGTABLE, WEENIECONTENT, FEAT, RIPCORDS ...) pointing at
that category's own 0x28 record. Together they name about 2,700 records, for example:

- EMAPPER (0x28000001): enum tables, `SoundChannel` -> 0x230002b1 (263 names)
- UNIQUEDB (0x28000002): singletons, `WorldEntityDefaultProperties` -> 0x78000001, `PlacesTable`
- WEENIECONTENT (0x2800000e): 1,111 templates by name (`ContextMenuSystemGlobals` -> 0x7000007c)
- FEAT (0x28000013): feat templates; STRINGTABLE, UILAYOUT, FONT, KEYMAP, REGION, MUSIC ...
- COMPRESSIONDICTIONARY (0x28000018): the network Huffman tables (Client2Server 0x0e010000,
  Server2Client 0x0e010001, Server2ClientDeferred 0x0e010002)

Layout after the u32 did, repeated until the end of the record (a second group holds extra
entries, e.g. 117 more enum names):

    u8 version, packed count, count x (u32 key, u32 did)
    u8 version, packed count, count x (u32 key, packed length, latin-1 name)

Packed counts and lengths are one byte, or two (big-endian, top bit set) when 0x80 or more.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Optional

MASTER_DID = 0x28000000


def _packed(data: bytes, p: int) -> tuple[int, int]:
    b = data[p]
    if b & 0x80:
        return ((b & 0x7F) << 8) | data[p + 1], p + 2
    return b, p + 1


@dataclass
class DidMapper:
    did: int
    entries: dict[str, int] = field(default_factory=dict)  # name -> did
    keys: dict[str, int] = field(default_factory=dict)     # name -> key

    def name_of(self, did: int) -> Optional[str]:
        for name, value in self.entries.items():
            if value == did:
                return name
        return None


def parse_did_mapper(data: bytes) -> DidMapper:
    did = struct.unpack_from("<I", data, 0)[0]
    out = DidMapper(did)
    p = 4
    while p < len(data):
        p += 1
        n, p = _packed(data, p)
        pairs = []
        for _ in range(n):
            pairs.append(struct.unpack_from("<II", data, p))
            p += 8
        p += 1
        m, p = _packed(data, p)
        names = {}
        for _ in range(m):
            key = struct.unpack_from("<I", data, p)[0]
            length, p = _packed(data, p + 4)
            names[key] = data[p:p + length].decode("latin-1")
            p += length
        for key, value in pairs:
            name = names.get(key, f"key_{key:x}")
            out.entries[name] = value
            out.keys[name] = key
    return out


def load_names(read_record) -> dict[int, str]:
    """{did: "CATEGORY/Name"} for every named record.

    `read_record(did)` returns a record's bytes from client_general.dat, or None.
    """
    master_bytes = read_record(MASTER_DID)
    if not master_bytes:
        return {}
    master = parse_did_mapper(master_bytes)
    names: dict[int, str] = {}
    for category, sub_did in master.entries.items():
        if not sub_did or sub_did == MASTER_DID:
            continue
        data = read_record(sub_did)
        if not data:
            continue
        try:
            sub = parse_did_mapper(data)
        except (struct.error, IndexError):
            continue
        names[sub_did] = f"DIDMAPPER/{category}"
        for name, did in sub.entries.items():
            if did:
                names.setdefault(did, f"{category}/{name}")
    return names

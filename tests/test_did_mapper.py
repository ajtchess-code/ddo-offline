import struct

from ddo_offline.did_mapper import MASTER_DID, load_names, parse_did_mapper


def mapper(did, entries, extra=()):
    out = struct.pack("<I", did)
    for group in (entries, extra):
        out += bytes([1, len(group)]) + b"".join(struct.pack("<II", k, v) for k, _, v in group)
        out += bytes([1, len(group)]) + b"".join(
            struct.pack("<I", k) + bytes([len(n)]) + n.encode() for k, n, _ in group)
    return out


def test_parse_groups_and_names():
    m = parse_did_mapper(mapper(0x28000001, [(1, "SoundChannel", 0x230002B1)], [(7, "Extra", 0x23000005)]))
    assert m.entries == {"SoundChannel": 0x230002B1, "Extra": 0x23000005}
    assert m.name_of(0x23000005) == "Extra"


def test_long_names_use_two_byte_length():
    name = "N" * 200
    data = struct.pack("<I", 0x28000002) + bytes([1, 1]) + struct.pack("<II", 5, 0x78000001)
    data += bytes([1, 1]) + struct.pack("<I", 5) + bytes([0x80, 200]) + name.encode()
    assert parse_did_mapper(data).entries == {name: 0x78000001}


def test_load_names_follows_master():
    records = {
        MASTER_DID: mapper(MASTER_DID, [(1, "EMAPPER", 0x28000001)]),
        0x28000001: mapper(0x28000001, [(3, "Ability", 0x23000009)]),
    }
    names = load_names(records.get)
    assert names[0x23000009] == "EMAPPER/Ability"
    assert names[0x28000001] == "DIDMAPPER/EMAPPER"

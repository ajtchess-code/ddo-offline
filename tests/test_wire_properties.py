import struct
import unittest

from ddo_offline.wire_properties import (
    DEFAULT_ROSTER_34_TRAILER,
    AppearanceKeyInfo,
    CreatedCharacterSpec,
    PropertySchemaCache,
    build_character_roster_34_payload,
    encode_packed_uint,
    encode_prop,
    encode_prop_id,
    encode_string_info_literal,
    parse_create_character_21,
    read_packed_uint,
    read_prop_id,
    read_prop_value,
)


def _build_synthetic_21(name: str, species: int, entity_did: int, class_did: int) -> bytes:
    """Build a valid C->S 0x21 Create Character PropertyCollection payload."""
    props = [
        (0x10000ABD, "Enum", species),
        (0x10000642, "Enum", 0x1000),
        (0x100008C4, "DataID", class_did),
        (0x10000539, "Int32", 10),
        (0x1000053A, "Int32", 8),
        (0x1000053B, "Int32", 8),
        (0x1000053C, "Int32", 10),
        (0x1000053D, "Int32", 8),
        (0x1000053E, "Int32", 10),
        (
            0x100018FB,
            "Array",
            [
                (
                    0x100018FE,
                    "Struct",
                    [
                        (0x1000184F, "Int32", 32),
                        (
                            0x10001973,
                            "Array",
                            [
                                (
                                    0x1000196E,
                                    "Struct",
                                    [
                                        (0x1000196F, "Int32", 16),
                                        (0x10001970, "Int32", 10),
                                        (0x10001971, "Enum", 6),  # Charisma
                                    ],
                                )
                            ],
                        ),
                    ],
                ),
                (
                    0x100018FE,
                    "Struct",
                    [
                        (0x0000036F, "DataID", entity_did),
                    ],
                ),
                (
                    0x100018FE,
                    "Struct",
                    [
                        (
                            0x10001739,
                            "Array",
                            [
                                (
                                    0x000003BD,
                                    "Struct",
                                    [
                                        (0x000003B2, "Float", 0.25),
                                        (0x000003B3, "DataID", 0x20000D84),
                                        (0x000003B6, "Enum", 0x1000000B),
                                    ],
                                ),
                                (0x1000163E, "Color", bytes.fromhex("3b5694ff")),
                                (0x10001634, "Int32", 7),
                            ],
                        )
                    ],
                ),
                (
                    0x100018FE,
                    "Struct",
                    [
                        (0x00000371, "String", "npe_beach"),
                        (0x10000ABE, "BitField32", 0x02000000),
                        (0x10002993, "StringInfo", encode_string_info_literal(name)),
                    ],
                ),
            ],
        ),
    ]
    out = bytearray(struct.pack(">H", len(props)))
    for pid, tname, val in props:
        out.extend(encode_prop(pid, tname, val))
    return bytes(out)


class TestWireProperties(unittest.TestCase):
    def test_prop_id_roundtrip(self) -> None:
        for pid in (0x011C, 0x036F, 0x07F8, 0x10000539, 0x10002993, 0x10008AA8, 0x1000DE34):
            enc = encode_prop_id(pid)
            dec, pos = read_prop_id(enc, 0)
            self.assertEqual(dec, pid)
            self.assertEqual(pos, len(enc))

    def test_create_21_to_roster_34_roundtrip(self) -> None:
        raw21 = _build_synthetic_21("Sorcing", species=0x40, entity_did=0x7002B6BF, class_did=0x7000006C)
        spec = parse_create_character_21(raw21)
        self.assertEqual(spec.name, "Sorcing")
        self.assertEqual(spec.species_enum, 0x40)
        self.assertEqual(spec.entity_did, 0x7002B6BF)
        self.assertEqual(spec.class_name, "Bard")
        self.assertEqual(spec.total_stats["cha"], 20)
        self.assertEqual(len(spec.appearance_keys), 1)
        self.assertEqual(spec.appearance_keys[0].apr_file_did, 0x20000D84)

        iid = bytes.fromhex("e214080000002a02")
        blob34 = build_character_roster_34_payload(spec, char_iid=iid)

        # Decode 0x34 back strictly
        schema = PropertySchemaCache.get()
        pos = 1
        self.assertEqual(blob34[0], 0)
        self.assertEqual(blob34[pos : pos + 8], iid)
        pos += 8
        nlen, pos = read_packed_uint(blob34, pos)
        self.assertEqual(blob34[pos : pos + nlen * 2].decode("utf-16-le"), "Sorcing")
        pos += nlen * 2
        self.assertEqual(struct.unpack_from("<I", blob34, pos)[0], 0x7002B6BF)
        pos += 5
        pcnt, pos = read_packed_uint(blob34, pos)
        decoded = {}
        for _ in range(pcnt):
            pid, pos = read_prop_id(blob34, pos)
            pname, tname = schema[pid]
            val, pos = read_prop_value(blob34, pos, tname, schema)
            decoded[pname] = val
        self.assertEqual(decoded["Character_BardLevel"], 1)
        self.assertEqual(decoded["Creature_Species"], 0x40)
        self.assertEqual(decoded["Av_Skin_Base_Color"], bytes.fromhex("3b5694ff"))
        self.assertEqual(blob34[pos:], DEFAULT_ROSTER_34_TRAILER)

    def test_billing_roles_unlock_all(self) -> None:
        from ddo_offline.ddo_login_flow import build_all_unlocked_billing_roles

        wire = build_all_unlocked_billing_roles()
        max_bit, pos = read_packed_uint(wire, 0)
        mask = wire[pos:]
        self.assertEqual(len(mask), (max_bit + 7) // 8)
        self.assertGreaterEqual(max_bit, 334)

        def is_set(bit_1based: int) -> bool:
            idx = bit_1based - 1
            return bool(mask[idx // 8] & (1 << (idx % 8)))

        # Key unlocks must be set: VIP/Standard(22), Monk(33), 32PtBuild(92), Dragonborn(291), Alchemist(334)
        for bit in (22, 33, 66, 67, 85, 92, 111, 123, 247, 283, 291, 334):
            self.assertTrue(is_set(bit), f"Expected billing bit {bit} to be unlocked")
        # StormreachGuest (24) must NOT be set
        self.assertFalse(is_set(24))


if __name__ == "__main__":
    unittest.main()

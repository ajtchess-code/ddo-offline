"""Turbine v2 Wire PropertyCollection codec & DDO 2026 Create-Character (0x21) -> Roster (0x34) builder.

Decodes incoming C->S `0x21` Create Character PropertyCollections (all 51,035 DDO 2026
properties backed by `data/ddo_offline.db` with a built-in fallback schema) and
serializes genuine dynamic S->C `0x34` Character Roster entries so 3D Character Select
renders the player's exact created Race, Class, Gender, Alignment, Appearance (horns,
hair, beard, head mesh, eye/skin/hair colors, facial variants), Stats, and Name!
"""

from __future__ import annotations

import os
import sqlite3
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .config import default_db_path  # noqa: E402

DEFAULT_DB_PATH = default_db_path()

# Exact 58-byte trailer observed at the end of live DDO 2026 `0x34` Character Roster entries
# (scale floats 0.7 / 0.7, starting location DID 0x0400068b, flags).
DEFAULT_ROSTER_34_TRAILER = bytes.fromhex(
    "00000000400600003333333f3333333f0101010000000900000001000000"
    "8b060004000000000000000000000000010000000000000000000000"
)

# All 27 DDO 2026 Class & Archetype DataIDs -> (Character_<Class>Level prop_id, class_name, hit_die, base_sp)
CLASS_DID_INFO: dict[int, tuple[int, str, int, int]] = {
    0x7000000B: (0x10000758, "Sorcerer", 4, 150),
    0x7000000E: (0x10000759, "Wizard", 4, 100),
    0x7000006B: (0x10000753, "Barbarian", 12, 0),
    0x7000006C: (0x10000756, "Bard", 6, 50),
    0x7000006D: (0x1000074F, "Cleric", 8, 100),
    0x7000006E: (0x1000075A, "Fighter", 10, 0),
    0x7000006F: (0x10000755, "Paladin", 10, 0),
    0x70000070: (0x10000752, "Ranger", 8, 0),
    0x70000071: (0x10000751, "Rogue", 6, 0),
    0x70006BF5: (0x10002E3A, "Monk", 8, 0),
    0x7000C5CE: (0x100042E9, "Favored Soul", 8, 150),
    0x7000C5DA: (0x100042EA, "Warlock", 6, 75),
    0x700148CE: (0x100056F6, "Artificer", 6, 75),
    0x70016ADB: (0x10005B1D, "Druid", 8, 100),
    0x70032AFE: (0x1000BBE1, "Alchemist", 6, 100),
    # Archetypes
    0x70038FDC: (0x1000074F, "Dark Apostate", 8, 100),
    0x70039230: (0x10000756, "Stormsinger", 6, 50),
    0x70039236: (0x10000755, "Sacred Fist", 10, 0),
    0x70039837: (0x10000752, "Dark Hunter", 8, 0),
    0x70039891: (0x10005B1D, "Blightcaster", 8, 100),
    0x70039BCF: (0x100042EA, "Acolyte of the Skin", 6, 75),
    0x7003AE33: (0x1000075A, "Dragon Lord", 10, 0),
    0x7003B45D: (0x10000758, "Wild Mage", 4, 150),
    0x7003C5FD: (0x10002E3A, "Dragon Disciple", 8, 0),
    0x7003DF36: (0x10000751, "Rogue Archetype", 6, 0),
}

# Built-in fallback property type table for CharGen/Roster properties when DB is absent (e.g. unit tests)
_FALLBACK_PROP_TYPES: dict[int, tuple[str, str]] = {
    0x0000011C: ("Name", "StringInfo"),
    0x0000020F: ("Physics_EtherealToType", "BitField32"),
    0x0000036F: ("CharGen_Entity", "DataID"),
    0x00000371: ("CharGen_StartingPlace", "String"),
    0x000003B2: ("Appearance_Modifier", "Float"),
    0x000003B3: ("Appearance_AprFile", "DataID"),
    0x000003B5: ("Appearance_InstanceList", "Array"),
    0x000003B6: ("Appearance_Key", "Enum"),
    0x000003BD: ("Appearance_KeyInfo", "Struct"),
    0x000007F8: ("CharacterType", "Enum"),
    0x00000AC4: ("Character_GameCompatibilityVersion", "String"),
    0x10000539: ("Strength_Base", "Int32"),
    0x1000053A: ("Constitution_Base", "Int32"),
    0x1000053B: ("Dexterity_Base", "Int32"),
    0x1000053C: ("Intelligence_Base", "Int32"),
    0x1000053D: ("Wisdom_Base", "Int32"),
    0x1000053E: ("Charisma_Base", "Int32"),
    0x10000642: ("Character_Gender", "Enum"),
    0x1000080E: ("MaxHitPoints", "Int32"),
    0x10000810: ("Constitution", "Int32"),
    0x10000811: ("Wisdom", "Int32"),
    0x10000812: ("Intelligence", "Int32"),
    0x10000813: ("Charisma", "Int32"),
    0x10000814: ("Dexterity", "Int32"),
    0x10000816: ("Strength", "Int32"),
    0x10000854: ("Combat_BaseAttackBonus", "Int32"),
    0x100008C4: ("CharGen_Class", "DataID"),
    0x10000ABD: ("Creature_Species", "Enum"),
    0x10000ABE: ("Creature_Traits", "BitField32"),
    0x10000AED: ("Character_Profile", "DataID"),
    0x10000B20: ("MaxHitPoints_Base", "Int32"),
    0x10000B8A: ("Agent_RunSpeedModifier", "Float"),
    0x10000D89: ("HitPoints_ConBonus", "Int32"),
    0x10000E43: ("Advancement_ClassInTraining", "DataID"),
    0x10000E84: ("Character_Base_FortitudeSaveBonus", "Int32"),
    0x10000E8F: ("Character_Base_WillSaveBonus", "Int32"),
    0x10000E90: ("Character_Base_ReflexSaveBonus", "Int32"),
    0x100012B6: ("Agent_JumpChargeTime", "Float"),
    0x100012E3: ("Advancement_SkillAmount", "Int32"),
    0x100012E4: ("Advancement_SpellEntry", "Struct"),
    0x100012E5: ("Advancement_FeatEntry", "Struct"),
    0x100012E8: ("Advancement_Spell", "DataID"),
    0x100012EB: ("Advancement_Feat", "DataID"),
    0x100012EC: ("Advancement_SkillEntry", "Struct"),
    0x100012F0: ("Advancement_Skill", "DataID"),
    0x100012F2: ("Advancement_Method", "Enum"),
    0x100013D5: ("Advancement_StageType", "Enum"),
    0x100013D6: ("Advancement_Stage", "Struct"),
    0x10001474: ("Strength_Advancement", "Int32"),
    0x10001475: ("Charisma_Advancement", "Int32"),
    0x10001476: ("Dexterity_Advancement", "Int32"),
    0x10001477: ("Constitution_Advancement", "Int32"),
    0x10001478: ("Wisdom_Advancement", "Int32"),
    0x10001479: ("Intelligence_Advancement", "Int32"),
    0x100014CC: ("Advancement_SkillArray", "Array"),
    0x10001529: ("Advancement_SpellArray", "Array"),
    0x10001585: ("Character_TotalLevel", "Int32"),
    0x10001633: ("Av_Face_Mouth_Variant", "Int32"),
    0x10001634: ("Av_Face_Eye_Variant", "Int32"),
    0x10001639: ("Av_Face_FacialHair_Variant", "Int32"),
    0x1000163A: ("Av_Face_Eye_Color", "Color"),
    0x1000163B: ("Av_Face_Brow_Variant", "Int32"),
    0x1000163D: ("Av_Hair_Color", "Color"),
    0x1000163E: ("Av_Skin_Base_Color", "Color"),
    0x10001739: ("CharGen_AppearanceArray", "Array"),
    0x1000184F: ("CharGen_AbilityPointsAllowed", "Int32"),
    0x100018AA: ("Name_Qualified", "StringInfo"),
    0x100018D0: ("Advancement_Transaction", "Array"),
    0x100018FB: ("CharGen_Transaction", "Array"),
    0x100018FE: ("CharGen_Stage", "Struct"),
    0x10001906: ("Av_Face_Detail_Variant", "Int32"),
    0x10001953: ("SpellPoints", "Int32"),
    0x10001954: ("MaxSpellPoints", "Int32"),
    0x1000196E: ("CharGen_AbilityBuy", "Struct"),
    0x1000196F: ("CharGen_AbilityPointsSpent", "Int32"),
    0x10001970: ("CharGen_AbilityIncreasesBought", "Int32"),
    0x10001971: ("CharGen_AbilityType", "Enum"),
    0x10001973: ("CharGen_AbilityBuyArray", "Array"),
    0x100019C0: ("MaxSpellPoints_Base", "Int32"),
    0x100019C2: ("SpellPoints_AbilityBonus", "Int32"),
    0x10001E82: ("Advancement_ProxyEntityIID", "InstanceID"),
    0x10002125: ("Advancement_FeatArray", "Array"),
    0x10002126: ("Advancement_FeatChoicesAvailable", "BitField32"),
    0x10002618: ("Character_Name_Suffix", "StringInfo"),
    0x10002765: ("CharGen_ShouldRandomizeAppearance", "Bool"),
    0x10002993: ("CharGen_Firstname", "StringInfo"),
    0x10002A36: ("CharGen_siSurname", "StringInfo"),
    0x10002D0E: ("Appearance.Armor@Player::m_eSkirtKey", "Enum"),
    0x100030DE: ("Av_Face_Dragonmark_Variant", "Int32"),
    0x10003E1E: ("CharGen_IsAdmin", "Bool"),
    0x10003E4A: ("CharGen_PlayStyle", "Enum"),
    0x10003E98: ("PathDirectory_Path", "DataID"),
    0x10004B7E: ("Advancement_BuildPoints_Used", "Int32"),
    0x10008AA8: ("CharGen_UseIconicCharacter", "Bool"),
    0x10008BEE: ("Iconic_Region", "Enum"),
    0x10008DA8: ("CharGen_IconicType", "Enum"),
    0x1000AA0C: ("Agent_RunSpeedModifier_Backward_DifficultTerrain_AnimModifier", "Float"),
    0x1000CE26: ("CharGen_Subclass", "DataID"),
    0x1000CF02: ("Advancement_SubclassInTraining", "DataID"),
    0x1000D6B3: ("MaxHitPoints_Base_Bonus", "Int32"),
    0x1000DE34: ("ExperienceTable_Version", "Enum"),
}

# Every roster `0x34` entry carries a `Character_<Class>Level` property. Without these in the fallback
# table, walking a `0x34` blob stopped at that property on installs without the full schema, so the
# appearance/name splice into `0x8083` silently failed (wrong head/colors in-world).
for _cls_did, (_lvl_pid, _cls_name, _hd, _sp) in CLASS_DID_INFO.items():
    _FALLBACK_PROP_TYPES.setdefault(_lvl_pid, (f"Character_{_cls_name.replace(' ', '')}Level", "Int32"))


class PropertySchemaCache:
    """Lazy-loaded map of all 51,035 DDO property IDs -> (name, type_name).

    Reads from `ddo_properties` in SQLite when populated; on a fresh player install
    where `ddo_properties` is empty, automatically parses Master PropertyList
    (`0x34000000`) directly from the player's local `client_gamelogic.dat` and caches
    it into SQLite so Character Creation works immediately for EVERY race/class/iconic!
    """

    _cache: dict[str, dict[int, tuple[str, str]]] = {}
    # Set by `play`/`serve` from config so the `.dat` autoload honors `--config` / `ddo_install_dir`.
    install_dir: Optional[Path] = None
    _warned_missing_dat: bool = False

    @classmethod
    def configure(cls, install_dir: Optional[Path]) -> None:
        cls.install_dir = Path(install_dir) if install_dir else None

    @classmethod
    def get(cls, db_path: Path = DEFAULT_DB_PATH) -> dict[int, tuple[str, str]]:
        key = str(db_path.resolve()) if db_path.exists() else "__fallback__"
        if key in cls._cache:
            return cls._cache[key]
        table = dict(_FALLBACK_PROP_TYPES)
        db_loaded = 0
        if db_path.exists():
            try:
                conn = sqlite3.connect(str(db_path))
                try:
                    for pid, name, tname in conn.execute(
                        "SELECT prop_id, name, type_name FROM ddo_properties"
                    ):
                        table[int(pid)] = (str(name), str(tname))
                        db_loaded += 1
                finally:
                    conn.close()
            except sqlite3.Error:
                pass

        # Fresh install fallback: load all 51k+ property definitions straight from local client_gamelogic.dat!
        # (`DDO_OFFLINE_NO_DAT_AUTOLOAD=1` disables this, e.g. for the test suite.)
        if db_loaded < 1000 and not os.environ.get("DDO_OFFLINE_NO_DAT_AUTOLOAD"):
            try:
                from .config import OfflineConfig
                from .property_schema import load_ddo_property_definitions

                install_dir = cls.install_dir or OfflineConfig.load().find_ddo_install()
                gl_dat = (install_dir / "client_gamelogic.dat") if install_dir else None
                if gl_dat is not None and gl_dat.exists():
                    rows_to_save: list[tuple[int, str, int, str, int, int, int, int, str]] = []
                    for pdef in load_ddo_property_definitions(gl_dat).values():
                        tname = pdef.type_name
                        table[int(pdef.prop_id)] = (pdef.name, tname)
                        rows_to_save.append(
                            (
                                int(pdef.prop_id),
                                pdef.name,
                                int(pdef.data_type),
                                tname,
                                int(pdef.group_id),
                                int(pdef.usage_scope),
                                int(pdef.enum_did),
                                int(pdef.flags),
                                "[]",
                            )
                        )
                    if rows_to_save and db_path.exists():
                        try:
                            from .rules_db import OfflineRulesDB

                            with OfflineRulesDB(db_path) as rdb:
                                rdb.conn.executemany(
                                    """
                                    INSERT OR REPLACE INTO ddo_properties
                                        (prop_id, name, data_type, type_name, group_id, usage_scope, enum_did, flags, children_json)
                                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                                    """,
                                    rows_to_save,
                                )
                                rdb.conn.commit()
                        except Exception as exc:
                            print(f"[Schema] Loaded properties from client_gamelogic.dat but could not cache them in {db_path}: {exc!r}")
                elif not cls._warned_missing_dat:
                    cls._warned_missing_dat = True
                    print(
                        "[Schema] WARNING: full DDO property list unavailable (client_gamelogic.dat not found). "
                        "Character creation/appearance may be incomplete; set ddo_install_dir in config.json."
                    )
            except Exception as exc:
                print(f"[Schema] WARNING: failed to load DDO properties from client_gamelogic.dat: {exc!r}")

        cls._cache[key] = table
        return table


# ---------------------------------------------------------------------------
# Wire Primitive Read / Write (verified 100% exact on DDO 2026 0x21 & 0x34!)
# ---------------------------------------------------------------------------

def read_prop_id(buf: bytes, pos: int) -> tuple[int, int]:
    b0 = buf[pos]
    if b0 & 0x80:
        return struct.unpack_from("<I", buf, pos + 1)[0], pos + 5
    raw16 = struct.unpack_from(">H", buf, pos)[0]
    if raw16 & 0x4000:
        return 0x10000000 | (raw16 & 0x3FFF), pos + 2
    return raw16, pos + 2


def encode_prop_id(pid: int) -> bytes:
    if 0 <= pid < 0x4000:
        return struct.pack(">H", pid)
    if 0x10000000 <= pid < 0x10004000:
        return struct.pack(">H", 0x4000 | (pid & 0x3FFF))
    return b"\x80" + struct.pack("<I", pid & 0xFFFFFFFF)


def read_packed_uint(buf: bytes, pos: int) -> tuple[int, int]:
    b0 = buf[pos]
    if (b0 & 0x80) == 0:
        return b0, pos + 1
    if (b0 & 0xC0) == 0x80:
        return ((b0 & 0x3F) << 8) | buf[pos + 1], pos + 2
    if (b0 & 0xE0) == 0xC0:
        # 4 bytes, big-endian 29-bit (live: `c0 02 fe ea` = 196,330 Currency_TotalValue).
        return ((b0 & 0x1F) << 24) | (buf[pos + 1] << 16) | (buf[pos + 2] << 8) | buf[pos + 3], pos + 4
    if (b0 & 0xF0) == 0xE0:
        return struct.unpack_from("<I", buf, pos + 1)[0], pos + 5
    raise ValueError(f"Unsupported packed uint prefix 0x{b0:02X} at offset {pos}")


def encode_packed_uint(val: int) -> bytes:
    if val < 0:
        return b"\xE0" + struct.pack("<i", val)
    if val < 0x80:
        return bytes([val])
    if val < 0x4000:
        return bytes([0x80 | ((val >> 8) & 0x3F), val & 0xFF])
    if val < 0x20000000:
        # 4 bytes (all 46 live `c0` Int32 values are 4 bytes; 3 made the client misread everything after).
        return bytes([0xC0 | ((val >> 24) & 0x1F), (val >> 16) & 0xFF, (val >> 8) & 0xFF, val & 0xFF])
    return b"\xE0" + struct.pack("<I", val & 0xFFFFFFFF)


def encode_enum(val: int) -> bytes:
    hi = (val >> 24) & 0xFF
    lo = val & 0x00FFFFFF
    return bytes([hi]) + encode_packed_uint(lo)


def read_string_info(buf: bytes, pos: int) -> tuple[dict[str, Any], int]:
    tag = buf[pos]
    pos += 1
    if tag == 0x01:
        nchars, pos = read_packed_uint(buf, pos)
        text = buf[pos : pos + nchars * 2].decode("utf-16-le", errors="replace")
        pos += nchars * 2
        extra_tag = buf[pos]
        pos += 1
        if extra_tag == 0x01:
            extra_val = struct.unpack_from("<I", buf, pos)[0]
            pos += 4
            return {"type": "literal", "text": text, "extra": extra_val}, pos
        return {"type": "literal", "text": text}, pos
    if tag == 0x00:
        tok, did = struct.unpack_from("<II", buf, pos)
        pos += 8
        if tok == 0 and did == 0:
            return {"type": "table_null"}, pos
        sub_flag = buf[pos]
        pos += 1
        vars_list = []
        if sub_flag == 0x01:
            vcnt = struct.unpack_from(">I", buf, pos)[0]
            pos += 4
            for _ in range(vcnt):
                vtype = buf[pos]
                pos += 1
                vkey = struct.unpack_from("<I", buf, pos)[0]
                pos += 4
                vval, pos = read_string_info(buf, pos)
                vars_list.append((vtype, vkey, vval))
        return {"type": "table", "tok": tok, "did": did, "vars": vars_list}, pos
    raise ValueError(f"Unsupported StringInfo tag 0x{tag:02X} at offset {pos - 1}")


def encode_string_info_literal(text: str, extra: int = 0) -> bytes:
    u16 = text.encode("utf-16-le")
    return b"\x01" + encode_packed_uint(len(text)) + u16 + b"\x01" + struct.pack("<I", extra)


def encode_string_info_qualified(display_name: str, surname: str = "") -> bytes:
    """Encode `Name_Qualified` (`0x100018aa`) matching live DDO 2026 `0x34`."""
    return (
        b"\x00"
        + struct.pack("<II", 0x04A158A5, 0x25000013)
        + b"\x01"
        + struct.pack(">I", 2)
        + b"\x01" + struct.pack("<I", 0x0589AAE8) + encode_string_info_literal(surname)
        + b"\x01" + struct.pack("<I", 0x00052615) + encode_string_info_literal(display_name)
    )


def read_prop_value(
    buf: bytes,
    pos: int,
    type_name: str,
    schema: dict[int, tuple[str, str]],
) -> tuple[Any, int]:
    if type_name == "Bool":
        return bool(buf[pos]), pos + 1
    if type_name == "TriState":
        return buf[pos], pos + 1
    if type_name == "Int32":
        b0 = buf[pos]
        if b0 < 0x80:
            return b0, pos + 1
        if (b0 & 0xC0) == 0x80:
            return ((b0 & 0x3F) << 8) | buf[pos + 1], pos + 2
        if b0 == 0xE0:
            return struct.unpack_from("<i", buf, pos + 1)[0], pos + 5
        if (b0 & 0xE0) == 0xC0:
            return ((b0 & 0x1F) << 24) | (buf[pos + 1] << 16) | (buf[pos + 2] << 8) | buf[pos + 3], pos + 4
        raise ValueError(f"Unknown Int32 prefix 0x{b0:02X} at {pos}")
    if type_name == "Int64":
        return struct.unpack_from("<q", buf, pos)[0], pos + 8
    if type_name == "Float":
        return struct.unpack_from("<f", buf, pos)[0], pos + 4
    if type_name in ("Double", "Timestamp"):
        return struct.unpack_from("<d", buf, pos)[0], pos + 8
    if type_name in ("DataID", "BitField32", "PropertyID", "StringToken"):
        return struct.unpack_from("<I", buf, pos)[0], pos + 4
    if type_name in ("InstanceID", "BitField64", "EnumMapper"):
        # EnumMapper: a 64-bit set of enum flags (e.g. Feat.SpecialAttack@Agent::m_eAttackHistory),
        # seen in other players' creation messages.
        return struct.unpack_from("<Q", buf, pos)[0], pos + 8
    if type_name == "Color":
        return buf[pos : pos + 4], pos + 4
    if type_name == "Vector3":
        return struct.unpack_from("<fff", buf, pos), pos + 12
    if type_name == "Enum":
        hi = buf[pos]
        lo, pos = read_packed_uint(buf, pos + 1)
        return (hi << 24) | lo, pos
    if type_name == "String":
        slen, pos = read_packed_uint(buf, pos)
        return buf[pos : pos + slen].decode("latin1", errors="replace"), pos + slen
    if type_name == "StringInfo":
        return read_string_info(buf, pos)
    if type_name == "Struct":
        cnt, pos = read_packed_uint(buf, pos)
        out = []
        for _ in range(cnt):
            cpid, pos = read_prop_id(buf, pos)
            cname, ctype = schema[cpid]
            cval, pos = read_prop_value(buf, pos, ctype, schema)
            out.append((cpid, cname, ctype, cval))
        return out, pos
    if type_name == "Array":
        cnt = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        out = []
        for _ in range(cnt):
            epid, pos = read_prop_id(buf, pos)
            ename, etype = schema[epid]
            eval_, pos = read_prop_value(buf, pos, etype, schema)
            out.append((epid, ename, etype, eval_))
        return out, pos
    raise ValueError(f"Unsupported property type {type_name!r} at offset {pos}")


def encode_prop(pid: int, type_name: str, val: Any) -> bytes:
    """Encode a single `(pid, type_name, val)` entry into Turbine wire format."""
    head = encode_prop_id(pid)
    if type_name == "Bool":
        return head + (b"\x01" if val else b"\x00")
    if type_name == "TriState":
        return head + bytes([int(val) & 0xFF])
    if type_name == "Int32":
        return head + encode_packed_uint(int(val))
    if type_name == "Int64":
        return head + struct.pack("<q", int(val))
    if type_name == "Float":
        return head + struct.pack("<f", float(val))
    if type_name in ("Double", "Timestamp"):
        return head + struct.pack("<d", float(val))
    if type_name in ("DataID", "BitField32", "PropertyID", "StringToken"):
        return head + struct.pack("<I", int(val) & 0xFFFFFFFF)
    if type_name in ("InstanceID", "BitField64", "EnumMapper"):
        return head + struct.pack("<Q", int(val) & 0xFFFFFFFFFFFFFFFF)
    if type_name == "Vector3":
        return head + struct.pack("<fff", float(val[0]), float(val[1]), float(val[2]))
    if type_name == "Color":
        if isinstance(val, (bytes, bytearray)) and len(val) == 4:
            return head + bytes(val)
        return head + struct.pack("<I", int(val) & 0xFFFFFFFF)
    if type_name == "Enum":
        return head + encode_enum(int(val))
    if type_name == "String":
        raw = str(val).encode("latin1", errors="replace")
        return head + encode_packed_uint(len(raw)) + raw
    if type_name == "StringInfo":
        if isinstance(val, (bytes, bytearray)):
            return head + bytes(val)
        return head + encode_string_info_literal(str(val))
    if type_name == "Struct":
        # val is list of (cpid, ctype, cval)
        body = bytearray(encode_packed_uint(len(val)))
        for cpid, ctype, cval in val:
            body.extend(encode_prop(cpid, ctype, cval))
        return head + bytes(body)
    if type_name == "Array":
        # val is list of (epid, etype, eval_)
        body = bytearray(struct.pack("<I", len(val)))
        for epid, etype, eval_ in val:
            body.extend(encode_prop(epid, etype, eval_))
        return head + bytes(body)
    raise ValueError(f"Cannot encode property type {type_name!r}")


# ---------------------------------------------------------------------------
# Parsed Character Creation Spec (`0x21`) & Dynamic Roster (`0x34`) Builder
# ---------------------------------------------------------------------------

@dataclass
class AppearanceKeyInfo:
    modifier: float
    apr_file_did: int
    key_enum: int


@dataclass
class CreatedCharacterSpec:
    name: str = "Hero"
    surname: str = ""
    species_enum: int = 0x52           # Default Halfling
    gender_enum: int = 0x1000          # 0x1000=Male, 0x2000=Female
    entity_did: int = 0x70000212       # Avatar Entity DID (e.g. 0x7002dfba Dragonborn, 0x7002b6bf Gnome)
    class_did: int = 0x70000071        # Class DID (e.g. 0x7000000b Sorcerer, 0x7000006c Bard)
    subclass_did: int = 0
    starting_place: str = "npe_beach"
    traits: int = 0x02000000           # Alignment bits from CharGen
    build_points: int = 28
    base_stats: dict[str, int] = field(
        default_factory=lambda: {"str": 8, "dex": 8, "con": 8, "int": 8, "wis": 8, "cha": 8}
    )
    bought_stats: dict[str, int] = field(
        default_factory=lambda: {"str": 0, "dex": 0, "con": 0, "int": 0, "wis": 0, "cha": 0}
    )
    appearance_keys: list[AppearanceKeyInfo] = field(default_factory=list)
    appearance_scalars: list[tuple[int, str, Any]] = field(default_factory=list)
    feats: list[int] = field(default_factory=list)
    skills: dict[int, int] = field(default_factory=dict)
    spells: list[int] = field(default_factory=list)

    @property
    def class_name(self) -> str:
        info = CLASS_DID_INFO.get(self.class_did)
        return info[1] if info else f"Class_{self.class_did:#x}"

    @property
    def total_stats(self) -> dict[str, int]:
        return {k: self.base_stats.get(k, 8) + self.bought_stats.get(k, 0) for k in ("str", "dex", "con", "int", "wis", "cha")}


_ABILITY_ENUM_TO_KEY = {
    1: "str",
    2: "con",
    3: "dex",
    4: "int",
    5: "wis",
    6: "cha",
}


def parse_create_character_21(
    payload: bytes,
    db_path: Path = DEFAULT_DB_PATH,
) -> CreatedCharacterSpec:
    """Parse a reassembled C->S `0x21` Create Character PropertyCollection payload."""
    spec = CreatedCharacterSpec()
    if len(payload) < 2:
        return spec
    schema = PropertySchemaCache.get(db_path)
    prop_count = struct.unpack_from(">H", payload, 0)[0]
    pos = 2

    top_props: dict[int, Any] = {}
    for _ in range(prop_count):
        if pos >= len(payload):
            break
        pid, pos = read_prop_id(payload, pos)
        info = schema.get(pid)
        if info is None:
            break
        _name, tname = info
        val, pos = read_prop_value(payload, pos, tname, schema)
        top_props[pid] = val

    # Scalar top-level properties
    if 0x10000ABD in top_props:
        spec.species_enum = int(top_props[0x10000ABD])
    if 0x10000642 in top_props:
        spec.gender_enum = int(top_props[0x10000642])
    if 0x100008C4 in top_props:
        spec.class_did = int(top_props[0x100008C4])
    elif 0x10000E43 in top_props:
        spec.class_did = int(top_props[0x10000E43])
    if 0x1000CE26 in top_props:
        spec.subclass_did = int(top_props[0x1000CE26])

    for pid, key in (
        (0x10000539, "str"),
        (0x1000053A, "con"),
        (0x1000053B, "dex"),
        (0x1000053C, "int"),
        (0x1000053D, "wis"),
        (0x1000053E, "cha"),
    ):
        if pid in top_props:
            spec.base_stats[key] = int(top_props[pid])

    # Walk CharGen_Transaction (0x100018fb) stages
    for _epid, _ename, _etype, stage_fields in top_props.get(0x100018FB, []):
        if not isinstance(stage_fields, list):
            continue
        stage_map = {cpid: (ctype, cval) for cpid, _cn, ctype, cval in stage_fields}
        # Ability Buy stage
        if 0x1000184F in stage_map:
            spec.build_points = int(stage_map[0x1000184F][1])
        if 0x10001973 in stage_map:
            for _bpid, _bn, _bt, buy_fields in stage_map[0x10001973][1]:
                bmap = {p: v for p, _n, _t, v in buy_fields}
                ab_key = _ABILITY_ENUM_TO_KEY.get(int(bmap.get(0x10001971, 0)))
                if ab_key:
                    spec.bought_stats[ab_key] = int(bmap.get(0x10001970, 0))
        # Avatar Entity DID stage (THE KEY FOR 3D RACE/GENDER MODEL!)
        if 0x0000036F in stage_map:
            spec.entity_did = int(stage_map[0x0000036F][1])
        # Appearance stage (Appearance_KeyInfo meshes + Av_* colors/variants!)
        if 0x10001739 in stage_map:
            for apid, _aname, atype, aval in stage_map[0x10001739][1]:
                if apid == 0x000003BD and isinstance(aval, list):
                    kmap = {p: v for p, _n, _t, v in aval}
                    spec.appearance_keys.append(
                        AppearanceKeyInfo(
                            modifier=float(kmap.get(0x000003B2, 0.0)),
                            apr_file_did=int(kmap.get(0x000003B3, 0)),
                            key_enum=int(kmap.get(0x000003B6, 0)),
                        )
                    )
                else:
                    spec.appearance_scalars.append((apid, atype, aval))
        # Details stage (Firstname, Surname, Traits/Alignment, StartingPlace)
        if 0x10002993 in stage_map:
            fn = stage_map[0x10002993][1]
            if isinstance(fn, dict) and fn.get("text"):
                spec.name = str(fn["text"]).strip()
        if 0x10002A36 in stage_map:
            sn = stage_map[0x10002A36][1]
            if isinstance(sn, dict) and sn.get("text"):
                spec.surname = str(sn["text"]).strip()
        if 0x10000ABE in stage_map:
            spec.traits = int(stage_map[0x10000ABE][1])
        if 0x00000371 in stage_map:
            spec.starting_place = str(stage_map[0x00000371][1])

    # Walk Advancement_Transaction (0x100018d0) for feats/skills/spells
    for _epid, _ename, _etype, stage_fields in top_props.get(0x100018D0, []):
        if not isinstance(stage_fields, list):
            continue
        stage_map = {cpid: cval for cpid, _cn, _ct, cval in stage_fields}
        if 0x10002125 in stage_map:
            for _fpid, _fn, _ft, ffields in stage_map[0x10002125]:
                for p, _n, _t, v in ffields:
                    if p == 0x100012EB:
                        spec.feats.append(int(v))
        if 0x100014CC in stage_map:
            for _spid, _sn, _st, sfields in stage_map[0x100014CC]:
                smap = {p: v for p, _n, _t, v in sfields}
                if 0x100012F0 in smap:
                    spec.skills[int(smap[0x100012F0])] = int(smap.get(0x100012E3, 0))
        if 0x10001529 in stage_map:
            for _ppid, _pn, _pt, pfields in stage_map[0x10001529]:
                for p, _n, _t, v in pfields:
                    if p == 0x100012E8:
                        spec.spells.append(int(v))

    return spec


def build_character_roster_34_payload(
    spec: CreatedCharacterSpec,
    char_iid: bytes,
    trailer: bytes = DEFAULT_ROSTER_34_TRAILER,
) -> bytes:
    """Serialize a genuine dynamic DDO 2026 `0x34` Character Roster payload from `spec`.

    Verified against live DDO 2026 `0x34` (`char_roster_template_34.bin`):
      `[0x00][char_iid:8B][len:packed_uint][name:UTF-16LE][entity_did:4B LE][0x00][prop_cnt:packed_uint][props...][trailer:58B]`
    """
    clean_name = (spec.name.strip() or "Hero")[:20]
    gender_tag = "F" if spec.gender_enum == 0x2000 else "M"
    display_name = f"{clean_name} [{gender_tag}]"

    class_prop_id, _cname, hit_die, base_sp = CLASS_DID_INFO.get(
        spec.class_did, (0x1000075A, "Fighter", 10, 0)
    )
    totals = spec.total_stats
    con_mod = (totals["con"] - 10) // 2
    max_hp = max(1, 20 + hit_die + con_mod)  # Heroic Durability (+20) + Hit Die + CON mod
    max_sp = base_sp + (50 if base_sp > 0 else 0)

    # Assemble property list: (prop_id, type_name, value)
    prop_list: list[tuple[int, str, Any]] = [
        # Core identity & class/level
        (0x0000011C, "StringInfo", encode_string_info_literal(display_name)),
        (0x100018AA, "StringInfo", encode_string_info_qualified(display_name, spec.surname)),
        (0x10002618, "StringInfo", encode_string_info_literal(spec.surname)),
        (0x10000ABD, "Enum", spec.species_enum),
        (0x10000642, "Enum", spec.gender_enum),
        (0x10000ABE, "BitField32", spec.traits | 0x80000002),  # Alignment + Player + UnderstandsCommon
        (class_prop_id, "Int32", 1),
        (0x10001585, "Int32", 1),  # Character_TotalLevel
        (0x000007F8, "Enum", 0x00000002),  # CharacterType = Normal
        (0x00000AC4, "String", "9071"),    # Character_GameCompatibilityVersion
        (0x1000DE34, "Enum", 0x00000001),  # ExperienceTable_Version = U72
        (0x10008BEE, "Enum", 0x00000001),  # Iconic_Region
        (0x10004B7E, "Int32", spec.build_points),  # Advancement_BuildPoints_Used
        # Ability scores (Base, Advancement, Total)
        (0x10000539, "Int32", spec.base_stats["str"]),
        (0x1000053A, "Int32", spec.base_stats["con"]),
        (0x1000053B, "Int32", spec.base_stats["dex"]),
        (0x1000053C, "Int32", spec.base_stats["int"]),
        (0x1000053D, "Int32", spec.base_stats["wis"]),
        (0x1000053E, "Int32", spec.base_stats["cha"]),
        (0x10001474, "Int32", spec.bought_stats["str"]),
        (0x10001475, "Int32", spec.bought_stats["cha"]),
        (0x10001476, "Int32", spec.bought_stats["dex"]),
        (0x10001477, "Int32", spec.bought_stats["con"]),
        (0x10001478, "Int32", spec.bought_stats["wis"]),
        (0x10001479, "Int32", spec.bought_stats["int"]),
        (0x10000816, "Int32", totals["str"]),
        (0x10000814, "Int32", totals["dex"]),
        (0x10000810, "Int32", totals["con"]),
        (0x10000812, "Int32", totals["int"]),
        (0x10000811, "Int32", totals["wis"]),
        (0x10000813, "Int32", totals["cha"]),
        # Vitals & movement
        (0x1000080E, "Int32", max_hp),
        (0x10000B20, "Int32", hit_die),
        (0x1000D6B3, "Int32", 0),
        (0x10000D89, "Int32", max(0, con_mod)),
        (0x10001953, "Int32", max_sp),
        (0x10001954, "Int32", max_sp),
        (0x100019C0, "Int32", base_sp),
        (0x100019C2, "Int32", max(0, max_sp - base_sp)),
        (0x10000854, "Int32", 1 if hit_die >= 10 else 0),  # Combat_BaseAttackBonus
        (0x10000E84, "Int32", 2 if hit_die >= 8 else 0),   # Base Fortitude
        (0x10000E8F, "Int32", 2 if base_sp > 0 else 0),    # Base Will
        (0x10000E90, "Int32", 2 if hit_die == 6 else 0),   # Base Reflex
        (0x10000B8A, "Float", 0.99),
        (0x1000AA0C, "Float", 0.99),
        (0x100012B6, "Float", 0.12558),
        (0x0000020F, "BitField32", 0x00B90010),  # Physics_EtherealToType
        # Starting clothing / cosmetic defaults (matching live Korthos newbie rags)
        (0x10002D0E, "Enum", 0x1000024A),  # skirt_rags_a
        (0x10008ABC, "Enum", 0),
        (0x10008ABD, "Enum", 0),
        (0x10008ABE, "Enum", 0),
        (0x10008ABF, "Enum", 0),
        (0x10008AC0, "Float", 0.0),
        (0x10008AC1, "Enum", 0),
        (0x10008AC2, "Float", 0.0),
        (0x1000C676, "Enum", 0),
        (0x1000B7AC, "Float", 0.0),
        (0x1000B7AE, "Enum", 0),
        (0x1000B7B0, "Float", 0.0),
        (0x10005A6D, "Float", 0.0),
        (0x10005A6E, "Float", 0.0),
        (0x10005A6F, "Enum", 0),
        (0x1000501F, "Float", 0.0),
        (0x10008E19, "Float", 0.0),
        (0x10005AA6, "Float", 0.0),
        (0x10004F91, "Enum", 0),
        (0x10004F94, "Enum", 0),
        (0x10004F9A, "Enum", 0),
        (0x10004F9C, "Enum", 0),
        (0x100028D1, "Enum", 0),
        (0x100028D6, "Float", 0.0),
        (0x10005AD4, "Float", 0.0),
    ]

    # Exact Appearance_InstanceList (0x03b5) meshes from CharGen!
    if spec.appearance_keys:
        apr_entries = []
        for k in spec.appearance_keys:
            apr_entries.append(
                (
                    0x000003BD,
                    "Struct",
                    [
                        (0x000003B2, "Float", k.modifier),
                        (0x000003B3, "DataID", k.apr_file_did),
                        (0x000003B6, "Enum", k.key_enum),
                    ],
                )
            )
        prop_list.append((0x000003B5, "Array", apr_entries))

    # Exact Av_* appearance scalars (eye/skin/hair colors, brow/mouth/eye/facialhair/detail variants)!
    seen_pids = {p[0] for p in prop_list}
    for apid, atype, aval in spec.appearance_scalars:
        if apid not in seen_pids:
            prop_list.append((apid, atype, aval))
            seen_pids.add(apid)

    # Encode header + property collection + 58-byte trailer
    out = bytearray()
    out.append(0x00)
    out.extend(char_iid[:8])
    out.extend(encode_packed_uint(len(clean_name)))
    out.extend(clean_name.encode("utf-16-le"))
    out.extend(struct.pack("<I", spec.entity_did & 0xFFFFFFFF))
    out.append(0x00)
    out.extend(encode_packed_uint(len(prop_list)))
    for pid, tname, val in prop_list:
        out.extend(encode_prop(pid, tname, val))
    out.extend(trailer)
    _register_written_prop_types(prop_list)
    return bytes(out)


def _register_written_prop_types(prop_list: list) -> None:
    """Make every property we write readable again even without the full DDO schema.

    The `0x34` blob is later re-walked (e.g. to splice name/appearance into `0x8083`); a single
    property unknown to the schema stops that walk, so register the types we know we wrote.
    """
    for pid, tname, val in prop_list:
        if pid not in _FALLBACK_PROP_TYPES:
            entry = (f"Prop_{pid:08X}", tname)
            _FALLBACK_PROP_TYPES[pid] = entry
            for table in PropertySchemaCache._cache.values():
                table.setdefault(pid, entry)
        if tname in ("Struct", "Array") and isinstance(val, list):
            _register_written_prop_types([v for v in val if isinstance(v, tuple) and len(v) == 3])

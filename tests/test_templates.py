from ddo_offline import templates
from ddo_offline.templates import dice_average, dice_max, monster_stats, template_record

SAHUAGIN = {
    "WeenieType": 65615, "Name": {"text": "Sahuagin Warrior[m]"}, "HitDice": "1D10+20",
    "Character_ChallengeRating": 1.0, "Character_TotalLevel": 1, "Strength_Base": 12,
    "Dexterity_Base": 12, "Constitution_Base": 12, "Combat_InnateArmorBonus": -5,
    "Combat_BaseAttackBonus": -4, "Character_Base_FortitudeSaveBonus": 0, "NPC_AttackPlayers": True,
    "Combat_InnateAttack_Array": [{"DamageValue": "1d3"}],
}


def test_dice():
    assert dice_average("1D10+20") == 25.5
    assert dice_average("2d6") == 7.0
    assert dice_average("0.5") == 0.5 and dice_average("50") == 50.0
    assert dice_average("lots") is None and dice_average(None) is None
    assert dice_max("1d3") == 3 and dice_max("2d2-2") == 2


def test_monster_stats_from_template():
    m = monster_stats(SAHUAGIN)
    assert m.name == "Sahuagin Warrior" and m.hostile and m.level == 1
    assert m.max_hp == 26 and m.challenge == 1.0
    assert m.ac >= 8 and m.attack_bonus >= 0 and m.damage_max >= 3


def test_friendly_npc_and_non_creatures():
    npc = dict(SAHUAGIN, WeenieType=79, NPC_AttackPlayers=False, Name={"text": "Trilliya[mn]"})
    assert monster_stats(npc).hostile is False
    crate = {"WeenieType": 1245313, "HitDice": "10", "Name": "Crate"}
    assert monster_stats(crate) is None


def test_lookup_without_install_is_none():
    templates.configure(None)
    assert templates.monster_for(0x7000B894) is None
    assert template_record(0x7000B894) == 0x7900B894


def test_weenie_reader_struct_enummapper_propref_and_string_variables():
    import struct

    from ddo_offline.property_schema import PropertyDefinition
    from ddo_offline.weenie_reader import parse_weenie_properties

    defs = {
        1: PropertyDefinition(1, "Effect_Entry", 17),
        2: PropertyDefinition(2, "Effect", 9),
        3: PropertyDefinition(3, "DamageFlags", 15),
        4: PropertyDefinition(4, "Rule_LHS", 19),
        5: PropertyDefinition(5, "Name_Qualified", 7),
        6: PropertyDefinition(6, "Level", 2),
    }
    pair = lambda pid: struct.pack("<II", pid, pid)  # noqa: E731
    body = pair(1) + b"\x00\x01" + pair(2) + struct.pack("<I", 0x700068A7)  # struct: version, count, fields
    body += pair(3) + struct.pack("<Q", 4)  # 8 bytes
    body += pair(4) + struct.pack("<I", 6)  # names property 6
    nested = b"\x00" + struct.pack("<II", 0x05E535B5, 0x250013B0) + b"\x00\x01\x00"
    body += pair(5) + b"\x00" + struct.pack("<II", 0x08EEEFEB, 0x25000013) + b"\x00\x01\x02"
    body += struct.pack("<IHHI", 0x066675B5, 1, 1, 0x066675B5) + nested
    body += struct.pack("<IHHI", 0x09638BF9, 4, 4, 0x09638BF9) + struct.pack("<q", 100)
    body += pair(6) + struct.pack("<i", 7)
    data = struct.pack("<I", 0x79000001) + b"\x01" + bytes([5]) + body
    r = parse_weenie_properties(data, defs)
    assert r["decoded_properties"] == 5 and r["bytes_consumed"] == len(data)
    p = r["properties"]
    assert p["Effect_Entry"] == {"Effect": "0x700068A7"}
    assert p["DamageFlags"] == "0x0000000000000004"
    assert p["Rule_LHS"] == "Level"
    assert p["Name_Qualified"]["variables"]["0x09638BF9"] == 100
    assert p["Level"] == 7

"""Live 3D DDO World Combat, Spellcasting, Property Deltas & Chat Broadcast Engine.

Implements checksum-verified Turbine v2 S->C world packets for:
  - Player self property deltas (`04 40 ... 5f`): HitPoints, MaxHitPoints, SpellPoints,
    MaxSpellPoints, Ability scores (STR/DEX/CON/INT/WIS/CHA), and CL_IsPlayerInCombat.
  - Entity/Monster property deltas (`04 00 ... 5f`): HitPoints_Shared (live 3D HP bar),
    Death_LifeState (live capture: player `4`=Alive, `2`=Dying, `3`=Dead; monsters get `3` then `2` on death), and NPC_Enemy aggro target.
  - Server Chat / Combat Log broadcasts (`02 40 ... 80 bd ... 00 91 00 a5 83`, matching `#03006`).
  - Live d20 melee/ranged attacks, spell/feat casts (`0x8AE1`), monster counter-attacks,
    mob death, XP/gold awards, and `!rest`/`!stats`/`!zones` commands.
"""

from __future__ import annotations

import gzip
import json
import math
import random
import re
import sqlite3
import struct
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .action_script import (
    ActionPlayer,
    COMBAT_STYLE_1HAND,
    COMBAT_STYLE_2H_SWORD,
    COMBAT_STYLE_AXE,
    COMBAT_STYLE_BOW,
    COMBAT_STYLE_CROSSBOW,
    COMBAT_STYLE_DUAL,
    COMBAT_STYLE_DUAL_CROSSBOW,
    COMBAT_STYLE_KNIFE,
    COMBAT_STYLE_POLEARM,
    COMBAT_STYLE_PUNCH,
    COMBAT_STYLE_REPEATING_CROSSBOW,
    COMBAT_STYLE_SHIELD,
    COMBAT_STYLE_STAFF,
    COMBAT_STYLE_THROWN,
    COMBAT_STYLE_UNARMED,
)
from .water import (
    BREATH_SECONDS, CLIMB_SPEED, GROTTO_DRY_LADDER, SWIM_FORWARD_SPEED, ZONE_WATER_VOLUMES, Ladder, WaterVolume,
)
from .ddo_world_flow import build_entity_move_53, catalog_zone_slug, inspect_zone_stream_state, is_shipwreck_shore_slug, pack_world_packet
from .turbine_protocol import ACTION_DATA, TurbineSession, turbine_server_time
from .character_service import HEROIC_XP_TABLE
from . import monster_ai, rules
from .wire_properties import (
    CLASS_DID_INFO,
    encode_packed_uint,
    encode_prop_id,
)

DEFAULT_DATA_DIR = Path(__file__).resolve().parent.parent / "data"
from .config import default_db_path  # noqa: E402

DEFAULT_DB_PATH = default_db_path()

# Verified DDO 2026 Property IDs (from `ddo_properties` & live `#08755`/`#08760`/`0x8084`)
PROP_HIT_POINTS = 0x1000080D         # 48 0d (Player current HP)
PROP_MAX_HIT_POINTS = 0x1000080E     # 48 0e (Player max HP)
PROP_HIT_POINTS_SHARED = 0x100050A9  # 80 a9 50 00 10 (Monster/Entity 3D HP bar)
PROP_SPELL_POINTS = 0x10001953       # 59 53 (Player current SP)
PROP_MAX_SPELL_POINTS = 0x10001954   # 59 54 (Player max SP)
PROP_DEATH_LIFE_STATE = 0x10000E0C   # 4e 0c (live: 4=Alive, 2=Dying, 3=Dead; also mirrored in physics trailer byte 10)
PROP_NPC_ENEMY = 0x100007FF          # 47 ff (InstanceID: current aggro target)
PROP_IN_COMBAT = 0x1000D42A          # 80 2a d4 00 10 (Bool)
PROP_IN_COMBAT_MODE = 0x10000639     # CL_InCombatMode (Bool) - set by the beach wake-up script
PROP_NOT_DETECTABLE = 0x000002D7     # Physics_NotDetectable (Bool) - set during the intro
PROP_BEING_STEALTHY = 0x100090F4     # Being_Stealthy (Bool) - verified in 2026-12-06 capture & 0x34000000
PROP_MOVEMENT_SNEAK = 0x10000E22     # Movement_Sneak (Bool)
PROP_STEALTH_LEVEL = 0x100023E9      # Stealth@Player.m_currentStealthLevel (Float32: 1.0 ON / 0.0 OFF)
PROP_MOVEMENT_SPEED_MULT = 0x000002A2  # Movement_SpeedMultiplier (Float32: 0.99 sneak / 1.09 normal)
PROP_MOVEMENT_ACCEL_MULT = 0x000002A3  # Movement_AccelerationMultiplier (Float32)
PROP_AGENT_RUN_SPEED_MOD = 0x10000B8A  # Agent_RunSpeedModifier (Float32)
PROP_ACTION_TOGGLED = 0x10001EEF     # Action@Player.m_nActionToggled (UInt8 on 02 40 .. 5e)
PROP_FEAT_DEFENSIVE_FIGHTING_ACTIVE = 0x100020F6  # 02 40 .. 5e Bool
PROP_FEAT_DEFENSIVE_STANCE_ACTIVE = 0x100074EA    # 02 40 .. 5e Bool
PROP_EFFECT_AC_ADJUSTMENT = 0x10006DFC            # 02 40 .. 5e Float32 (0.05 ON / 0.0 OFF)
PROP_FEAT_TWO_HANDED_FIGHTING = 0x1000A138        # Feat_IsTwoHandedFighting (Bool)
PROP_CHARACTER_CLASS = 0x100006E1                 # Character_Class (DataID)
PROP_PRIMARY_CLASS_CACHE = 0x10003F88             # Character_PrimaryClass_Cache (DataID on 02 40 .. 5e)

# Recorded classes whose level property may appear in starter zone streams and must be cleared for other classes.
_RECORDED_CLASS_LEVEL_PIDS = (0x10000751, 0x10000758, 0x10002E3A, 0x1000075A)

# Exact `CombatStyle_*` Boolean property IDs paired with `CL_CombatStyle` enum values (`0x2300013F`).
COMBAT_STYLE_BOOL_PROP: dict[int, int] = {
    0x01: 0x10008CFE,  # CombatStyle_1hand
    0x02: 0x10008CF4,  # CombatStyle_TwoHandedSword
    0x03: 0x10008CF3,  # CombatStyle_Axe
    0x04: 0x10008D02,  # CombatStyle_Bow
    0x05: 0x10008CF8,  # CombatStyle_Crossbow
    0x06: 0x10008D01,  # CombatStyle_Dual
    0x07: 0x10008CF2,  # CombatStyle_Knife
    0x08: 0x10008CF7,  # CombatStyle_Magic
    0x09: 0x10008CFB,  # CombatStyle_Staff
    0x0A: 0x10008CFD,  # CombatStyle_Shield
    0x0B: 0x10008CFC,  # CombatStyle_Thrown
    0x0C: 0x10008D00,  # CombatStyle_Unarmed
    0x0F: 0x10008CF9,  # CombatStyle_RepeatingCrossbow
    0x14: 0x1000AA25,  # CombatStyle_PunchWeapon
    0x17: 0x1000C00B,  # CombatStyle_DualCrossbow
}

# Universal 54-weapon-type table from `Combat_WeaponType` (0x2300000D):
# weapon_type -> (CL_HandRight enum 0x23000083, CL_CombatStyle enum 0x2300013F, two_handed, finesse)
_WEAPON_TYPE_STYLE: dict[int, tuple[int, int, bool, bool]] = {
    0: (2, COMBAT_STYLE_1HAND, False, False),       # Undef
    1: (2, COMBAT_STYLE_1HAND, False, True),        # Rapier
    2: (2, COMBAT_STYLE_1HAND, False, False),       # Longsword
    3: (5, COMBAT_STYLE_BOW, True, False),          # Shortbow
    4: (5, COMBAT_STYLE_BOW, True, False),          # Longbow
    6: (13, COMBAT_STYLE_KNIFE, False, True),       # Dagger
    7: (2, COMBAT_STYLE_1HAND, False, False),       # Scimitar
    8: (8, COMBAT_STYLE_REPEATING_CROSSBOW, True, False),   # RepeatingLightCrossbow
    9: (12, COMBAT_STYLE_THROWN, False, False),     # Shuriken
    11: (14, COMBAT_STYLE_2H_SWORD, True, False),   # Greatsword
    12: (12, COMBAT_STYLE_THROWN, False, False),    # Javelin
    13: (2, COMBAT_STYLE_1HAND, False, False),      # Bastardsword
    14: (2, COMBAT_STYLE_1HAND, False, True),       # Shortsword
    16: (8, COMBAT_STYLE_CROSSBOW, True, False),    # LightCrossbow
    17: (8, COMBAT_STYLE_REPEATING_CROSSBOW, True, False),  # RepeatingHeavyCrossbow
    18: (8, COMBAT_STYLE_CROSSBOW, True, False),    # HeavyCrossbow
    19: (8, COMBAT_STYLE_CROSSBOW, True, False),    # GreatCrossbow
    21: (3, COMBAT_STYLE_AXE, True, False),         # Greataxe
    22: (2, COMBAT_STYLE_1HAND, False, False),      # HeavyMace
    23: (3, COMBAT_STYLE_1HAND, False, False),      # Battleaxe
    24: (8, COMBAT_STYLE_CROSSBOW, True, False),    # HandCrossbow
    26: (0, COMBAT_STYLE_UNARMED, False, False),    # Unarmed
    27: (2, COMBAT_STYLE_1HAND, False, False),      # Warhammer
    28: (2, COMBAT_STYLE_1HAND, False, False),      # Club
    29: (11, COMBAT_STYLE_STAFF, True, False),      # Quarterstaff
    30: (14, COMBAT_STYLE_2H_SWORD, True, False),   # FullBlade
    31: (2, COMBAT_STYLE_1HAND, False, False),      # LightHammer
    32: (13, COMBAT_STYLE_KNIFE, False, True),      # Kukri
    33: (14, COMBAT_STYLE_2H_SWORD, True, False),   # TwoBladedSword
    34: (2, COMBAT_STYLE_1HAND, False, True),       # Sickle
    35: (2, COMBAT_STYLE_1HAND, False, False),      # DoubleMace
    36: (2, COMBAT_STYLE_1HAND, False, True),       # Kama
    37: (2, COMBAT_STYLE_1HAND, False, False),      # Khopesh
    38: (2, COMBAT_STYLE_1HAND, False, False),      # HeavyPick
    39: (12, COMBAT_STYLE_THROWN, False, False),    # Dart
    40: (3, COMBAT_STYLE_AXE, True, False),         # Greatclub
    41: (2, COMBAT_STYLE_1HAND, False, False),      # HookedHammer
    42: (3, COMBAT_STYLE_1HAND, False, False),      # DwarvenWarAxe
    43: (12, COMBAT_STYLE_THROWN, False, False),    # ThrowingAxe
    44: (2, COMBAT_STYLE_1HAND, False, False),      # Lightmace
    45: (3, COMBAT_STYLE_AXE, True, False),         # Maul
    46: (3, COMBAT_STYLE_AXE, True, False),         # OrcDoubleAxe
    47: (14, COMBAT_STYLE_2H_SWORD, True, False),   # TwoBladedScimitar
    48: (14, COMBAT_STYLE_2H_SWORD, True, False),   # Falchion
    49: (2, COMBAT_STYLE_1HAND, False, False),      # Morningstar
    50: (6, COMBAT_STYLE_SHIELD, False, False),     # Shield
    51: (12, COMBAT_STYLE_THROWN, False, False),    # ThrowingDagger
    52: (2, COMBAT_STYLE_1HAND, False, True),       # LightPick
    53: (3, COMBAT_STYLE_1HAND, False, True),       # Handaxe
    55: (12, COMBAT_STYLE_THROWN, False, False),    # ThrowingHammer
    56: (8, COMBAT_STYLE_CROSSBOW, False, False),   # Runearm
    57: (16, 18, True, False),                      # Chain
    58: (17, COMBAT_STYLE_POLEARM, True, False),    # Polearm
    59: (18, COMBAT_STYLE_PUNCH, False, True),      # Handwraps
}

PROP_STRENGTH = 0x10000816           # 48 16
PROP_DEXTERITY = 0x10000814          # 48 14
PROP_CONSTITUTION = 0x10000810       # 48 10
PROP_INTELLIGENCE = 0x10000812       # 48 12
PROP_WISDOM = 0x10000811             # 48 11
PROP_CHARISMA = 0x10000813           # 48 13

# Verified Equipment & 3D Attachment Property IDs (from live #3317 / #6085 / #6086 / #6421 / #16495)
PROP_RENDER_ORIENTATION_FRAME = 0x000002C5  # 02 c5
PROP_RENDER_OPACITY = 0x000002C9            # 02 c9 (float32 1.0 = visible)
PROP_CONTAINER_SLOT = 0x000007C7            # 07 c7 (BitField32: 0x40000000=Equip, 0x80000000=Backpack)
PROP_RENDER_DRAW_MESHES = 0x0000085B        # 08 5b (Bool: 1 = draw 3D weapon mesh)
PROP_CL_COMBAT_STYLE = 0x1000063A           # 46 3a (Enum: 1=1hand, 3=Axe, 4=Bow, 5=Crossbow, 9=Staff, 12=Unarmed)
PROP_CL_HAND_RIGHT = 0x10000640             # 46 40 (Enum: 0=Invalid, 2=Sword, 3=Axe, 5=Bow, 8=CrossBow, 11=Staff)
PROP_CACHED_ARMOR = 0x10000F8A              # 4f 8a (InstanceID, private 02 40 5e)
PROP_CACHED_WEAPON1 = 0x10000F8B            # 4f 8b (InstanceID, private 02 40 5e)
PROP_CACHED_WEAPON2 = 0x10000F8C            # 4f 8c (InstanceID, private 02 40 5e)
PROP_CACHED_AMMO = 0x10000F8D               # 4f 8d (InstanceID, private 02 40 5e)
PROP_CURRENT_ACTION = 0x10001A74            # 5a 74 (DID: 0 = idle / clear action lock)
PROP_TOGGLE_STATE = 0x100008B3              # 48 b3 (Bool: a breakable/door/lever has been toggled)
PROP_ETHEREALITY_TYPE = 0x0000020E          # 02 0e (BitField: 0x100000 = walk through, e.g. broken barrels)
PROP_TOGGLE_IN_TRANSITION = 0x10001162      # 51 62 (Bool: plays the toggle animation)
ETHEREAL_BROKEN = 0x00100000
# Containers a weapon smashes (DDO: barrels, crates, vases). A swing breaks them; they are not monsters.
# Weenies the live server smashed (toggled + made walk-through) when attacked, from both captures.
_BREAKABLE_DIDS = {
    0x7000081C, 0x7000081B, 0x7000B7FF, 0x7000B80D,
    0x7000CC16, 0x7000CC17, 0x70000297, 0x70000298, 0x70000299, 0x700002A4, 0x700002A5,
    0x700002A6, 0x70002BF4, 0x700083BB, 0x70000C85, 0x70007BD6, 0x7000051F, 0x70000DF3,
}
_BREAKABLE_WORDS = ("barrel", "crate", "vase", "urn", "cask", "keg", "jar", "box")

# Container_Slot BitField32 values (1 << (enum_val - 1))
SLOT_EQUIP_ARMOR = 0x40000008
SLOT_EQUIP_WEAPON1 = 0x40002000
SLOT_EQUIP_WEAPON2 = 0x40004000
SLOT_EQUIP_AMMO = 0x40008000
SLOT_BACKPACK_BASE = 0x80000000

# Live-verified C->S `5a 75 <4B action_did> 5f c1 <8B item_iid>` Equip & Unequip Action DIDs
ACTION_UNEQUIP_DIDS: frozenset[int] = frozenset({
    0x70002544,  # Action_Unequip
})
ACTION_EQUIP_AMMO_DIDS: frozenset[int] = frozenset({
    0x700056D5,  # Action_Equip_Ammo (#6421)
})
ACTION_EQUIP_DIDS: frozenset[int] = frozenset({
    0x70002530,  # Action_Equip (standard melee/staff/armor)
    0x70005D78,  # Action_Equip_Crossbow (#6084)
    0x700056D5,  # Action_Equip_Ammo (#6421)
    0x7000252D,  # Variant equip action (ddo_korthos.pcapng)
    0x7000252F,  # Variant equip action
    0x700029BF,  # Variant equip action
    0x7000459C,  # Variant equip action
    0x70005D79,  # Action_Equip_Bow (2026-12-06)
    0x70005D7B,  # Variant equip action
})

# Verified C->S action DIDs from 2026-12-06 Grotto playthrough + client_gamelogic.dat
ACTION_SNEAK = 0x70003DE4
ACTION_DEFENSIVE_FIGHTING = 0x700034D7
ACTION_SEARCH = 0x700001A5
ACTION_POTION = 0x7000252D
ACTION_BLOCK = 0x700056DD

# Jumping (measured from a live capture, 2026-12-02): the client's jump is action 0x1EB88F10 in its 0x27
# movement frame (95% of these were followed by airborne replies; the next most common action, 0x1E699410,
# only 5%). The real server then reports vertical speed (vel flag 0x40)
# of +6.232 m/s at take-off and about -6.27 m/s on the way down 0.49 s later (~25.5 m/s^2 gravity), and
# sets trailer byte 9 to 0x03 while airborne (0x01 on the ground).
# Speeds the live server reported for each input (03 40 05 .. 75 velocity, 2026-12-02 capture):
# forward 6.93 m/s, backpedal 4.95 (x0.714), strafe 6.93 (x1.0), forward+strafe 4.9/4.9 (normalized).
BACKPEDAL_SPEED_RATIO = 4.95 / 6.93
STRAFE_SPEED_RATIO = 1.0
JUMP_ACTION_SIG = struct.pack("<I", 0x1EB88F10)
JUMP_VZ_MPS = 6.232
JUMP_GRAVITY_MPS2 = 25.5
TRAILER_AIRBORNE_INDEX = 9
# Monster movement, measured from live `03 00 02 .. 53` updates of Sahuagin in the Grotto:
# they run at 9.27 units/s, the server sends a move update every ~0.34 s while they run,
# and they stop ~2-3 units from you to swing.
MONSTER_RUN_SPEED = 9.27
MONSTER_MOVE_UPDATE_SEC = 0.34
MONSTER_WALK_SPEED = 2.8       # patrol pace, m/s
PATROL_ASSIGN_DIST = 12.0      # a monster this close to a route's first node walks it
MONSTER_MELEE_RANGE = 2.5
PLAYER_MELEE_REACH = 3.0
# Physics 0x75 trailer byte 10 mirrors the player's Death_LifeState (04 alive, 02 dying, 03 dead);
# this matched 100% of 7,190 live replies.
TRAILER_LIFE_STATE_INDEX = 10
LIFE_ALIVE, LIFE_DYING, LIFE_DEAD = 4, 2, 3
# How long you stay dead before the Spirit Binder revives you (the live game waits for you to release).
DEATH_RELEASE_SEC = 10.0

# Equip/unequip actions without a timestamp are treated as client resends only within this window.
EQUIP_RESEND_WINDOW_SEC = 1.0

# Weapon combat style & damage table for Jeets starter weapons + ammo
# (hand_right enum, combat_style enum, damage_max, is_ammo, display_name)
_WEAPON_STYLE_BY_DID: dict[int, tuple[int, int, int, bool, str]] = {
    0x7000B8F0: (3, 3, 12, False, "Rusty Great Axe"),
    0x7000B8F1: (11, 9, 8, False, "Moldy Quarterstaff"),
    0x7000B8F2: (2, 1, 8, False, "Rusty Heavy Mace"),
    0x7000B8F3: (2, 1, 8, False, "Rusty Longsword"),
    0x7000B8F4: (2, 1, 7, False, "Rusty Rapier"),
    0x7001580E: (8, 5, 8, False, "Moldy Crossbow"),
    0x70018C06: (5, 4, 8, False, "Moldy Longbow"),
    0x700033FB: (0, 0, 0, True, "Moldy Bolts"),
    0x700033FA: (0, 0, 0, True, "Moldy Arrows"),
}

# Weapon crit threat range (lowest d20 that threatens) & multiplier, and ranged flag, by weapon DID.
_WEAPON_CRIT_BY_DID: dict[int, tuple[int, int, bool]] = {
    0x7000B8F0: (20, 3, False),  # Great Axe
    0x7000B8F1: (20, 2, False),  # Quarterstaff
    0x7000B8F2: (20, 2, False),  # Heavy Mace
    0x7000B8F3: (19, 2, False),  # Longsword
    0x7000B8F4: (18, 2, False),  # Rapier
    0x7001580E: (19, 2, True),   # Crossbow
    0x70018C06: (20, 3, True),   # Longbow
}
# Two-handed melee weapons add 1.5x Strength to damage.
_TWO_HANDED_DIDS = frozenset({0x7000B8F0, 0x7000B8F1})

# Monster behaviour
MONSTER_SWING_SEC = 2.0        # time between a monster's attacks once it is fighting you
MONSTER_FIRST_SWING_SEC = 1.0  # delay before its first attack after you engage it
MONSTER_LEASH_SEC = 20.0       # gives up (and heals) after this long without being hit
MONSTER_LEASH_DIST = 35.0      # ...or when you run this far from where it spawned
MONSTER_RETURN_TIMEOUT_SEC = 15.0  # a monster walking home that hasn't arrived by then snaps there

# Base attack bonus progression by class (DDO / D&D 3.5): full, 3/4, 1/2 per level
_FULL_BAB = {"Fighter", "Paladin", "Barbarian", "Ranger"}
_HALF_BAB = {"Wizard", "Sorcerer"}
_HIT_DIE = {"Barbarian": 12, "Fighter": 10, "Paladin": 10, "Ranger": 8, "Cleric": 8, "Monk": 8, "Favored Soul": 8,
            "Druid": 8, "Bard": 6, "Rogue": 6, "Warlock": 6, "Artificer": 6, "Alchemist": 6, "Wizard": 4, "Sorcerer": 4}


def _base_attack_bonus(class_name: str, level: int) -> int:
    if class_name in _FULL_BAB:
        return level
    if class_name in _HALF_BAB:
        return level // 2
    return (level * 3) // 4


# Base level-1 stat profiles by class name (real DDO tabletop defaults)
_CLASS_PROFILES: dict[str, dict[str, int]] = {
    "Barbarian": {"hp": 46, "sp": 0, "str": 18, "dex": 12, "con": 16, "int": 8, "wis": 8, "cha": 8, "atk": 5, "dmg": 10},
    "Fighter": {"hp": 42, "sp": 0, "str": 18, "dex": 13, "con": 15, "int": 10, "wis": 8, "cha": 8, "atk": 5, "dmg": 9},
    "Paladin": {"hp": 40, "sp": 60, "str": 16, "dex": 10, "con": 14, "int": 8, "wis": 10, "cha": 16, "atk": 5, "dmg": 9},
    "Monk": {"hp": 36, "sp": 0, "str": 14, "dex": 16, "con": 14, "int": 8, "wis": 16, "cha": 8, "atk": 5, "dmg": 8},
    "Ranger": {"hp": 36, "sp": 60, "str": 14, "dex": 18, "con": 14, "int": 10, "wis": 12, "cha": 8, "atk": 5, "dmg": 8},
    "Rogue": {"hp": 32, "sp": 0, "str": 10, "dex": 18, "con": 12, "int": 16, "wis": 8, "cha": 10, "atk": 4, "dmg": 8},
    "Bard": {"hp": 32, "sp": 125, "str": 10, "dex": 14, "con": 14, "int": 12, "wis": 8, "cha": 18, "atk": 3, "dmg": 6},
    "Cleric": {"hp": 36, "sp": 165, "str": 12, "dex": 10, "con": 14, "int": 8, "wis": 18, "cha": 14, "atk": 3, "dmg": 7},
    "Favored Soul": {"hp": 36, "sp": 195, "str": 12, "dex": 10, "con": 14, "int": 8, "wis": 14, "cha": 18, "atk": 3, "dmg": 7},
    "Druid": {"hp": 36, "sp": 165, "str": 10, "dex": 12, "con": 14, "int": 10, "wis": 18, "cha": 10, "atk": 3, "dmg": 7},
    "Artificer": {"hp": 34, "sp": 140, "str": 10, "dex": 14, "con": 14, "int": 18, "wis": 8, "cha": 10, "atk": 4, "dmg": 7},
    "Alchemist": {"hp": 32, "sp": 165, "str": 8, "dex": 14, "con": 14, "int": 18, "wis": 10, "cha": 8, "atk": 3, "dmg": 7},
    "Warlock": {"hp": 34, "sp": 140, "str": 8, "dex": 14, "con": 14, "int": 10, "wis": 8, "cha": 18, "atk": 3, "dmg": 8},
    "Wizard": {"hp": 30, "sp": 175, "str": 8, "dex": 12, "con": 14, "int": 18, "wis": 10, "cha": 8, "atk": 2, "dmg": 6},
    "Sorcerer": {"hp": 30, "sp": 225, "str": 8, "dex": 12, "con": 14, "int": 10, "wis": 8, "cha": 18, "atk": 2, "dmg": 6},
}

_ARCHETYPE_BASE: dict[str, str] = {
    "Acolyte of the Skin": "Warlock",
    "Blightcaster": "Druid",
    "Dark Apostate": "Cleric",
    "Dark Hunter": "Ranger",
    "Dragon Lord": "Fighter",
    "Sacred Fist": "Paladin",
    "Stormsinger": "Bard",
    "Wild Mage": "Sorcerer",
    "Fist of the Light": "Monk",
    "Spell Slinger": "Artificer",
}

# Non-hostile keywords (friendly NPCs, doors, vendors, quest givers)
# Monster families that are always hostile, even when their name contains a friendly word
# (e.g. "Sahuagin Elite Guard" contains "guard").
_HOSTILE_WORDS = ("sahuagin", "kobold", "skeleton", "zombie", "spider", "rat", "devourer", "priestess", "hobgoblin")
_NON_HOSTILE_WORDS = (
    "jeets", "cellimas", "talbron", "vendor", "barkeep", "merchant", "trainer",
    "banker", "auctioneer", "mail", "guard", "refugee", "captain", "exit",
    "gate", "door", "portal", "tavern", "shrine", "hireling", "kaja", "viggie",
    "ursa", "escher", "rinar", "event", "lantern", "borderlands", "lever",
    "collectible", "chest", "mailbox", "innkeeper", "healer", "spirit binder",
)


def encode_signed_int32_wire(value: int) -> bytes:
    """Encode an Int32 property value in Turbine v2 wire format (matches `#08755`: `-10` -> `e0 f6 ff ff ff`)."""
    if value < 0:
        return b"\xE0" + struct.pack("<i", value)
    if value < 0x80:
        return bytes([value])
    if value < 0x4000:
        return bytes([0x80 | ((value >> 8) & 0x3F), value & 0xFF])
    return b"\xE0" + struct.pack("<i", value)


def _encode_compact_len_5f(sub_hdr_prefix: bytes, data_len: int) -> bytes:
    """Encode `0x5F` length field with exact 2-byte alignment rule (verified 100% by `split_world_packet`)."""
    if data_len < 0x80:
        return sub_hdr_prefix + bytes([data_len])
    hdr = sub_hdr_prefix + bytes([0x80 | ((data_len >> 8) & 0x7F), data_len & 0xFF])
    if len(hdr) & 1:
        hdr += b"\x00"
    return hdr


def _encode_compact_len_80bd(sub_hdr_prefix: bytes, data_len: int) -> bytes:
    """Encode `0x80BD` 2-byte opcode length field (verified 100% by `split_world_packet`)."""
    if data_len < 0x80:
        return sub_hdr_prefix + struct.pack("<H", data_len)
    hdr = sub_hdr_prefix + bytes([0x80 | ((data_len >> 8) & 0x7F), data_len & 0xFF])
    if len(hdr) & 1:
        hdr += b"\x00"
    return hdr


def build_self_prop_sub_object(seq_u16: int, prop_id: int, value_bytes: bytes) -> bytes:
    """Build a `04 40 <4B> 5f <len> 00 <prop_id> <val>` sub-object updating a property on the player."""
    data = b"\x00" + encode_prop_id(prop_id) + value_bytes
    prefix = b"\x04\x40\x01\x00" + struct.pack("<H", seq_u16 & 0xFFFF) + b"\x5F"
    return _encode_compact_len_5f(prefix, len(data)) + data


def build_entity_prop_sub_object(
    seq_u16: int,
    entity_iid: bytes,
    prop_id: int,
    value_bytes: bytes,
    *,
    channel: int = 1,
) -> bytes:
    """Build a `04 00 <ch> 00 <2B seq> <8B entity_iid> 5f <len> 00 <prop_id> <val>` sub-object updating any 3D entity."""
    data = b"\x00" + encode_prop_id(prop_id) + value_bytes
    prefix = b"\x04\x00" + bytes([channel & 0xFF, 0x00]) + struct.pack("<H", seq_u16 & 0xFFFF) + entity_iid[:8] + b"\x5F"
    return _encode_compact_len_5f(prefix, len(data)) + data


def build_private_prop_sub_object(seq_u16: int, prop_id: int, value_bytes: bytes) -> bytes:
    """Build a `02 40 01 00 <seq> 5e <len> 00 <prop_id> <val>` private player property update (e.g. CachedSlot)."""
    data = b"\x00" + encode_prop_id(prop_id) + value_bytes
    prefix = b"\x02\x40\x01\x00" + struct.pack("<H", seq_u16 & 0xFFFF) + b"\x5E"
    return _encode_compact_len_5f(prefix, len(data)) + data


def build_entity_attach_53_sub_object(
    seq_u16: int,
    item_iid: bytes,
    player_iid: bytes,
    attach: bool = True,
    game_time: Optional[float] = None,
) -> bytes:
    """Build a `03 00 02 <seq> <item_iid> 53` 3D hand-attach / detach transform (matches live #6085 & #5928)."""
    t_val = float(game_time) if game_time is not None else turbine_server_time()
    if attach:
        # Exact match to live #6085: attach weapon mesh to player's right hand bone
        data = b"\x00\x04" + struct.pack("<d", t_val) + b"\x0C" + player_iid[:8] + bytes.fromhex("1001000000010000")
    else:
        # Exact match to live #5928: detach item mesh back into inventory container
        data = b"\x00\x04" + struct.pack("<d", t_val) + b"\x04" + player_iid[:8] + bytes.fromhex("900000")
    hdr = b"\x03\x00\x02" + struct.pack("<H", seq_u16 & 0xFFFF) + item_iid[:8] + b"\x53" + struct.pack("<H", len(data))
    return hdr + data


def parse_equip_actions(sub_body: bytes) -> list[tuple[int, bytes, bytes]]:
    """Extract ordered `(action_did, item_iid, action_ts_8b)` tuples for all equip/unequip actions in `sub_body`.

    Handles packets carrying multiple chained actions (e.g. `Action_Unequip` followed by `Action_Equip`
    when swapping into a two-handed Quarterstaff or replacing a held weapon).
    """
    out: list[tuple[int, bytes, bytes]] = []
    pos = 0
    n = len(sub_body)
    while True:
        idx = sub_body.find(b"\x5A\x75", pos)
        if idx == -1 or idx + 16 > n:
            break
        if sub_body[idx + 6 : idx + 8] == b"\x5F\xC1":
            adid = struct.unpack_from("<I", sub_body, idx + 2)[0]
            if adid in ACTION_EQUIP_DIDS or adid in ACTION_UNEQUIP_DIDS:
                item_iid = sub_body[idx + 8 : idx + 16]
                # Action timestamp sits right after `64 8d <8B target_iid>` (~95 bytes after 5a 75)
                ts_bytes = b""
                p64 = sub_body.find(b"\x64\x8D", idx + 16, min(n, idx + 140))
                if p64 != -1 and p64 + 18 <= n:
                    ts_bytes = sub_body[p64 + 10 : p64 + 18]
                out.append((adid, item_iid, ts_bytes))
        pos = idx + 2
    return out


def build_server_chat_sub_object(seq_u16: int, msg_counter: int, text: str) -> bytes:
    """Build a live S->C Chat/Combat Log sub-object (`02 40 ... 80 bd ... 00 91 00 a5 83`, matching `#03006`!)."""
    clean = (text or "").replace("\r", " ").replace("\n", " ")[:180]
    u16 = clean.encode("utf-16-le")
    inner = (
        b"\x00\x00\x00\x00"
        + b"\x01"
        + struct.pack("<H", msg_counter & 0xFFFF)
        + b"\x1B\x00\x00\x00\x00"
        + b"\x10\x97\x00"
        + encode_packed_uint(len(clean))
        + u16
        + b"\x00\x00\x01\x00\x00\x00\x00\x00"
    )
    data = b"\x00\x91\x00\xA5\x83" + struct.pack("<I", len(inner)) + inner
    prefix = b"\x02\x40\x01\x00" + struct.pack("<H", seq_u16 & 0xFFFF) + b"\x80\xBD"
    return _encode_compact_len_80bd(prefix, len(data)) + data


def pack_combat_sub_objects(session: TurbineSession, sub_objects: list[bytes]) -> bytes:
    """Pack one or more combat/property/chat sub-objects into a single checksum-verified world packet."""
    return pack_world_packet(session, ACTION_DATA, b"".join(sub_objects))


# Exact 21-byte standing & 20-byte moving physics trailers from live `#01266` / `#05131` / `#05160`
_PHYSICS_75_GROUND_TRAILER = bytes.fromhex("0110010000000800000001040c04000000ffff7fff")
_PHYSICS_75_MOVING_TRAILER = bytes.fromhex("10010000000810000001040c04000000ffff7fff")
_HEIGHTMAPS_CACHE: Optional[dict[str, list[list[float]]]] = None


def sample_zone_ground_z(
    zone_slug: str,
    x: float,
    y: float,
    fallback_z: float,
    data_dir: Path = DEFAULT_DATA_DIR,
) -> float:
    """Smoothly interpolate terrain elevation `Z` from captured zone ground points so uphill/downhill
    walking never clips under terrain!
    """
    global _HEIGHTMAPS_CACHE
    if _HEIGHTMAPS_CACHE is None:
        p = data_dir / "zone_heightmaps.json.gz"
        raw: dict[str, list[list[float]]] = {}
        if p.exists():
            with gzip.open(p, "rt", encoding="utf-8") as fh:
                raw = json.load(fh)
        _HEIGHTMAPS_CACHE = {k: _clean_height_points(v) for k, v in raw.items()}
    pts = _HEIGHTMAPS_CACHE.get(zone_slug) or _HEIGHTMAPS_CACHE.get("shipwreck_shore" if zone_slug == "the_grotto" else "")
    if not pts:
        return fallback_z
    # Only points within 6 m: farther ones (an NPC on a dock across the square) make the height drift,
    # and a standing player whose height is off gets dropped by the client every physics reply.
    # The height points are positions of entities seen in the capture (NPCs, props, birds, upper decks),
    # not a real terrain mesh. Only trust nearby points at roughly the player's current height so
    # bridges/stairs/rooftops and flying objects never yank the player up or down.
    near: list[tuple[float, float]] = []
    for px, py, pz in pts:
        d2 = (px - x) ** 2 + (py - y) ** 2
        if d2 < 36.0 and abs(pz - fallback_z) <= 2.5:
            near.append((d2, pz))
    if not near:
        return fallback_z
    near.sort(key=lambda t: t[0])
    top = near[:4]
    if top[0][0] < 0.04:
        target = top[0][1]
    else:
        w_sum = 0.0
        z_sum = 0.0
        for d2, pz in top:
            w = 1.0 / (d2 + 0.25)
            w_sum += w
            z_sum += w * pz
        target = z_sum / w_sum
    # Never step more than 0.5 m vertically per update (a run tick covers ~0.7 m horizontally).
    return fallback_z + max(-0.5, min(0.5, target - fallback_z))


def _clean_height_points(pts: list[list[float]]) -> list[tuple[float, float, float]]:
    """Drop garbage (huge/zero coordinates) and points far above/below their neighbours (birds, props)."""
    good = [
        (float(px), float(py), float(pz))
        for px, py, pz in pts
        if abs(px) < 2000 and abs(py) < 2000 and abs(pz) < 2000 and not (px == 0.0 and py == 0.0)
    ]
    out: list[tuple[float, float, float]] = []
    for i, (x, y, z) in enumerate(good):
        nb = sorted(pz for j, (px, py, pz) in enumerate(good) if j != i and (px - x) ** 2 + (py - y) ** 2 < 64.0)
        if len(nb) >= 3 and abs(z - nb[len(nb) // 2]) > 3.0:
            continue
        out.append((x, y, z))
    return out


def decode_c2s_move_byte(move_byte: int) -> tuple[float, float]:
    """Decode DDO's packed 1-byte movement vector (`0x80 + fwd*15 + strafe`) into `(fwd, strafe)` in `[-1..1]`."""
    if move_byte in (0x00, 0x80):
        return 0.0, 0.0
    s = move_byte - 0x80
    fwd = round(s / 15.0)
    fwd = max(-8, min(8, fwd))
    strafe = max(-7, min(7, s - fwd * 15))
    return fwd / 8.0, strafe / 7.0


def heading_to_yaw_byte(dx: float, dy: float) -> int:
    """Yaw byte for facing world direction (dx, dy). Live fit: heading = 90 deg - yaw/256*360."""
    ang = math.atan2(dy, dx)
    return int(round(((math.pi / 2.0 - ang) / (2.0 * math.pi)) * 256.0)) & 0xFF


def build_physics_ack_75_sub_object(
    seq_0340_05: int,
    client_tick: int,
    cell_id: int,
    x: float,
    y: float,
    z: float,
    yaw_byte: int,
    vx: float = 0.0,
    vy: float = 0.0,
    pos_flags: int = 0,
    room: Optional[int] = None,
    contact: Optional[int] = None,
    ground_trailer: Optional[bytes] = None,
    move_trailer: Optional[bytes] = None,
    vz: Optional[float] = None,
    fall_from_z: Optional[float] = None,
    pos_extra: Optional[bytes] = None,
    swim_vz: Optional[float] = None,
    ladder_iid: Optional[bytes] = None,
) -> bytes:
    """Build a live-verified `03 40 05 <seq> 75` Server Physics Reconciliation ACK!

    `vz` (airborne vertical speed) adds velocity flag 0x40 and marks the trailer airborne; while
    falling, `fall_from_z` is written into the trailer's last float as the real server does.

    `pos_flags`/`room`/`contact`/trailers come from the zone's own captured replies (see
    `parse_physics_75`): dungeons set flag 0x08 and add the u16 room the player is in; outdoor
    zones use flag 0x00 or 0x01. Defaults reproduce the outdoor Shipwreck Shore reply.

    Exact SSG bitmask flags verified from `ddo_korthos.pcapng`:
      - Standing (`vx == 0 and vy == 0`): 45B (`flags=0x0000`, `75 2d 00`, 0 floats, `#1318`)
      - Strafe only (`vx != 0 and vy == 0`): 49B (`flags=0x0200`, `75 31 00`, 1 float `vx`, `#5149`)
      - Forward/back only (`vx == 0 and vy != 0`): 49B (`flags=0x0400`, `75 31 00`, 1 float `vy`, `#5239`)
      - Diagonal (`vx != 0 and vy != 0`): 53B (`flags=0x0600`, `75 35 00`, 2 floats `vx, vy`, `#5161`)
    """
    has_vx = abs(float(vx)) >= 1e-3
    has_vy = abs(float(vy)) >= 1e-3
    pos_ref = struct.pack("<II", client_tick & 0xFFFFFFFF, cell_id & 0xFFFFFFFF) + bytes([pos_flags & 0xFF])
    if pos_extra is not None and len(pos_extra) != 2:
        # Areas whose position block isn't the plain room u16 (see `parse_physics_75`): echo the
        # zone's own bytes so the coordinates stay where the client expects them.
        pos_ref += pos_extra
    elif pos_flags & 0x08 or pos_extra is not None:
        pos_ref += struct.pack("<H", (room or 0) & 0xFFFF)
    if contact is not None or ground_trailer is not None or move_trailer is not None or vz is not None or swim_vz is not None or ladder_iid is not None:
        c = bytes([(contact if contact is not None else 1) & 0xFF])
        vel_flags = (0x02 if has_vx else 0x00) | (0x04 if has_vy else 0x00)
        vel_bytes = (struct.pack("<f", float(vx)) if has_vx else b"") + (struct.pack("<f", float(vy)) if has_vy else b"")
        if swim_vz and ladder_iid:
            vel_flags |= 0x08
            vel_bytes += struct.pack("<f", float(swim_vz))
        if vz is not None:
            vel_flags |= 0x40
            vel_bytes += struct.pack("<f", float(vz))
        elif swim_vz and not ladder_iid:
            vel_flags |= 0x40
            vel_bytes += struct.pack("<f", float(swim_vz))
        trailer = (move_trailer if (has_vx or has_vy) else ground_trailer)
        if trailer is None:
            trailer = _PHYSICS_75_MOVING_TRAILER if (has_vx or has_vy) else _PHYSICS_75_GROUND_TRAILER[1:]
        if vz is not None and len(trailer) >= 20:
            t = bytearray(trailer)
            t[TRAILER_AIRBORNE_INDEX] = 0x03
            if fall_from_z is not None and vz < 0:
                t[-4:] = struct.pack("<f", float(fall_from_z))
            trailer = bytes(t)
        if swim_vz is not None and len(trailer) >= 20:
            t = bytearray(trailer)
            if ladder_iid:
                t[:5] = b"\x00\x03\x02\x00\x00"
                trailer = bytes(t[:12]) + b"\x09\x00\x00\x00" + ladder_iid + b"\x08"
            else:
                t[TRAILER_AIRBORNE_INDEX] = 0x06
                trailer = bytes(t)
        body = (
            bytes([0x00, vel_flags])
            + pos_ref
            + struct.pack("<fff", float(x), float(y), float(z))
            + bytes([yaw_byte & 0xFF])
            + c
            + vel_bytes
            + trailer
        )
        hdr = b"\x03\x40\x05" + struct.pack("<H", seq_0340_05 & 0xFFFF) + b"\x75" + struct.pack("<H", len(body))
        return hdr + body
    if has_vx or has_vy:
        fl_hi = (0x02 if has_vx else 0x00) | (0x04 if has_vy else 0x00)
        vel_bytes = b""
        if has_vx:
            vel_bytes += struct.pack("<f", float(vx))
        if has_vy:
            vel_bytes += struct.pack("<f", float(vy))
        body = (
            bytes([0x00, fl_hi])
            + pos_ref
            + struct.pack("<fff", float(x), float(y), float(z))
            + bytes([yaw_byte & 0xFF])
            + b"\x01"
            + vel_bytes
            + _PHYSICS_75_MOVING_TRAILER
        )
    else:
        body = (
            b"\x00\x00"
            + pos_ref
            + struct.pack("<fff", float(x), float(y), float(z))
            + bytes([yaw_byte & 0xFF])
            + _PHYSICS_75_GROUND_TRAILER
        )
    hdr = b"\x03\x40\x05" + struct.pack("<H", seq_0340_05 & 0xFFFF) + b"\x75" + struct.pack("<H", len(body))
    return hdr + body


def build_server_chat_packet(session: TurbineSession, text: str, seq_u16: int = 1, msg_counter: int = 1) -> bytes:
    """Build a single standalone S->C live chat/combat log packet."""
    return pack_combat_sub_objects(session, [build_server_chat_sub_object(seq_u16, msg_counter, text)])


@dataclass
class ActiveBuff:
    name: str
    stat: str  # "ac", "attack", "damage", "str", "dex", "con", "int", "wis", "cha", "saves"
    bonus: int
    expires_at: float
    effect_id: int = 0
    effect_did: int = 0
    bonus_type: str = "untyped"


# Hub / tavern zones where passive out-of-combat HP/SP regeneration ticks faster
_SAFE_HUB_ZONES: frozenset[str] = frozenset({
    "korthos_village", "harbor", "the_harbor", "marketplace", "the_marketplace",
    "hall_of_heroes", "hall_of_heroes_eberron", "house_jorasco", "house_jorasco_enclave",
    "house_kundarak", "house_kundarak_enclave", "house_cannith", "house_cannith_enclave",
    "house_deneith", "house_deneith_enclave", "house_phiarlan", "house_phiarlan_enclave",
    "shipwreck_shore", "the_leaky_dinghy", "the_wavecrest_tavern",
})

# Recognised DDO buff spell name substrings -> (stat, bonus, duration_sec, bonus_type)
_BUFF_SPELL_TABLE_TYPED: tuple[tuple[str, str, int, float, str], ...] = (
    ("mage armor", "ac", 4, 300.0, "armor"),
    ("shield of faith", "ac", 2, 300.0, "deflection"),
    ("nightshield", "ac", 2, 300.0, "resistance"),
    ("shield", "ac", 4, 300.0, "shield"),
    ("barkskin", "ac", 3, 300.0, "natural"),
    ("blur", "ac", 3, 180.0, "dodge"),
    ("displacement", "ac", 5, 60.0, "dodge"),
    ("haste", "attack", 2, 60.0, "dodge"),
    ("greater heroism", "attack", 4, 300.0, "morale"),
    ("heroism", "attack", 2, 300.0, "morale"),
    ("bless", "attack", 1, 180.0, "morale"),
    ("aid", "attack", 1, 180.0, "morale"),
    ("divine favor", "damage", 2, 120.0, "luck"),
    ("bull's strength", "str", 4, 300.0, "enhancement"),
    ("cat's grace", "dex", 4, 300.0, "enhancement"),
    ("bear's endurance", "con", 4, 300.0, "enhancement"),
    ("fox's cunning", "int", 4, 300.0, "enhancement"),
    ("owl's wisdom", "wis", 4, 300.0, "enhancement"),
    ("eagle's splendor", "cha", 4, 300.0, "enhancement"),
)

# Backwards-compatible 3-tuple view for callers unpacking (stat, bonus, duration)
_BUFF_SPELL_TABLE: tuple[tuple[str, str, int, float], ...] = tuple(
    (n, s, b, d) for n, s, b, d, _bt in _BUFF_SPELL_TABLE_TYPED
)

OUT_OF_COMBAT_REGEN_SEC = 4.0
DEFAULT_SPELL_COOLDOWN_SEC = 1.5

_METAMAGIC_COSTS: dict[str, int] = {
    "maximize": 25,
    "empower": 15,
    "extend": 10,
    "quicken": 10,
}

_DOT_SPELL_SPECS: tuple[tuple[str, str, int, float], ...] = (
    ("wall of fire", "fire", 6, 12.0),
    ("acid rain", "acid", 6, 10.0),
    ("niac's biting", "cold", 5, 12.0),
    ("eladar's electric", "electric", 5, 12.0),
    ("melf's acid arrow", "acid", 4, 12.0),
    ("burning blood", "fire", 4, 10.0),
)


def _match_dot_spell(spell_name: str) -> Optional[tuple[str, int, float]]:
    low = (spell_name or "").lower()
    for needle, dmg_type, base_dmg, dur in _DOT_SPELL_SPECS:
        if needle in low:
            return dmg_type, base_dmg, dur
    return None


def _match_buff_spell_typed(spell_name: str) -> Optional[tuple[str, int, float, str]]:
    low = (spell_name or "").lower()
    for needle, stat, bonus, dur, btype in _BUFF_SPELL_TABLE_TYPED:
        if needle in low:
            return stat, bonus, dur, btype
    return None


def _match_buff_spell(spell_name: str) -> Optional[tuple[str, int, float]]:
    hit = _match_buff_spell_typed(spell_name)
    return (hit[0], hit[1], hit[2]) if hit is not None else None


@dataclass
class StatusEffect:
    name: str
    kind: str  # "incapacitate", "ac_penalty", "atk_penalty"
    magnitude: int
    expires_at: float


# Recognised DDO AoE spells: (name_substring, radius_m, save_kind, debuff_spec_or_None)
# debuff_spec = (label, kind, magnitude, duration_sec)
_AOE_SPELL_TABLE: tuple[tuple[str, float, str, Optional[tuple[str, str, int, float]]], ...] = (
    ("fireball", 10.0, "reflex", None),
    ("burning hands", 7.0, "reflex", None),
    ("acid blast", 10.0, "reflex", None),
    ("cone of cold", 10.0, "reflex", None),
    ("chain lightning", 12.0, "reflex", None),
    ("lightning bolt", 12.0, "reflex", None),
    ("ice storm", 10.0, "reflex", ("Slowed", "atk_penalty", 2, 12.0)),
    ("wall of fire", 8.0, "reflex", None),
    ("blade barrier", 10.0, "reflex", None),
    ("flame strike", 9.0, "reflex", None),
    ("meteor swarm", 14.0, "reflex", None),
    ("soundburst", 8.0, "fortitude", ("Stunned", "incapacitate", 0, 6.0)),
    ("web", 8.0, "reflex", ("Webbed", "incapacitate", 0, 10.0)),
    ("glitterdust", 8.0, "will", ("Blinded", "atk_penalty", 4, 12.0)),
    ("color spray", 7.0, "will", ("Stunned", "incapacitate", 0, 6.0)),
    ("hypnotism", 8.0, "will", ("Hypnotized", "incapacitate", 0, 8.0)),
    ("fear", 10.0, "will", ("Shaken", "atk_penalty", 2, 15.0)),
)

# Recognised single-target CC / debuff spells: (name_substring, save_kind, (label, kind, magnitude, dur))
_CC_SPELL_TABLE: tuple[tuple[str, str, tuple[str, str, int, float]], ...] = (
    ("hold person", "will", ("Held", "incapacitate", 0, 10.0)),
    ("hold monster", "will", ("Held", "incapacitate", 0, 10.0)),
    ("command", "will", ("Prone", "incapacitate", 0, 6.0)),
    ("blindness", "fortitude", ("Blinded", "atk_penalty", 4, 18.0)),
    ("ray of enfeeblement", "fortitude", ("Enfeebled", "atk_penalty", 3, 18.0)),
    ("slow", "will", ("Slowed", "ac_penalty", 2, 15.0)),
)


# Story NPCs whose templates say they attack players, but who must never be treated as monsters.
_STORY_NPC_DIDS = frozenset({0x7000B90A, 0x7000B954})  # Jeets Shimis, Talbron


def _is_friendly_name(name: str) -> bool:
    low = (name or "").lower()
    return any(w in low for w in _NON_HOSTILE_WORDS) and not any(w in low for w in _HOSTILE_WORDS)


def _match_aoe_spell(spell_name: str) -> Optional[tuple[float, str, Optional[tuple[str, str, int, float]]]]:
    low = (spell_name or "").lower()
    for needle, radius, save_kind, debuff in _AOE_SPELL_TABLE:
        if needle in low:
            return radius, save_kind, debuff
    return None


def _match_cc_spell(spell_name: str) -> Optional[tuple[str, tuple[str, str, int, float]]]:
    low = (spell_name or "").lower()
    for needle, save_kind, debuff in _CC_SPELL_TABLE:
        if needle in low:
            return save_kind, debuff
    return None


@dataclass
class LiveMonster:
    iid: bytes
    entity_did: int
    name: str
    max_hp: int
    hp: int
    ac: int
    attack_bonus: int
    damage_max: int
    xp_reward: int
    gold_reward: int
    alive: bool = True
    # Engagement (monsters now fight back on their own cadence instead of only when you swing)
    engaged: bool = False
    next_swing_ts: float = 0.0
    last_player_hit_ts: float = 0.0
    home: Optional[tuple[float, float, float]] = None
    # Live position while chasing (starts at `home`), and when the last `03 00 02 .. 53` move was sent.
    pos: Optional[list[float]] = None
    moving: bool = False
    last_move_ts: float = 0.0
    # Designer patrol route (dungeon placed objects): waypoints walked while not fighting.
    patrol: Optional[list[tuple[float, float, float]]] = None
    patrol_idx: int = 0
    patrol_step: int = 1
    debuffs: dict[str, StatusEffect] = field(default_factory=dict)
    dr: int = 0
    dr_bypass: str = ""
    fortification: int = 0
    spell_resistance: int = 0
    creature_type: str = "Humanoid"
    immunities: tuple[str, ...] = ()
    vulnerabilities: tuple[str, ...] = ()
    is_caster: bool = False
    caster_spells: tuple[str, ...] = ()
    next_spell_ts: float = 0.0
    blood_frenzy: bool = False
    fort_save: Optional[int] = None
    ref_save: Optional[int] = None
    will_save: Optional[int] = None
    dots: dict[str, tuple[str, int, float, float]] = field(default_factory=dict)
    # What its template says it can do (see monster_ai): fighting role, innate attack dice, usable
    # spells, and resistances.
    level: int = 1
    role: str = "melee"  # melee | ranged | caster
    attacks: tuple = ()
    damage_bonus: int = 0
    spells: tuple = ()  # SpellInfo of its usable spells (casters)
    energy_resist: dict[str, int] = field(default_factory=dict)
    prr: int = 0
    mrr: int = 0
    # Walking back to its post after giving up (instead of snapping there).
    returning: bool = False
    return_started: float = 0.0
    # A blow or missile on its way: lands at `strike_due` (0 = none).
    strike_due: float = 0.0
    strike_ranged: bool = False
    steer_side: int = 1
    spell_ready_ts: float = 0.0

    def apply_debuff(self, name: str, kind: str, magnitude: int, duration_sec: float, now: float) -> StatusEffect:
        eff = StatusEffect(name=name, kind=kind, magnitude=magnitude, expires_at=now + duration_sec)
        self.debuffs[name.lower()] = eff
        return eff

    def prune_debuffs(self, now: float) -> list[StatusEffect]:
        expired = [d for d in self.debuffs.values() if d.expires_at <= now]
        for d in expired:
            self.debuffs.pop(d.name.lower(), None)
        return expired

    def is_incapacitated(self, now: float) -> bool:
        return any(d.kind == "incapacitate" and d.expires_at > now for d in self.debuffs.values())

    def effective_ac(self, now: float) -> int:
        pen = sum(d.magnitude for d in self.debuffs.values() if d.kind == "ac_penalty" and d.expires_at > now)
        if self.is_incapacitated(now):
            pen += 4  # helpless / stunned monsters lose Dex to AC
        return max(5, self.ac - pen)

    def effective_attack_bonus(self, now: float) -> int:
        pen = sum(d.magnitude for d in self.debuffs.values() if d.kind == "atk_penalty" and d.expires_at > now)
        frenzy = 2 if (self.blood_frenzy and self.hp < self.max_hp // 2) else 0
        return self.attack_bonus - pen + frenzy

    def save_bonus(self, kind: str) -> int:
        k = (kind or "fortitude").lower()
        if k == "fortitude" and self.fort_save is not None:
            return self.fort_save
        if k == "reflex" and self.ref_save is not None:
            return self.ref_save
        if k == "will" and self.will_save is not None:
            return self.will_save
        base = max(0, (self.max_hp // 12))
        return base + (1 if k == "fortitude" else 0)


_STREAM_DIDS_CACHE: dict[str, tuple[dict[bytes, int], dict[bytes, tuple[float, float, float]]]] = {}


def created_dids_of(entries: list) -> dict[bytes, int]:
    """{object iid: weenie DID} for every object created (`80 83`) in stream entries."""
    out: dict[bytes, int] = {}
    for entry in entries:
        for hh, dh in entry.get("pieces", []):
            hb = bytes.fromhex(hh)
            if len(hb) >= 18 and hb[:3] == b"\x04\x00\x01" and hb[14:16] == b"\x80\x83":
                db = bytes.fromhex(dh)
                if len(db) >= 13 and db[:3] == b"\x00\x04\x80":
                    out.setdefault(hb[6:14], struct.unpack_from("<I", db, 9)[0])
    return out


def _stream_created_dids(zone_slug: str) -> dict[bytes, int]:
    """{object iid: weenie DID} for every object created (`80 83`) in the zone stream we send,
    including the map-note NPCs added to recorded zones."""
    return _stream_spawn_data(zone_slug)[0]


def _stream_spawn_data(zone_slug: str) -> tuple[dict[bytes, int], dict[bytes, tuple[float, float, float]]]:
    if zone_slug in _STREAM_DIDS_CACHE:
        return _STREAM_DIDS_CACHE[zone_slug]
    try:
        from .ddo_world_flow import _load_stream, parse_entity_53, resolve_zone_stream_path, with_map_note_npcs

        entries = with_map_note_npcs(zone_slug, _load_stream(resolve_zone_stream_path(zone_slug)))
    except (OSError, ValueError, KeyError):
        return {}, {}
    dids = created_dids_of(entries)
    positions: dict[bytes, tuple[float, float, float]] = {}
    for entry in entries:
        for hh, dh in entry.get("pieces", []):
            header = bytes.fromhex(hh)
            if header[:3] != b"\x03\x00\x02" or header[13:14] != b"\x53":
                continue
            iid = header[5:13]
            if iid in dids and iid not in positions:
                move = parse_entity_53(bytes.fromhex(dh))
                if move is not None and "x" in move:
                    positions[iid] = (float(move["x"]), float(move["y"]), float(move["z"]))
    _STREAM_DIDS_CACHE[zone_slug] = (dids, positions)
    return dids, positions


@dataclass
class LiveZoneCombatState:
    """Tracks live player vitals, monster HP/death state, and sub-object sequence counters for a Zone session."""

    zone_slug: str
    player_name: str
    class_name: str = "Fighter"
    level: int = 1
    max_hp: int = 40
    hp: int = 40
    max_sp: int = 0
    sp: int = 0
    abilities: dict[str, int] = field(default_factory=lambda: {
        "STR": 14, "DEX": 14, "CON": 14, "INT": 12, "WIS": 10, "CHA": 10,
    })
    attack_bonus: int = 5
    weapon_damage_max: int = 8
    weapon_name: str = "Starter Longsword"
    player_ac: int = 15
    xp: int = 0
    gold: int = 0
    kills: int = 0
    # Per-account PANEL rates (each Co-Op player keeps their own).
    xp_rate: float = 1.0
    gold_rate: float = 1.0
    sub_seq_0440: int = 0x00AA
    sub_seq_0240: int = 0x00DC
    sub_seq_0340_05: int = 0x000D
    sub_seq_0400: int = 0x0100
    entity_seqs: dict[bytes, int] = field(default_factory=dict)
    entity_0300_seqs: dict[bytes, int] = field(default_factory=dict)
    msg_seq: int = 0x0800
    cell_id: int = 0x578C65DF
    pos_x: float = 48.0
    pos_y: float = 121.0
    pos_z: float = 208.5
    vel_x: float = 0.0
    vel_y: float = 0.0
    yaw_byte: int = 0xEA
    last_physics_tick: int = -1
    last_ack_tick: int = -1
    last_ack_wall: float = 0.0
    was_moving: bool = False
    last_attack_ts: float = 0.0
    equipped_weapon_iid: bytes = b""
    equipped_combat_style: int = COMBAT_STYLE_UNARMED
    equipped_ammo_iid: bytes = b""
    registered_items: dict[bytes, tuple[int, str]] = field(default_factory=dict)
    backpack_slots: dict[int, bytes] = field(default_factory=dict)
    backpack_capacity: int = 20
    item_prices: dict[bytes, int] = field(default_factory=dict)
    locked_items: set[bytes] = field(default_factory=set)
    active_buffs: dict[str, ActiveBuff] = field(default_factory=dict)
    spell_cooldowns: dict[int, float] = field(default_factory=dict)
    last_regen_ts: float = 0.0
    store_items_delivered: int = 0
    # (action_did, item_iid, action_ts) -> wall time first seen; used to drop the client's resends.
    processed_equip_keys: dict[tuple[int, bytes, bytes], float] = field(default_factory=dict)
    next_backpack_slot: int = 5
    monsters: dict[bytes, LiveMonster] = field(default_factory=dict)
    recent_kills: list[bytes] = field(default_factory=list)  # drained by the quest script runner
    life_state: int = 4  # LIFE_ALIVE
    dead_until: float = 0.0
    last_tick_now: float = 0.0
    spawn_names: dict[bytes, tuple[int, str]] = field(default_factory=dict)
    spawn_pos: dict[bytes, tuple[float, float, float]] = field(default_factory=dict)
    # Objects and NPCs a quest step uses or talks to (levers, doors, Cellimas...): never monsters.
    quest_friendly: set[bytes] = field(default_factory=set)
    # Enhancement ranks trained this session (template DIDs) and action points spent on them.
    enh_owned: set[int] = field(default_factory=set)
    enh_costs: dict[int, int] = field(default_factory=dict)
    ap_spent: int = 0
    class_did: int = 0
    # Items being used (progress bar running): (finish time, item iid)
    pending_uses: list = field(default_factory=list)
    # Skill uses on objects in progress: (finish time, object iid, SkillUse); objects disabled so far
    pending_skill_uses: list = field(default_factory=list)
    disabled_objects: set = field(default_factory=set)
    weapon_did: int = 0
    deaths: int = 0
    actions: ActionPlayer = field(default_factory=ActionPlayer)
    broken: set = field(default_factory=set)
    last_client_action: dict = field(default_factory=dict)  # action DID -> wall time (drops the client's resends)
    # Zone physics-reply template + the real server's recorded (room, x, y, z) path for this zone
    pos_flags: int = 0
    pos_extra: Optional[bytes] = None
    room: Optional[int] = None
    ack_contact: Optional[int] = None
    ack_ground_trailer: Optional[bytes] = None
    ack_move_trailer: Optional[bytes] = None
    path_samples: list = field(default_factory=list)
    # Jump state (see JUMP_* constants)
    airborne: bool = False
    water: Optional[WaterVolume] = None
    swimming: bool = False
    active_ladder: Optional[Ladder] = None
    swim_vz: float = 0.0
    breath_deadline: Optional[float] = None
    vel_z: float = 0.0
    jump_apex_z: float = 0.0
    last_jump_tick: int = -1
    jump_start_z: float = 0.0
    jump_sig_prev: bool = False
    terrain: Optional[object] = None  # terrain.ZoneTerrain when the zone's real ground is available
    dungeon: Optional[object] = None  # cellmesh.ZoneDungeon when the dungeon's room floors are available
    ground_samples: list = field(default_factory=list)  # (landblock, x, y, z) the real server reported
    stealth_active: bool = False
    defensive_fighting: bool = False
    ammo_count: int = 0
    discovered_secrets: set = field(default_factory=set)
    entity_channels: dict = field(default_factory=dict)
    active_combat_style: int = COMBAT_STYLE_UNARMED
    weapon_two_handed: bool = False
    weapon_finesse: bool = False
    weapon_enhancement: int = 0
    action_toggle_counter: int = 0
    next_effect_id: int = 1
    stealth_effect_id: int = 0
    difficulty: str = "normal"
    reaper_xp: int = 0
    reaper_points: int = 0
    bind_zone: str = "korthos_village"
    equipped_slots: dict[str, tuple[bytes, int, str]] = field(default_factory=dict)
    item_stacks: dict[bytes, int] = field(default_factory=dict)
    blocking_active: bool = False
    power_attack: bool = False
    precision_active: bool = False
    metamagic: set[str] = field(default_factory=set)
    trained_feats: list[str] = field(default_factory=list)
    trained_skills: dict[str, int] = field(default_factory=dict)
    patron_favor: dict[str, int] = field(default_factory=dict)
    active_chest_loot: dict[bytes, list[dict]] = field(default_factory=dict)
    tactical_cooldowns: dict[str, float] = field(default_factory=dict)
    spotted_hazards: set[bytes] = field(default_factory=set)
    triggered_traps: dict[bytes, float] = field(default_factory=dict)
    pending_fall_damage: int = 0
    pending_fall_height: float = 0.0
    # Objects the client was actually sent in this zone's stream (monsters that can notice you).
    streamed_iids: set = field(default_factory=set)
    player_iid: bytes = b""
    # Per-account server settings (PANEL): proximity aggro, and the current game's hit-chance formula.
    monster_aggro: bool = True
    modern_hit_chance: bool = False
    # Physical / magical resistance ratings against monster attacks and spells.
    prr: int = 0
    mrr: int = 0
    # Multiclassing, Enhancement/Destiny/Reaper trees, Augments, Past Lives, Wilderness Slayers & Hireling
    class_levels: dict[str, int] = field(default_factory=dict)
    trained_enh_nodes: dict[str, int] = field(default_factory=dict)
    trained_reaper_nodes: dict[str, int] = field(default_factory=dict)
    slotted_augments: dict[str, list[str]] = field(default_factory=dict)
    past_lives: dict[str, int] = field(default_factory=dict)
    wilderness_slayers: dict[str, int] = field(default_factory=dict)
    active_hireling: Optional[object] = None
    _applied_bonus_hp: int = 0
    _applied_bonus_sp: int = 0
    # Feats, Stances, Sentient Filigrees, & Cannith Crafting
    active_stances: set[str] = field(default_factory=set)
    sentient_filigrees: list[tuple[str, bool]] = field(default_factory=list)
    crafted_items: dict[str, dict] = field(default_factory=dict)
    # Full Class Spellbooks & Shrine Swapping
    known_spells: dict[str, list[str]] = field(default_factory=dict)
    prepared_spells: dict[str, list[str]] = field(default_factory=dict)
    shrine_swapping_ready: bool = False

    def alloc_effect_id(self) -> int:
        eid = self.next_effect_id
        self.next_effect_id = (self.next_effect_id + 1) & 0x7FFF or 1
        return eid

    def next_sub_seq(self) -> int:
        """Next contiguous `04 40` player property-delta sub-channel sequence number."""
        v = self.sub_seq_0440
        self.sub_seq_0440 = (self.sub_seq_0440 + 1) & 0xFFFF or 1
        return v

    def next_chat_seq(self) -> int:
        """Next contiguous `02 40` server RPC/chat sub-channel sequence number."""
        v = self.sub_seq_0240
        self.sub_seq_0240 = (self.sub_seq_0240 + 1) & 0xFFFF or 1
        return v

    def next_physics_seq(self) -> int:
        """Next contiguous `03 40 05` server physics-ACK sequence number."""
        v = self.sub_seq_0340_05
        self.sub_seq_0340_05 = (self.sub_seq_0340_05 + 1) & 0xFFFF or 1
        return v

    def next_entity_seq(self, entity_iid: Optional[bytes] = None) -> int:
        """Next contiguous `04 00` entity property-delta sequence number for `entity_iid`.

        Each entity has its own ordered channel. In every capture an entity's first update after it is
        created is #0, so an entity the zone stream never updated starts at 0 (starting at 1 made the
        client wait forever for #0, e.g. monster HP/death updates never showed).
        """
        if entity_iid is not None and len(entity_iid) >= 8:
            key = entity_iid[:8]
            v = self.entity_seqs.get(key, 0)
            self.entity_seqs[key] = (v + 1) & 0xFFFF or 1
            return v
        v = self.sub_seq_0400
        self.sub_seq_0400 = (self.sub_seq_0400 + 1) & 0xFFFF or 1
        return v

    def next_entity_0300_seq(self, entity_iid: bytes) -> int:
        """Next contiguous `03 00 02` entity transform/attach sequence number for `entity_iid`.

        Separate from the `04 00` property channel. Like it, an entity the zone stream never moved
        starts at #0 (live: most monsters' first movement update is #0).
        """
        key = entity_iid[:8]
        v = self.entity_0300_seqs.get(key, 0)
        self.entity_0300_seqs[key] = (v + 1) & 0xFFFF or 1
        return v

    def register_item(
        self,
        item_iid: bytes,
        item_did: int,
        name: str = "",
        *,
        slot_id: Optional[int] = None,
        price: int = 0,
    ) -> None:
        """Record an inventory item's entity DID, display name, backpack slot, and base price."""
        if len(item_iid) >= 8 and item_did:
            key = item_iid[:8]
            self.registered_items[key] = (int(item_did), str(name or ""))
            if price > 0:
                self.item_prices[key] = int(price)
            if slot_id is not None:
                self.backpack_slots[int(slot_id)] = key

    def _alloc_backpack_slot(self, item_iid: Optional[bytes] = None) -> int:
        cap = max(16, int(self.backpack_capacity or 20))
        for offset in range(cap):
            slot = SLOT_BACKPACK_BASE | (5 + offset)
            if slot not in self.backpack_slots:
                if item_iid is not None and len(item_iid) >= 8:
                    self.backpack_slots[slot] = item_iid[:8]
                self.next_backpack_slot = 5 + ((offset + 1) % cap)
                return slot
        slot_num = self.next_backpack_slot
        self.next_backpack_slot = 5 + ((self.next_backpack_slot - 4) % cap)
        slot = SLOT_BACKPACK_BASE | slot_num
        if item_iid is not None and len(item_iid) >= 8:
            self.backpack_slots[slot] = item_iid[:8]
        return slot

    def inventory_lines(self) -> list[str]:
        """Human-readable summary of equipped gear, gold, and backpack items for `!inv`."""
        lines = [
            f"[Inventory] Gold: {self.gold} gp | Equipped: {self.weapon_name} "
            f"| Backpack: {len(self.registered_items)}/{self.backpack_capacity}"
        ]
        if not self.registered_items:
            lines.append("[Inventory] Your backpack has no tracked offline items yet (buy with !shop / !buy).")
            return lines
        slot_by_iid = {iid: slot for slot, iid in self.backpack_slots.items()}
        for idx, (iid, (did, name)) in enumerate(self.registered_items.items(), 1):
            tag = " [EQUIPPED]" if iid in (self.equipped_weapon_iid[:8], self.equipped_ammo_iid[:8]) else ""
            slot = slot_by_iid.get(iid)
            slot_str = f"slot {slot & 0xFF}" if slot is not None else f"#{idx}"
            base_price = self.item_prices.get(iid, 10)
            sell_val = max(1, base_price // 2)
            label = name or f"Item 0x{did:08X}"
            lines.append(f"  {idx}. {label} ({slot_str}, sell {sell_val} gp){tag}")
        return lines

    def inventory_snapshot(self) -> list[dict]:
        """Export current tracked backpack items for SQLite persistence."""
        slot_by_iid = {iid: slot for slot, iid in self.backpack_slots.items()}
        out: list[dict] = []
        for iid, (did, name) in self.registered_items.items():
            eq = ""
            if iid == self.equipped_weapon_iid[:8]:
                eq = "main_hand"
            elif iid == self.equipped_ammo_iid[:8]:
                eq = "ammo"
            out.append(
                {
                    "item_iid": iid,
                    "item_did": int(did),
                    "name": str(name or ""),
                    "slot_id": int(slot_by_iid.get(iid, 0)),
                    "price": int(self.item_prices.get(iid, 0)),
                    "equipped_slot": eq,
                }
            )
        return out

    def find_backpack_item(self, query: str) -> Optional[tuple[bytes, int, str, int]]:
        """Find a non-equipped registered item by 1-based index or name substring.

        Returns `(item_iid, item_did, item_name, base_price)` or None if not found / equipped.
        """
        q = (query or "").strip().lower()
        if not q:
            return None
        items = list(self.registered_items.items())
        chosen: Optional[tuple[bytes, tuple[int, str]]] = None
        if q.isdigit():
            idx = int(q) - 1
            if 0 <= idx < len(items):
                chosen = items[idx]
        else:
            for pair in items:
                if q in (pair[1][1] or "").lower():
                    chosen = pair
                    break
        if chosen is None:
            return None
        iid, (did, name) = chosen
        if iid in (self.equipped_weapon_iid[:8], self.equipped_ammo_iid[:8]) or iid in self.locked_items:
            return None
        return iid, did, (name or f"Item 0x{did:08X}"), self.item_prices.get(iid, 10)

    def discard_backpack_item(self, iid: bytes) -> None:
        self.registered_items.pop(iid, None)
        self.item_prices.pop(iid, None)
        for slot, siid in list(self.backpack_slots.items()):
            if siid == iid:
                self.backpack_slots.pop(slot)

    def remove_backpack_item(self, query: str) -> Optional[tuple[bytes, int, str, int]]:
        item = self.find_backpack_item(query)
        if item is not None:
            self.discard_backpack_item(item[0])
        return item

    def entity_channel_for(self, item_iid: bytes) -> int:
        """Sub-object channel for entity updates (`1` = zone-stream item e.g. Heart of Wood, `2` = delivered)."""
        key = item_iid[:8]
        return self.entity_channels.get(key, 2 if key in self.registered_items else 1)

    def move_item_slot(self, item_iid: bytes, dest_slot: int) -> list[bytes]:
        """Move `item_iid` to `dest_slot` (from `Container.move_item` 0x8412/0x11) and emit live S->C updates."""
        from .quest_rewards import build_rpc_sub_object
        from .store_delivery import PROP_CONTAINER_SLOT, item_sub_object
        from .wire_properties import encode_prop_id

        key = item_iid[:8]
        # Free any previous slot held by this item; swap if another item already sits in dest_slot
        old_slot: Optional[int] = None
        for slot, siid in list(self.backpack_slots.items()):
            if siid == key:
                old_slot = slot
                self.backpack_slots.pop(slot, None)
                break
        displaced = self.backpack_slots.get(int(dest_slot))
        self.backpack_slots[int(dest_slot)] = key
        subs: list[bytes] = [
            build_rpc_sub_object(self.next_chat_seq(), 0x8B9C, 0x04, b"\x00\x00\x00\x00"),
            item_sub_object(
                self.next_entity_seq(key),
                key,
                b"\x5f",
                b"\x00" + encode_prop_id(PROP_CONTAINER_SLOT) + struct.pack("<I", int(dest_slot) & 0xFFFFFFFF),
                channel=self.entity_channel_for(key),
            ),
        ]
        if displaced is not None and displaced != key:
            swap_slot = old_slot if old_slot is not None else self._alloc_backpack_slot(displaced)
            self.backpack_slots[swap_slot] = displaced
            subs.append(
                item_sub_object(
                    self.next_entity_seq(displaced),
                    displaced,
                    b"\x5f",
                    b"\x00" + encode_prop_id(PROP_CONTAINER_SLOT) + struct.pack("<I", int(swap_slot) & 0xFFFFFFFF),
                    channel=self.entity_channel_for(displaced),
                )
            )
        subs.append(build_rpc_sub_object(self.next_chat_seq(), 0x83A1, 0x07, struct.pack("<I", 0x70003559)))
        return subs

    def set_item_locked(self, item_iid: bytes, locked: bool) -> list[bytes]:
        """Lock/unlock `item_iid` (`TimedUse.set_item_locked` 0x879E/0x01) using verified live properties:
        `Usage_Secured` (0x10002FF1) + `Icon@Target.m_didOverLayer` (0x10001D22 = 0x4100BE77 padlock)."""
        from .store_delivery import item_sub_object
        from .wire_properties import encode_prop_id

        PROP_USAGE_SECURED = 0x10002FF1
        PROP_ICON_OVERLAYER = 0x10001D22
        PADLOCK_ICON_DID = 0x4100BE77

        key = item_iid[:8]
        ch = self.entity_channel_for(key)
        if locked:
            self.locked_items.add(key)
        else:
            self.locked_items.discard(key)
        subs = [
            item_sub_object(
                self.next_entity_seq(key),
                key,
                b"\x5f",
                b"\x00" + encode_prop_id(PROP_USAGE_SECURED) + (b"\x01" if locked else b"\x00"),
                channel=ch,
            ),
            item_sub_object(
                self.next_entity_seq(key),
                key,
                b"\x5f",
                b"\x00" + encode_prop_id(PROP_ICON_OVERLAYER) + struct.pack("<I", PADLOCK_ICON_DID if locked else 0),
                channel=ch,
            ),
        ]
        return subs

    def sort_backpack_items(self) -> list[bytes]:
        """Compact and alphabetically sort non-equipped backpack items (`Container.sort_inventory` 0x8412/0x41)."""
        from .quest_rewards import build_rpc_sub_object
        from .store_delivery import item_sub_object
        from .wire_properties import encode_prop_id

        equipped = {self.equipped_weapon_iid[:8], self.equipped_ammo_iid[:8]}
        sortable = [
            (iid, (name or f"Item 0x{did:08X}").lower())
            for iid, (did, name) in self.registered_items.items()
            if iid not in equipped
        ]
        sortable.sort(key=lambda pair: pair[1])
        self.backpack_slots.clear()
        subs: list[bytes] = [
            build_rpc_sub_object(self.next_chat_seq(), 0x8B9C, 0x04, b"\x00\x00\x00\x00"),
        ]
        for idx, (iid, _nm) in enumerate(sortable):
            slot = SLOT_BACKPACK_BASE | (5 + idx)
            self.backpack_slots[slot] = iid
            subs.append(
                item_sub_object(
                    self.next_entity_seq(iid),
                    iid,
                    b"\x5f",
                    b"\x00" + encode_prop_id(PROP_CONTAINER_SLOT) + struct.pack("<I", slot),
                    channel=self.entity_channel_for(iid),
                )
            )
        return subs

    def _stealth_prop_subs(self, active: bool) -> list[bytes]:
        """Exact `04 40`/`02 40` properties sent by live DDO when entering or leaving Stealth."""
        speed = 0.99 if active else 1.09
        speed_b = struct.pack("<f", speed)
        self.action_toggle_counter = (self.action_toggle_counter + 1) & 0x7F
        return [
            build_self_prop_sub_object(self.next_sub_seq(), PROP_MOVEMENT_SNEAK, b"\x01" if active else b"\x00"),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_STEALTH_LEVEL, struct.pack("<f", 1.0 if active else 0.0)),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_MOVEMENT_SPEED_MULT, speed_b),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_MOVEMENT_ACCEL_MULT, speed_b),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_AGENT_RUN_SPEED_MOD, speed_b),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_BEING_STEALTHY, b"\x01" if active else b"\x00"),
            build_private_prop_sub_object(self.next_chat_seq(), PROP_ACTION_TOGGLED, bytes([self.action_toggle_counter])),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_CURRENT_ACTION, b"\x00\x00\x00\x00"),
        ]

    def toggle_stealth(
        self,
        session: TurbineSession,
        player_iid: Optional[bytes] = None,
        *,
        enabled: Optional[bool] = None,
    ) -> list[bytes]:
        """Toggle stealth (`Movement_Sneak`, `StealthLevel`, `Being_Stealthy`, speed, and toggle counter)."""
        from .effect_bar import EFFECT_DID_SNEAKING, build_add_effect_sub, build_remove_effect_sub

        target = (not self.stealth_active) if enabled is None else bool(enabled)
        if target == self.stealth_active:
            return []
        self.stealth_active = target
        subs: list[bytes] = []
        if target and player_iid and ACTION_SNEAK in self.actions.library.templates:
            subs.extend(
                self._action_subs(
                    self.actions.start(ACTION_SNEAK, player_iid, self._action_where(), None, turbine_server_time())
                )
            )
        subs.extend(self._stealth_prop_subs(target))
        if target:
            self.stealth_effect_id = self.alloc_effect_id()
            subs.append(build_add_effect_sub(self.next_chat_seq(), EFFECT_DID_SNEAKING, self.stealth_effect_id, duration_sec=-1.0))
        elif self.stealth_effect_id:
            subs.append(build_remove_effect_sub(self.next_chat_seq(), self.stealth_effect_id))
            self.stealth_effect_id = 0
        state = "enabled (first hit adds +1d6 Sneak Attack)" if target else "disabled"
        subs.append(
            build_server_chat_sub_object(self.next_chat_seq(), self.next_msg_seq(), f"[Stealth] Sneak mode {state}.")
        )
        return [pack_combat_sub_objects(session, subs)]

    def toggle_defensive_fighting(
        self,
        session: TurbineSession,
        *,
        enabled: Optional[bool] = None,
    ) -> list[bytes]:
        """Toggle Defensive Fighting stance (+2 AC, -2 melee attack) with full client private properties."""
        target = (not self.defensive_fighting) if enabled is None else bool(enabled)
        if target == self.defensive_fighting:
            return []
        self.defensive_fighting = target
        self.action_toggle_counter = (self.action_toggle_counter + 1) & 0x7F
        flag_b = b"\x01" if target else b"\x00"
        subs = [
            build_private_prop_sub_object(self.next_chat_seq(), PROP_FEAT_DEFENSIVE_FIGHTING_ACTIVE, flag_b),
            build_private_prop_sub_object(self.next_chat_seq(), PROP_ACTION_TOGGLED, bytes([self.action_toggle_counter])),
            build_private_prop_sub_object(self.next_chat_seq(), PROP_FEAT_DEFENSIVE_STANCE_ACTIVE, flag_b),
            build_private_prop_sub_object(
                self.next_chat_seq(), PROP_EFFECT_AC_ADJUSTMENT, struct.pack("<f", 0.05 if target else 0.0)
            ),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_CURRENT_ACTION, b"\x00\x00\x00\x00"),
            build_server_chat_sub_object(
                self.next_chat_seq(),
                self.next_msg_seq(),
                f"[Stance] Defensive Fighting {'enabled (+2 AC -> ' + str(self.effective_ac()) + ', -2 melee attack)' if target else 'disabled'}.",
            ),
        ]
        return [pack_combat_sub_objects(session, subs)]

    def search_bonus(self, now: Optional[float] = None) -> int:
        """Player Search skill modifier (`INT mod + class ranks`)."""
        int_mod = (self.effective_ability("INT", now) - 10) // 2
        trained = _ARCHETYPE_BASE.get(self.class_name, self.class_name) in ("Rogue", "Artificer", "Ranger", "Dark Hunter")
        ranks = (self.level + 3) if trained else max(1, self.level // 2)
        return ranks + int_mod

    def perform_search(
        self,
        session: TurbineSession,
        player_iid: bytes,
        rng: Optional[random.Random] = None,
    ) -> list[bytes]:
        """Run the Search skill (`0x700001A5`): roll d20 + Search bonus and reveal nearby secret doors/traps."""
        r = rng or random
        roll = r.randint(1, 20)
        bonus = self.search_bonus()
        total = roll + bonus
        subs: list[bytes] = []
        act = self.actions.library.resolve(ACTION_SEARCH, self.combat_style(), 0)
        if act is not None:
            subs.extend(
                self._action_subs(
                    self.actions.start(act, player_iid, self._action_where(), None, turbine_server_time())
                )
            )
        found: list[str] = []
        for iid, (_did, raw_name) in self.spawn_names.items():
            nm = (raw_name or "").strip()
            low = nm.lower()
            if iid not in self.discovered_secrets and any(k in low for k in ("secret", "trap", "control box", "hidden")):
                if total >= 12:
                    self.discovered_secrets.add(iid)
                    found.append(nm)
        if found:
            msg = f"[Search] Roll {roll}+{bonus}={total}: You notice {', '.join(found[:3])}!"
        else:
            msg = f"[Search] Roll {roll}+{bonus}={total}: You search the area carefully."
        subs.append(build_server_chat_sub_object(self.next_chat_seq(), self.next_msg_seq(), msg))
        return [pack_combat_sub_objects(session, subs)]

    def use_healing_potion(
        self,
        session: TurbineSession,
        item_iid: bytes,
        rng: Optional[random.Random] = None,
    ) -> list[bytes]:
        """Drink a healing/SP/buff/restoration potion or scroll from the backpack (decrementing stacks)."""
        if self.life_state != LIFE_ALIVE:
            return []
        key = item_iid[:8]
        if key in getattr(self, "item_effects", {}):
            return []
        info = self.registered_items.get(key)
        if info is None:
            return []
        _did, name = info
        low = (name or "").lower()
        if any(bad in low for bad in ("xp", "experience", "sovereign")):
            return []
        if not any(k in low for k in ("potion", "cure", "heal", "elixir", "mnemonic", "mana", "restoration", "scroll")):
            return []
        r = rng or random
        subs: list[bytes] = []
        now = time.time()
        msg = ""

        if "mnemonic" in low or "mana" in low or "spell point" in low:
            if self.max_sp <= 0:
                return []
            sp_gain = r.randint(15, 35) if "major" in low else r.randint(8, 20)
            old_sp = self.sp
            self.sp = min(self.max_sp, self.sp + sp_gain)
            subs.append(build_self_prop_sub_object(self.next_sub_seq(), PROP_SPELL_POINTS, encode_signed_int32_wire(self.sp)))
            msg = f"[Item] You drink {name} and recover +{self.sp - old_sp} SP (SP {self.sp}/{self.max_sp})."
        elif "restoration" in low or "remove curse" in low or "neutralize poison" in low or "remove disease" in low:
            heal = r.randint(4, 12)
            self.hp = min(self.max_hp, self.hp + heal)
            subs.append(build_self_prop_sub_object(self.next_sub_seq(), PROP_HIT_POINTS, encode_signed_int32_wire(self.hp)))
            msg = f"[Item] You use {name}, cleansing ailments and restoring {heal} HP (HP {self.hp}/{self.max_hp})."
        else:
            buff_hit = _match_buff_spell_typed(low)
            if buff_hit is not None:
                from .effect_bar import build_add_effect_sub, effect_did_for_buff

                stat, bonus, dur, btype = buff_hit
                edid = effect_did_for_buff(low) or 0
                eid = self.alloc_effect_id() if edid else 0
                self.apply_buff(name, stat, bonus, dur, now=now, effect_id=eid, effect_did=edid, bonus_type=btype)
                if edid and eid:
                    subs.append(build_add_effect_sub(self.next_chat_seq(), edid, eid, duration_sec=dur, applied_at=turbine_server_time()))
                msg = f"[Item] You use {name}: +{bonus} {stat.upper()} ({btype}) for {int(dur)}s (AC {self.effective_ac(now)})."
            else:
                from .live_rules import parse_difficulty

                if "critical" in low:
                    healed = sum(r.randint(1, 8) for _ in range(4)) + 7
                elif "serious" in low:
                    healed = sum(r.randint(1, 8) for _ in range(3)) + 5
                elif "moderate" in low:
                    healed = sum(r.randint(1, 8) for _ in range(2)) + 3
                elif "heal" in low and "light" not in low:
                    healed = max(40, self.max_hp // 2)
                else:
                    healed = r.randint(1, 8) + 1
                diff = parse_difficulty(self.difficulty)
                healed = max(1, int(round(healed * diff.self_heal_mult)))
                old_hp = self.hp
                self.hp = min(self.max_hp, self.hp + healed)
                gained = self.hp - old_hp
                reaper_note = f" [Reaper x{diff.self_heal_mult:.2f}]" if diff.reaper_skulls > 0 else ""
                subs.append(build_self_prop_sub_object(self.next_sub_seq(), PROP_HIT_POINTS, encode_signed_int32_wire(self.hp)))
                msg = f"[Item] You drink {name} and recover +{gained} HP (rolled {healed}, HP {self.hp}/{self.max_hp}).{reaper_note}"

        if key in self.item_stacks:
            self.item_stacks[key] = max(0, int(self.item_stacks[key]) - 1)
            if self.item_stacks[key] == 0:
                self.item_stacks.pop(key, None)
                self.discard_backpack_item(key)
                from .store_delivery import remove_item_sub_object

                subs.append(remove_item_sub_object(self, key))
                msg += " (Last charge consumed.)"

        subs.append(build_server_chat_sub_object(self.next_chat_seq(), self.next_msg_seq(), msg))
        return [pack_combat_sub_objects(session, subs)]

    def sell_item(self, query: str, haggle_bonus: int = 0) -> Optional[tuple[bytes, str, int]]:
        """Sell a non-equipped registered item by 1-based index or name substring.

        Returns `(item_iid, item_name, gold_earned)` or None if not found / equipped.
        """
        removed = self.remove_backpack_item(query)
        if removed is None:
            return None
        iid, _did, name, base_price = removed
        if haggle_bonus > 0:
            from .skills import haggle_sell_price

            payout = haggle_sell_price(base_price, haggle_bonus)
        else:
            payout = max(1, base_price // 2)
        self.gold += payout
        return iid, name, payout

    def _equipped_item_buffs(self) -> list[tuple[str, str, int]]:
        """Collect `(stat, bonus_type, value)` bonuses from equipped gear, crafted gear, & named sets."""
        from .gear_sets_engine import compute_named_set_bonuses
        from .live_rules import lookup_item_rules

        out: list[tuple[str, str, int]] = []
        eq_names: list[str] = []
        for _slot_name, (_iid, _did, nm) in self.equipped_slots.items():
            if not nm:
                continue
            eq_names.append(nm)
            crafted = self.crafted_items.get(nm)
            if crafted is not None:
                out.extend((str(s), str(b), int(v)) for s, b, v in crafted.get("buffs", ()))
                continue
            ir = lookup_item_rules(nm)
            if ir is not None:
                out.extend(ir.buffs)
        if eq_names:
            set_buffs, _active_sets = compute_named_set_bonuses(eq_names)
            out.extend(set_buffs)
        return out

    def _class_levels_map(self) -> dict[str, int]:
        if self.class_levels:
            return {c: int(l) for c, l in self.class_levels.items() if int(l) > 0}
        return {self.class_name: min(20, max(1, int(self.level)))}

    def class_split_display(self) -> str:
        from .live_rules import format_class_split

        return format_class_split(self._class_levels_map(), self.class_name, self.level)

    def _all_passive_bonuses(self) -> dict[str, list[tuple[str, int]]]:
        """Merge gear, named sets, augments, filigrees, feats, stances, enhancements/destinies, reaper, past lives, favor."""
        from .enhancement_engine import compute_enhancement_bonuses, compute_reaper_bonuses
        from .feat_stance_engine import compute_feat_bonuses, compute_stance_bonuses
        from .gear_sets_engine import compute_filigree_bonuses
        from .live_rules import compute_past_life_bonuses, lookup_augment_rules, patron_favor_bonuses

        out: dict[str, list[tuple[str, int]]] = {}
        for stat, btype, val in self._equipped_item_buffs():
            out.setdefault(stat, []).append((btype, val))
        for _slot_k, aug_names in (self.slotted_augments or {}).items():
            for anm in aug_names:
                ar = lookup_augment_rules(anm)
                if ar is not None:
                    for stat, btype, val in ar.bonuses:
                        out.setdefault(stat, []).append((btype, val))
        fil_bon = compute_filigree_bonuses(self.sentient_filigrees)[0] if self.sentient_filigrees else {}
        for src in (
            compute_enhancement_bonuses(self.trained_enh_nodes) if self.trained_enh_nodes else {},
            compute_reaper_bonuses(self.trained_reaper_nodes) if self.trained_reaper_nodes else {},
            compute_past_life_bonuses(self.past_lives) if self.past_lives else {},
            patron_favor_bonuses(self.patron_favor) if self.patron_favor else {},
            compute_feat_bonuses(self.trained_feats, self.level) if self.trained_feats else {},
            compute_stance_bonuses(self.active_stances) if self.active_stances else {},
            fil_bon,
        ):
            for stat, vals in src.items():
                out.setdefault(stat, []).extend(vals)
        return out

    def effective_prr(self) -> int:
        from .live_rules import stack_bonuses

        passive = self._all_passive_bonuses()
        return max(0, int(self.prr) + stack_bonuses(passive.get("prr", ())))

    def effective_mrr(self) -> int:
        from .live_rules import stack_bonuses

        passive = self._all_passive_bonuses()
        return max(0, int(self.mrr) + stack_bonuses(passive.get("mrr", ())))

    def effective_fortification(self) -> int:
        from .live_rules import stack_bonuses

        passive = self._all_passive_bonuses()
        return max(0, stack_bonuses(passive.get("fortification", ())))

    def effective_spell_power(self, element: str = "") -> int:
        from .live_rules import stack_bonuses

        passive = self._all_passive_bonuses()
        bonuses = list(passive.get("spellpower", ())) + list(passive.get("spell_power", ()))
        if element:
            bonuses.extend(passive.get(f"spellpower_{element.lower()}", ()))
        return max(0, stack_bonuses(bonuses))

    def effective_fort_bypass(self) -> int:
        from .live_rules import stack_bonuses

        passive = self._all_passive_bonuses()
        return max(0, (25 if self.precision_active else 0) + stack_bonuses(passive.get("fort_bypass", ())))

    def effective_dr_bypasses(self) -> set[str]:
        from .live_rules import lookup_augment_rules, lookup_item_rules

        ir = lookup_item_rules(self.weapon_name)
        bypasses = {b.lower() for b in (ir.dr_bypass if ir else ())}
        if self.weapon_enhancement > 0:
            bypasses.add("magic")
        for _sk, augs in (self.slotted_augments or {}).items():
            for anm in augs:
                ar = lookup_augment_rules(anm)
                if ar is not None:
                    bypasses.update(b.lower() for b in ar.dr_bypass)
        return bypasses

    def recalculate_vitals(self) -> None:
        """Apply exact delta of passive HP/SP bonuses from gear, enhancements, reaper, augments, favor, past lives."""
        from .live_rules import stack_bonuses

        passive = self._all_passive_bonuses()
        new_hp = stack_bonuses(passive.get("hp", ()))
        new_sp = stack_bonuses(passive.get("sp", ()))
        dhp = new_hp - self._applied_bonus_hp
        dsp = new_sp - self._applied_bonus_sp
        if dhp:
            self.max_hp = max(self.level, self.max_hp + dhp)
            self.hp = max(1 if self.life_state == LIFE_ALIVE else 0, min(self.max_hp, self.hp + max(0, dhp)))
            self._applied_bonus_hp = new_hp
        if dsp and (self.max_sp > 0 or new_sp > 0):
            self.max_sp = max(0, self.max_sp + dsp)
            self.sp = max(0, min(self.max_sp, self.sp + max(0, dsp)))
            self._applied_bonus_sp = new_sp

    def _equipped_armor_and_shield(self) -> tuple[int, int, Optional[int], bool]:
        """Return `(armor_bonus, shield_bonus, max_dex_bonus, wearing_armor)` from equipped gear."""
        from .live_rules import lookup_item_rules

        armor_b = 0
        shield_b = 0
        max_dex: Optional[int] = None
        wearing = False
        if "armor" in self.equipped_slots:
            ir = lookup_item_rules(self.equipped_slots["armor"][2])
            if ir is not None:
                armor_b = max(0, ir.armor_bonus)
                max_dex = ir.max_dex_bonus
                wearing = armor_b > 0
        if "weapon2" in self.equipped_slots:
            ir = lookup_item_rules(self.equipped_slots["weapon2"][2])
            if ir is not None and ir.shield_bonus > 0:
                shield_b = ir.shield_bonus
        return armor_b, shield_b, max_dex, wearing

    def saving_throw_bonus(self, kind: str, now: Optional[float] = None) -> int:
        """Player Fortitude / Reflex / Will saving throw bonus using real class tables, feats & Divine Grace."""
        from .feat_stance_engine import feat_combat_modifiers
        from .live_rules import multiclass_divine_grace, multiclass_save_bonus, stack_bonuses

        now = time.time() if now is None else now
        k = (kind or "fortitude").lower()
        ab_key = {"fortitude": "CON", "reflex": "DEX", "will": "WIS"}.get(k, "CON")
        ab_mod = (self.effective_ability(ab_key, now) - 10) // 2
        fmods = feat_combat_modifiers(self.trained_feats) if self.trained_feats else {}
        if k == "reflex" and fmods.get("insightful_reflexes"):
            ab_mod = max(ab_mod, (self.effective_ability("INT", now) - 10) // 2)
        if k == "will" and fmods.get("force_of_personality"):
            ab_mod = max(ab_mod, (self.effective_ability("CHA", now) - 10) // 2)
        cmap = self._class_levels_map()
        base = multiclass_save_bonus(cmap, k, self.level)
        cha_mod = (self.effective_ability("CHA", now) - 10) // 2
        grace = multiclass_divine_grace(cmap, cha_mod)
        typed_bonuses: list[tuple[str, int]] = [
            (b.bonus_type, b.bonus)
            for b in self.active_buffs.values()
            if b.stat in (k, "saves", "attack") and b.expires_at > now
        ]
        passive = self._all_passive_bonuses()
        typed_bonuses.extend(passive.get(k, ()))
        typed_bonuses.extend(passive.get("saves", ()))
        return rules.saving_throw(base, ab_mod, feat=grace, effect=stack_bonuses(typed_bonuses))

    def roll_saving_throw(
        self, kind: str, dc: int, rng: Optional[random.Random] = None, now: Optional[float] = None
    ) -> tuple[bool, int, int]:
        """Roll `d20 + save_bonus` vs `dc`. Returns `(passed, d20_roll, total)`."""
        r = rng or random
        roll = r.randint(1, 20)
        bonus = self.saving_throw_bonus(kind, now)
        total = roll + bonus
        passed = roll == 20 or (roll != 1 and total >= dc)
        return passed, roll, total

    def spell_dc(self, spell_level: int = 1, now: Optional[float] = None) -> int:
        from .live_rules import stack_bonuses

        now = time.time() if now is None else now
        cast_mod = max(
            (self.effective_ability("INT", now) - 10) // 2,
            (self.effective_ability("WIS", now) - 10) // 2,
            (self.effective_ability("CHA", now) - 10) // 2,
        )
        dc_bonus = stack_bonuses(self._all_passive_bonuses().get("spell_dc", ()))
        return 10 + max(1, int(spell_level)) + max(0, cast_mod) + dc_bonus

    def level_up_summary(self) -> str:
        from .enhancements import total_action_points
        from .live_rules import EPIC_XP_TABLE, MAX_CHARACTER_LEVEL

        ap_total = total_action_points(self.level)
        ap_free = max(0, ap_total - self.ap_spent)
        if self.level >= MAX_CHARACTER_LEVEL:
            return f"Level {MAX_CHARACTER_LEVEL} {self.class_name} (Max Level | XP {self.xp} | AP {ap_free}/{ap_total})"
        next_xp = EPIC_XP_TABLE[self.level]
        needed = max(0, next_xp - self.xp)
        tier = "Legendary" if self.level >= 30 else ("Epic" if self.level >= 20 else "Heroic")
        ready = "READY TO ADVANCE (!levelup)" if needed == 0 else f"{needed} XP to Level {self.level + 1}"
        return f"Level {self.level} {self.class_name} [{tier}] ({ready} | AP {ap_free}/{ap_total})"

    def effective_ability(self, key: str, now: Optional[float] = None) -> int:
        from .live_rules import stack_bonuses

        now = time.time() if now is None else now
        base = int(self.abilities.get(key.upper(), 10))
        low = key.lower()
        bonuses: list[tuple[str, int]] = [
            (b.bonus_type, b.bonus) for b in self.active_buffs.values() if b.stat == low and b.expires_at > now
        ]
        bonuses.extend(self._all_passive_bonuses().get(low, ()))
        return base + stack_bonuses(bonuses)

    def effective_ac(self, now: Optional[float] = None) -> int:
        from .live_rules import stack_bonuses

        now = time.time() if now is None else now
        armor_b, shield_b, max_dex, wearing = self._equipped_armor_and_shield()
        dex_delta = (self.effective_ability("DEX", now) - self.abilities.get("DEX", 10)) // 2
        ac_bonuses: list[tuple[str, int]] = [
            (b.bonus_type, b.bonus) for b in self.active_buffs.values() if b.stat == "ac" and b.expires_at > now
        ]
        passive = self._all_passive_bonuses()
        for pk in ("natural", "deflection", "ac"):
            ac_bonuses.extend(passive.get(pk, ()))
        buff_total = stack_bonuses(ac_bonuses)
        stance_ac = (2 if self.defensive_fighting else 0) + (2 if self.blocking_active else 0)
        if wearing or shield_b > 0:
            base_dex = max(0, (self.effective_ability("DEX", now) - 10) // 2)
            eff_dex = rules.capped_dex_bonus(base_dex, max_dex, wearing=wearing)
            arm = rules.armour_bonus(0, armour=armor_b, wearing=wearing)
            shd = rules.shield_bonus(0, item=shield_b, wearing=shield_b > 0)
            return rules.armour_class(armour=arm, shield=shd, dex=eff_dex, misc=buff_total + stance_ac)
        return self.player_ac + buff_total + max(0, dex_delta) + stance_ac

    def apply_buff(
        self,
        name: str,
        stat: str,
        bonus: int,
        duration_sec: float,
        now: Optional[float] = None,
        *,
        effect_id: int = 0,
        effect_did: int = 0,
        bonus_type: str = "untyped",
    ) -> ActiveBuff:
        now = time.time() if now is None else now
        prev = self.active_buffs.get(name.lower())
        eid = effect_id or (prev.effect_id if prev is not None else 0)
        edid = effect_did or (prev.effect_did if prev is not None else 0)
        buff = ActiveBuff(
            name=name, stat=stat, bonus=bonus, expires_at=now + duration_sec,
            effect_id=eid, effect_did=edid, bonus_type=bonus_type,
        )
        self.active_buffs[name.lower()] = buff
        return buff

    def prune_expired_buffs(self, now: float) -> list[ActiveBuff]:
        expired = [b for b in self.active_buffs.values() if b.expires_at <= now]
        for b in expired:
            self.active_buffs.pop(b.name.lower(), None)
        return expired

    def buff_lines(self, now: Optional[float] = None) -> list[str]:
        now = time.time() if now is None else now
        active = [b for b in self.active_buffs.values() if b.expires_at > now]
        if not active:
            return ["[Buffs] No active timed buffs."]
        out = [f"[Buffs] Active ({len(active)}) | Effective AC {self.effective_ac(now)}:"]
        for b in active:
            rem = max(0, int(b.expires_at - now))
            out.append(f"  - {b.name}: +{b.bonus} {b.stat.upper()} ({rem}s left)")
        return out

    # ------------------------------------------------------------------ physics replies & rooms

    def _ack75(self, client_tick: int, vx: float = 0.0, vy: float = 0.0) -> bytes:
        """Physics reply for the current position, in this zone's own format (room for dungeons)."""
        return build_physics_ack_75_sub_object(
            seq_0340_05=self.next_physics_seq(),
            client_tick=client_tick,
            cell_id=self.cell_id,
            x=self.pos_x,
            y=self.pos_y,
            z=self.pos_z,
            yaw_byte=self.yaw_byte,
            vx=vx,
            vy=vy,
            pos_flags=self.pos_flags,
            room=self.room,
            pos_extra=self.pos_extra,
            contact=self.ack_contact,
            ground_trailer=self._life_trailer(self.ack_ground_trailer, _PHYSICS_75_GROUND_TRAILER[1:]),
            move_trailer=self._life_trailer(self.ack_move_trailer, _PHYSICS_75_MOVING_TRAILER),
            vz=self.vel_z if self.airborne else None,
            fall_from_z=self.jump_apex_z if self.airborne else None,
            swim_vz=self.swim_vz if self.swimming or self.active_ladder else None,
            ladder_iid=self.active_ladder.iid if self.active_ladder else None,
        )

    @property
    def climbing(self) -> bool:
        return self.active_ladder is not None

    def _climb_step(self, move_byte: int, seconds: float) -> bool:
        ladder = self.active_ladder
        assert ladder is not None
        fwd, _ = decode_c2s_move_byte(move_byte)
        z = max(ladder.bottom_z, min(ladder.top_z, self.pos_z + fwd * CLIMB_SPEED * seconds))
        self.swim_vz = (z - self.pos_z) / seconds
        self.pos_z = z
        if z >= ladder.top_z and fwd > 0:
            self.active_ladder = None
            self.swim_vz = 0.0
            if ladder.exit_position:
                self.pos_x, self.pos_y, self.pos_z, self.room = ladder.exit_position
            elif self.water is not None:
                self.pos_z = self.water.surface_z
            return True
        return False

    def _swim_step(self, move_byte: int, yaw: int, pitch: int, seconds: float) -> bool:
        """Integrate one swim tick. Return True when the player moves onto the exit lip."""
        water = self.water
        assert water is not None
        self.swim_vz = 0.0
        fwd, strafe = decode_c2s_move_byte(move_byte)
        signed_pitch = (pitch + 128) % 256 - 128
        if fwd and abs(signed_pitch) > 8:
            angle = signed_pitch * math.tau / 256
            self.swim_vz = fwd * math.sin(angle) * SWIM_FORWARD_SPEED
            fwd *= math.cos(angle)
        heading = yaw * math.tau / 256
        vx = (fwd * math.sin(heading) + strafe * math.cos(heading)) * SWIM_FORWARD_SPEED
        vy = (fwd * math.cos(heading) - strafe * math.sin(heading)) * SWIM_FORWARD_SPEED
        x, y = self.pos_x + vx * seconds, self.pos_y + vy * seconds
        at_surface = self.pos_z >= water.surface_z - 0.05
        if at_surface and water.across_exit(x, y):
            self.pos_x, self.pos_y, self.pos_z = x, y, water.lip_z + 0.055
            self.room = water.exit_room
            self.swimming = False
            self.vel_x = self.vel_y = self.swim_vz = 0.0
            return True
        x, y = water.clamp_to_opening(x, y)
        z = max(water.bottom_z + 0.055, min(water.surface_z, self.pos_z + self.swim_vz * seconds))
        self.vel_x, self.vel_y = (x - self.pos_x) / seconds, (y - self.pos_y) / seconds
        self.swim_vz = (z - self.pos_z) / seconds
        self.pos_x, self.pos_y, self.pos_z = x, y, z
        self.room = water.room
        return False

    def _breath_subs(self, now: float, rng: random.Random) -> list[bytes]:
        water = self.water
        submerged = water is not None and self.swimming and self.pos_z < water.surface_z - 1.5
        if not submerged and self.breath_deadline is None:
            return []
        if submerged == (self.breath_deadline is not None):
            if self.breath_deadline is None or now < self.breath_deadline:
                return []
            # Live drowning arrives once per second and rolls 1–5 on this capture.
            self.breath_deadline = now + 1.0
            damage = min(self.hp, rng.randint(1, 5))
            self.hp -= damage
            subs = [
                build_self_prop_sub_object(self.next_sub_seq(), PROP_HIT_POINTS, encode_signed_int32_wire(self.hp)),
                build_server_chat_sub_object(
                    self.next_chat_seq(), self.next_msg_seq(), f"You suffer {damage} damage from drowning.",
                ),
            ]
            if self.hp == 0:
                self.deaths += 1
                self.life_state = LIFE_DEAD
                self.dead_until = now + DEATH_RELEASE_SEC
                self.breath_deadline = None
                subs.append(build_self_prop_sub_object(self.next_sub_seq(), PROP_DEATH_LIFE_STATE, b"\x00\x03"))
            return subs
        self.breath_deadline = now + BREATH_SECONDS if submerged else None
        # Live 0x865d timed Breath indicator and its surfacing update.
        method, tail = (
            (4, bytes.fromhex("f50f4b0a1c27002501000000") + struct.pack("<f", BREATH_SECONDS) + bytes.fromhex("0000000002120010"))
            if submerged else (2, bytes.fromhex("04f0410d1c2700250100000000270000100000000002120010"))
        )
        payload = b"\x01" + struct.pack("<I", self.next_msg_seq()) + bytes.fromhex("000000107f0000") + tail
        body = struct.pack("<BHHI", 0, method, 0x865D, len(payload)) + payload
        prefix = b"\x02\x40\x01\x00" + struct.pack("<H", self.next_chat_seq()) + b"\x80\xbd"
        return [_encode_compact_len_80bd(prefix, len(body)) + body]

    def _life_trailer(self, trailer: Optional[bytes], default: bytes) -> Optional[bytes]:
        """Physics trailer with byte 10 = the player's life state (only patched while not alive)."""
        if self.life_state == LIFE_ALIVE:
            return trailer
        t = bytearray(trailer if trailer is not None and len(trailer) >= 20 else default)
        t[TRAILER_LIFE_STATE_INDEX] = self.life_state & 0xFF
        return bytes(t)

    def _start_jump(self, client_tick: int) -> None:
        self.airborne = True
        self.vel_z = JUMP_VZ_MPS
        self.jump_apex_z = self.pos_z
        self.jump_start_z = self.pos_z
        self.last_jump_tick = client_tick

    def _step_vertical(self, tick_sec: float) -> bool:
        """Advance an airborne player one tick; returns True on landing."""
        if not self.airborne:
            return False
        new_vz = self.vel_z - JUMP_GRAVITY_MPS2 * tick_sec
        self.pos_z += 0.5 * (self.vel_z + new_vz) * tick_sec
        self.vel_z = new_vz
        self.jump_apex_z = max(self.jump_apex_z, self.pos_z)
        if self.vel_z < 0.0:
            real = self._terrain_ground(self.pos_x, self.pos_y, self.jump_start_z)
            if real is not None:
                ground = real
            else:
                ground = sample_zone_ground_z(self.zone_slug, self.pos_x, self.pos_y, self.pos_z)
                floor = self._floor_from_path(max_z=self.jump_start_z + 0.3)
                if floor is not None:
                    ground = floor
            if self.pos_z <= ground:
                fall_height = self.jump_apex_z - ground
                if fall_height > 6.0 and self.life_state == LIFE_ALIVE:
                    from .skills import compute_skill_bonus, tumble_fall_damage

                    tumble = compute_skill_bonus(
                        "Skill_Tumble", self.class_name, self.level, self.abilities.get("DEX", 10),
                        custom_ranks=self.trained_skills or None,
                    ) or 0
                    fdmg, _fdice = tumble_fall_damage(fall_height, tumble)
                    if fdmg > 0:
                        self.pending_fall_damage += fdmg
                        self.pending_fall_height = max(self.pending_fall_height, fall_height)
                self.pos_z = ground
                self.airborne = False
                self.vel_z = 0.0
                return True
        return False

    def _terrain_ground(self, x: float, y: float, z_ref: float) -> Optional[float]:
        """Real ground from the game's terrain, or a recorded floor above it (dock, bridge, stairs);
        inside a dungeon, the floor of the rooms it's built from."""
        if self.dungeon is not None and (self.cell_id & 0xFF) == 0x5F:
            h = self.dungeon.height(x, y, z_ref)  # type: ignore[attr-defined]
            # A recorded floor above the rooms' own (a deck, crate or bridge placed as an object).
            best, best_d2 = None, 4.0 ** 2
            for _rm, sx, sy, sz in self.path_samples:
                if (h is not None and sz < h + 0.4) or abs(sz - z_ref) > 2.5:
                    continue
                d2 = (sx - x) ** 2 + (sy - y) ** 2
                if d2 < best_d2:
                    best_d2, best = d2, sz
            return best if best is not None else h
        if self.terrain is None or (self.cell_id & 0xFF) != 0xDF:
            return None
        t = self.terrain.height(self.cell_id, x, y)  # type: ignore[attr-defined]
        if t is None:
            return None
        # Somewhere the real player stood well above the terrain near here at about this height: a
        # structure the terrain doesn't include.
        lbx, lby = (self.cell_id >> 8) & 0xFF, (self.cell_id >> 16) & 0xFF
        bx, by = int(x // 160.0), int(y // 160.0)
        lx, ly = x - bx * 160.0, y - by * 160.0
        best = None
        best_d2 = 4.0 ** 2
        for lb, sx, sy, sz in self.ground_samples:
            if ((lb >> 8) & 0xFF, (lb >> 16) & 0xFF) != ((lbx + bx) & 0xFF, (lby + by) & 0xFF):
                continue
            if sz < t + 0.4 or abs(sz - z_ref) > 2.5:
                continue
            d2 = (sx - lx) ** 2 + (sy - ly) ** 2
            if d2 < best_d2:
                best_d2, best = d2, sz
        return best if best is not None else t

    def _ground_at(self, x: float, y: float, z_ref: float) -> float:
        real = self._terrain_ground(x, y, z_ref)
        if real is not None:
            return z_ref + max(-1.5, min(1.5, real - z_ref))
        return sample_zone_ground_z(self.zone_slug, x, y, z_ref)

    def _floor_from_path(self, max_z: Optional[float] = None) -> Optional[float]:
        """Nearest real-server floor height within 3 m horizontally (from the recorded path).

        `max_z` keeps a landing from snapping up onto a higher floor (a balcony, the deck above)."""
        best = None
        best_d2 = 9.0
        top = self.pos_z + 4.0 if max_z is None else max_z
        for _rm, sx, sy, sz in self.path_samples:
            if sz > top or sz < self.pos_z - 6.0:
                continue
            d2 = (sx - self.pos_x) ** 2 + (sy - self.pos_y) ** 2
            if d2 < best_d2:
                best_d2, best = d2, sz
        return best

    def _update_room_and_floor(self) -> None:
        """Use the real server's recorded path through this zone to pick the dungeon room the player
        is in (rooms change as you walk; a wrong room drops you out of the level geometry) and to
        snap to a known floor height nearby."""
        if not self.path_samples:
            return
        best = None
        best_d2 = 1e18
        for rm, sx, sy, sz in self.path_samples:
            if abs(sz - self.pos_z) > 4.0:
                continue
            d2 = (sx - self.pos_x) ** 2 + (sy - self.pos_y) ** 2
            if d2 < best_d2:
                best_d2, best = d2, (rm, sz)
        if best is None:
            return
        if best_d2 <= 12.0 ** 2 and best[0] is not None and (self.pos_flags & 0x08):
            self.room = best[0]
        if best_d2 <= 3.0 ** 2 and not self.airborne and self.terrain is None and self.dungeon is None:
            # Real floor height where the real server had the player standing.
            self.pos_z += max(-0.5, min(0.5, best[1] - self.pos_z))

    # ------------------------------------------------------------------ levels & saved progress

    def _gain_level(self, target_class: Optional[str] = None) -> tuple[bool, str]:
        """Advance one level (Heroic 1-20 with up to 3 multiclasses, Epic 21-30, Legendary 31-34)."""
        from .live_rules import normalize_class_name, reaper_hp_bonus

        chosen_cls = self.class_name
        if self.level < 20:
            if not self.class_levels:
                self.class_levels[self.class_name] = min(20, max(1, self.level))
            if target_class:
                norm = normalize_class_name(target_class)
                if norm is None:
                    return False, f"Unknown class '{target_class}'."
                if norm not in self.class_levels and len(self.class_levels) >= 3:
                    return False, f"DDO limits characters to 3 heroic classes ({', '.join(self.class_levels)})."
                chosen_cls = norm
            elif self.class_levels:
                chosen_cls = max(self.class_levels, key=lambda c: self.class_levels[c])
            self.class_levels[chosen_cls] = self.class_levels.get(chosen_cls, 0) + 1

        self.level += 1
        if self.level % 4 == 0:
            top_ab = max(self.abilities, key=lambda a: self.abilities[a])
            self.abilities[top_ab] += 1
        base_cls = _ARCHETYPE_BASE.get(chosen_cls, chosen_cls)
        hd = _HIT_DIE.get(base_cls, 8)
        con_mod = (self.abilities["CON"] - 10) // 2
        gain = (10 + max(0, con_mod)) if self.level > 20 else max(1, hd // 2 + 1 + con_mod)
        # The client's max-HP rule never lets the total fall below the character level.
        self.max_hp = rules.max_hit_points(
            self.max_hp + gain, reaper=reaper_hp_bonus(self.reaper_points), level=self.level
        )
        self.hp = self.max_hp
        caster_classes = {"Wizard", "Sorcerer", "Cleric", "Favored Soul", "Druid", "Bard", "Artificer", "Alchemist", "Warlock", "Paladin", "Ranger"}
        if self.max_sp > 0 or base_cls in caster_classes:
            self.max_sp += 45 if self.level > 20 else 35
            self.sp = self.max_sp
        return True, f"Advanced to Level {self.level} ({self.class_split_display()})!"

    def check_level_ups(self, target_class: Optional[str] = None) -> bool:
        """Level up while XP meets DDO's Heroic (1-20), Epic (21-30), and Legendary (31-34) tables."""
        from .live_rules import EPIC_XP_TABLE, MAX_CHARACTER_LEVEL

        gained = False
        while self.level < MAX_CHARACTER_LEVEL and self.xp >= EPIC_XP_TABLE[self.level]:
            ok, _msg = self._gain_level(target_class=target_class)
            if not ok:
                break
            gained = True
        return gained

    def train_enhancement_node(
        self, session: TurbineSession, tree_query: str, node_query: str
    ) -> tuple[bool, str, list[bytes]]:
        """Train one rank in a Heroic Enhancement or Epic Destiny tree node with real prereq checks."""
        from .enhancement_engine import (
            enhancement_tree_spent,
            epic_destiny_points,
            find_enhancement_node,
            validate_enhancement_purchase,
        )
        from .enhancements import total_action_points

        node = find_enhancement_node(tree_query, node_query)
        if node is None:
            return False, f"[Enh] Could not find enhancement '{node_query}' in tree '{tree_query or 'any'}'.", []
        is_destiny = node.kind == "epic_destiny"
        if is_destiny:
            dp_total = epic_destiny_points(self.level)
            dp_spent = sum(
                int(r) for k, r in self.trained_enh_nodes.items()
                if (find_enhancement_node(k.split("::", 1)[0], k.split("::", 1)[1]) or node).kind == "epic_destiny"
            )
            avail = max(0, dp_total - dp_spent)
        else:
            avail = max(0, total_action_points(self.level) - self.ap_spent)
        t_spent = enhancement_tree_spent(node.tree, self.trained_enh_nodes)
        ok, reason = validate_enhancement_purchase(
            node, level=self.level, tree_spent=t_spent, owned_ranks=self.trained_enh_nodes, ap_available=avail
        )
        if not ok:
            return False, f"[Enh] {reason}", []
        key = f"{node.tree}::{node.internal_name}"
        self.trained_enh_nodes[key] = int(self.trained_enh_nodes.get(key, 0)) + 1
        if not is_destiny:
            self.ap_spent += node.cost_per_rank
        self.recalculate_vitals()
        subs = [
            *self._action_point_subs(),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_MAX_HIT_POINTS, encode_signed_int32_wire(self.max_hp)),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_HIT_POINTS, encode_signed_int32_wire(self.hp)),
            build_server_chat_sub_object(
                self.next_chat_seq(), self.next_msg_seq(),
                f"[{'Destiny' if is_destiny else 'Enh'}] Trained {node.name} ({self.trained_enh_nodes[key]}/{node.max_ranks}) in {node.tree}! "
                f"(HP {self.max_hp}, PRR {self.effective_prr()}, MRR {self.effective_mrr()}, SpellPow {self.effective_spell_power()})",
            ),
        ]
        return True, f"Trained {node.name}", [pack_combat_sub_objects(session, subs)]

    def train_reaper_node(self, session: TurbineSession, node_query: str) -> tuple[bool, str, list[bytes]]:
        """Spend a Reaper Point in Grim Barricade, Dire Thaumaturge, or Dread Adversary."""
        from .enhancement_engine import find_reaper_node, reaper_points_spent, validate_reaper_purchase

        node = find_reaper_node(node_query)
        if node is None:
            return False, f"[Reaper] Unknown Reaper node '{node_query}'. Use !reaper trees to list nodes.", []
        ok, reason = validate_reaper_purchase(
            node, reaper_points_total=self.reaper_points, spent_nodes=self.trained_reaper_nodes
        )
        if not ok:
            return False, f"[Reaper] {reason}", []
        nid = f"{node.tree}::{node.key}"
        self.trained_reaper_nodes[nid] = int(self.trained_reaper_nodes.get(nid, 0)) + 1
        self.recalculate_vitals()
        avail = max(0, self.reaper_points - reaper_points_spent(self.trained_reaper_nodes))
        subs = [
            build_self_prop_sub_object(self.next_sub_seq(), PROP_MAX_HIT_POINTS, encode_signed_int32_wire(self.max_hp)),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_HIT_POINTS, encode_signed_int32_wire(self.hp)),
            build_server_chat_sub_object(
                self.next_chat_seq(), self.next_msg_seq(),
                f"[Reaper] Trained {node.name} ({self.trained_reaper_nodes[nid]}/{node.max_ranks}) — {node.description} ({avail} RP left).",
            ),
        ]
        return True, node.name, [pack_combat_sub_objects(session, subs)]

    def reset_reaper_trees(self, session: TurbineSession) -> list[bytes]:
        self.trained_reaper_nodes.clear()
        self.recalculate_vitals()
        return [
            build_server_chat_packet(
                session,
                f"[Reaper] Reset all Reaper trees ({self.reaper_points} RP available).",
                seq_u16=self.next_chat_seq(), msg_counter=self.next_msg_seq(),
            )
        ]

    def slot_augment(self, session: TurbineSession, slot_key: str, augment_query: str) -> tuple[bool, str, list[bytes]]:
        """Slot a SQLite `game_entities` augment into an equipped gear slot (max 2 per slot)."""
        from .live_rules import lookup_augment_rules

        sk = (slot_key or "weapon1").strip().lower()
        ar = lookup_augment_rules(augment_query)
        if ar is None:
            return False, f"[Augment] Could not find augment '{augment_query}'.", []
        cur = self.slotted_augments.setdefault(sk, [])
        if len(cur) >= 2:
            cur.pop(0)
        cur.append(ar.name)
        self.recalculate_vitals()
        msg = f"[Augment] Slotted {ar.name} into [{sk}] ({ar.slot_type}, ML {ar.min_level})."
        return True, msg, [build_server_chat_packet(session, msg, seq_u16=self.next_chat_seq(), msg_counter=self.next_msg_seq())]

    def perform_reincarnation(self, session: TurbineSession, kind: str = "heroic") -> tuple[bool, str, list[bytes]]:
        """Perform Heroic True Reincarnation (Lv20+) or Epic Reincarnation (Lv30+) for a Past Life feat."""
        k = (kind or "heroic").strip().lower()
        if k == "epic":
            if self.level < 30:
                return False, f"[Reincarnation] Epic Reincarnation requires Level 30 (currently {self.level}).", []
            pl_key = "epic_martial" if _ARCHETYPE_BASE.get(self.class_name, self.class_name) in ("Fighter", "Barbarian", "Paladin", "Rogue", "Monk") else "epic_arcane"
            self.past_lives[pl_key] = min(3, int(self.past_lives.get(pl_key, 0)) + 1)
            self.level = 20
            self.xp = 380_000
        else:
            if self.level < 20:
                return False, f"[Reincarnation] Heroic True Reincarnation requires Level 20 (currently {self.level}).", []
            cmap = self._class_levels_map()
            dom_cls = max(cmap, key=lambda c: cmap[c])
            pl_key = dom_cls.lower()
            self.past_lives[pl_key] = min(3, int(self.past_lives.get(pl_key, 0)) + 1)
            self.level = 1
            self.xp = 0
            self.class_levels = {self.class_name: 1}
            self.trained_enh_nodes.clear()
            self.ap_spent = 0
            self.max_hp = max(20, _HIT_DIE.get(_ARCHETYPE_BASE.get(self.class_name, self.class_name), 8) + 14)
        self.recalculate_vitals()
        self.hp = self.max_hp
        self.sp = self.max_sp
        msg = (
            f"[Reincarnation] Complete! Gained Past Life: {pl_key.replace('_', ' ').title()} "
            f"(stacks: {self.past_lives[pl_key]}/3). Now Level {self.level}!"
        )
        pkts = [
            self.build_player_stats_sync_packet(session),
            build_server_chat_packet(session, msg, seq_u16=self.next_chat_seq(), msg_counter=self.next_msg_seq()),
        ]
        return True, msg, pkts

    def train_feat_validated(self, session: TurbineSession, feat_query: str) -> tuple[bool, str, list[bytes]]:
        """Train a feat from SQLite `game_entities` (370 feats) with prereq checks, applying real stats."""
        from .feat_stance_engine import find_feat, validate_feat_prereqs
        from .live_rules import multiclass_bab

        q = (feat_query or "").strip()
        if not q:
            return False, "[Feats] Specify a feat name.", []
        spec = find_feat(q)
        if spec is None:
            if q not in self.trained_feats:
                self.trained_feats.append(q)
                msg = f"[Feats] Trained feat: {q} ({len(self.trained_feats)} total)."
                return True, msg, [build_server_chat_packet(session, msg, seq_u16=self.next_chat_seq(), msg_counter=self.next_msg_seq())]
            return False, f"[Feats] Already trained {q!r}.", []
        bab = multiclass_bab(self._class_levels_map(), self.level)
        ok, reason = validate_feat_prereqs(
            spec, level=self.level, bab=bab, abilities=self.abilities, owned_feats=self.trained_feats
        )
        if not ok:
            return False, f"[Feats] {reason}", []
        self.trained_feats.append(spec.name)
        self.recalculate_vitals()
        msg = f"[Feats] Trained {spec.name}! (HP {self.max_hp}, SP {self.max_sp}, AC {self.effective_ac()}, Fort/Ref/Will +{self.saving_throw_bonus('fortitude')}/+{self.saving_throw_bonus('reflex')}/+{self.saving_throw_bonus('will')})"
        subs = [
            build_self_prop_sub_object(self.next_sub_seq(), PROP_MAX_HIT_POINTS, encode_signed_int32_wire(self.max_hp)),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_HIT_POINTS, encode_signed_int32_wire(self.hp)),
            build_server_chat_sub_object(self.next_chat_seq(), self.next_msg_seq(), msg),
        ]
        return True, msg, [pack_combat_sub_objects(session, subs)]

    def toggle_stance(self, session: TurbineSession, stance_query: str) -> tuple[bool, str, list[bytes]]:
        """Toggle an active DDO combat stance (Combat Expertise, Rage, Defensive Stance, etc.)."""
        from .feat_stance_engine import find_stance

        spec = find_stance(stance_query)
        if spec is None:
            return False, f"[Stance] Unknown stance {stance_query!r}.", []
        key = spec.name.lower()
        if key in self.active_stances:
            self.active_stances.remove(key)
            state_txt = "OFF"
        else:
            self.active_stances.add(key)
            state_txt = "ON"
        self.recalculate_vitals()
        msg = (
            f"[Stance] {spec.name}: {state_txt} ({spec.description}) | "
            f"AC {self.effective_ac()}, PRR {self.effective_prr()}, HP {self.max_hp}"
        )
        return True, msg, [build_server_chat_packet(session, msg, seq_u16=self.next_chat_seq(), msg_counter=self.next_msg_seq())]

    def slot_filigree(self, session: TurbineSession, filigree_query: str, *, rare: bool = False) -> tuple[bool, str, list[bytes]]:
        """Slot a Sentient Weapon filigree (from 445 SQLite filigrees, max 10 slots)."""
        from .gear_sets_engine import compute_filigree_bonuses, lookup_filigree

        spec = lookup_filigree(filigree_query)
        if spec is None:
            return False, f"[Filigree] Could not find filigree {filigree_query!r}.", []
        if len(self.sentient_filigrees) >= 10:
            self.sentient_filigrees.pop(0)
        self.sentient_filigrees.append((spec.name, bool(rare)))
        self.recalculate_vitals()
        _bon, sets = compute_filigree_bonuses(self.sentient_filigrees)
        set_txt = f" | Active sets: {', '.join(sets)}" if sets else ""
        msg = f"[Filigree] Slotted {'Rare ' if rare else ''}{spec.name} ({len(self.sentient_filigrees)}/10){set_txt}."
        return True, msg, [build_server_chat_packet(session, msg, seq_u16=self.next_chat_seq(), msg_counter=self.next_msg_seq())]

    def craft_cannith_gear(
        self, session: TurbineSession, slot: str, ml: int, prefix: str, suffix: str = "", extra: str = ""
    ) -> tuple[bool, str, list[bytes]]:
        """Craft a Minimum-Level-scaled Cannith item, store it in backpack & equip it immediately."""
        from .gear_sets_engine import craft_cannith_item

        spec = craft_cannith_item(slot, ml, prefix, suffix, extra)
        iid = struct.pack("<I", 0xB4F00000 + self.store_items_delivered + 1) + b"\x04\x00\x2a\x03"
        self.store_items_delivered += 1
        self.register_item(iid, spec.item_did, spec.name, price=max(50, spec.min_level * 40))
        self.crafted_items[spec.name] = {
            "buffs": [list(b) for b in spec.buffs],
            "elemental_procs": [list(p) for p in spec.elemental_procs],
            "slot": spec.slot,
            "min_level": spec.min_level,
        }
        self.equipped_slots[spec.slot] = (iid, spec.item_did, spec.name)
        if spec.slot == "weapon1":
            self.weapon_name = spec.name
            self.weapon_did = spec.item_did
        self.recalculate_vitals()
        msg = f"[Cannith Crafting] Crafted & equipped {spec.name} in [{spec.slot}]!"
        return True, msg, [build_server_chat_packet(session, msg, seq_u16=self.next_chat_seq(), msg_counter=self.next_msg_seq())]

    def can_swap_spells(self) -> bool:
        """True when in a safe hub/tavern or right after resting at a Rest Shrine (until combat)."""
        return catalog_zone_slug(self.zone_slug) in _SAFE_HUB_ZONES or bool(self.shrine_swapping_ready)

    def _resolve_casting_class(self, class_name: Optional[str] = None) -> Optional[str]:
        from .spellbook_engine import load_class_spellbook

        if class_name:
            sc = load_class_spellbook(class_name)
            return sc.class_name if sc is not None else None
        levels = self.class_levels or {self.class_name: self.level}
        # Prefer primary class if it casts, else first casting class in multiclass split.
        primary = load_class_spellbook(self.class_name)
        if primary is not None and primary.class_name in levels:
            return primary.class_name
        for cname in levels:
            sc = load_class_spellbook(cname)
            if sc is not None:
                return sc.class_name
        return primary.class_name if primary is not None else None

    def _ensure_known_spells(self, cls_name: str) -> list[str]:
        from .spellbook_engine import default_known_spells

        if cls_name not in self.known_spells or not self.known_spells[cls_name]:
            clvl = int((self.class_levels or {self.class_name: self.level}).get(cls_name, self.level))
            self.known_spells[cls_name] = default_known_spells(cls_name, clvl)
        return self.known_spells[cls_name]

    def spellbook_dict(self) -> dict:
        from .spellbook_engine import spellbook_summary

        levels = self.class_levels or {self.class_name: self.level}
        abilities = {k: self.effective_ability(k) for k in ("STR", "DEX", "CON", "INT", "WIS", "CHA")}
        return spellbook_summary(levels, abilities, self.known_spells, self.prepared_spells)

    def prepare_spell(
        self,
        session: TurbineSession,
        spell_query: str,
        *,
        class_name: Optional[str] = None,
        force: bool = False,
    ) -> tuple[bool, str, list[bytes]]:
        from .spellbook_engine import (
            find_class_spell,
            is_scribing_caster,
            load_class_spellbook,
            spell_slots_for_class_level,
        )

        if not force and not self.can_swap_spells():
            return False, "[Spellbook] You must be in a safe hub/tavern or rest at a Rest Shrine before swapping spells.", []
        cls = self._resolve_casting_class(class_name)
        if cls is None:
            return False, f"[Spellbook] {class_name or self.class_name} is not a spellcasting class.", []
        schema = load_class_spellbook(cls)
        if schema is None:
            return False, f"[Spellbook] No spell list found for {cls}.", []
        sp = find_class_spell(cls, spell_query)
        if sp is None:
            return False, f"[Spellbook] Spell {spell_query!r} is not on the {cls} spell list.", []
        clvl = int((self.class_levels or {self.class_name: self.level}).get(cls, self.level))
        stat_score = self.effective_ability(schema.casting_stat)
        slots = spell_slots_for_class_level(cls, clvl, stat_score)
        if sp.spell_level not in slots:
            req_stat = 10 + sp.spell_level
            return (
                False,
                f"[Spellbook] Level {sp.spell_level} {cls} spell '{sp.name}' is locked "
                f"(needs class slots and {schema.casting_stat} {req_stat}+; you have {stat_score}).",
                [],
            )
        if is_scribing_caster(cls):
            known = self._ensure_known_spells(cls)
            if sp.name not in known and not sp.auto_granted:
                return False, f"[Spellbook] '{sp.name}' is not in your {cls} spellbook yet. Use !scribe {sp.name} first.", []
        prep = self.prepared_spells.setdefault(cls, [])
        if sp.name in prep:
            return False, f"[Spellbook] '{sp.name}' is already prepared for {cls}.", []
        if sp.auto_granted:
            prep.append(sp.name)
            msg = f"[Spellbook] '{sp.name}' (Lv{sp.spell_level} {cls}) is auto-granted and ready!"
            return True, msg, [build_server_chat_packet(session, msg, seq_u16=self.next_chat_seq(), msg_counter=self.next_msg_seq())]
        by_name = {s.name.lower(): s for s in schema.spells}
        used = sum(
            1
            for nm in prep
            if nm.lower() in by_name
            and by_name[nm.lower()].spell_level == sp.spell_level
            and not by_name[nm.lower()].auto_granted
        )
        cap = slots[sp.spell_level]
        if used >= cap:
            return (
                False,
                f"[Spellbook] No open Level {sp.spell_level} slots for {cls} ({used}/{cap} used). Use !unprepare <spell> first.",
                [],
            )
        prep.append(sp.name)
        msg = f"[Spellbook] Prepared '{sp.name}' (Lv{sp.spell_level} {cls}, {used + 1}/{cap} slots used)."
        return True, msg, [build_server_chat_packet(session, msg, seq_u16=self.next_chat_seq(), msg_counter=self.next_msg_seq())]

    def unprepare_spell(
        self,
        session: TurbineSession,
        spell_query: str,
        *,
        class_name: Optional[str] = None,
        force: bool = False,
    ) -> tuple[bool, str, list[bytes]]:
        if not force and not self.can_swap_spells():
            return False, "[Spellbook] You must be in a safe hub/tavern or rest at a Rest Shrine before swapping spells.", []
        cls = self._resolve_casting_class(class_name)
        if cls is None:
            return False, f"[Spellbook] {class_name or self.class_name} is not a spellcasting class.", []
        prep = self.prepared_spells.get(cls) or []
        ql = (spell_query or "").strip().lower()
        idx = next((i for i, nm in enumerate(prep) if nm.lower() == ql), None)
        if idx is None:
            idx = next((i for i, nm in enumerate(prep) if ql and ql in nm.lower()), None)
        if idx is None:
            return False, f"[Spellbook] '{spell_query}' is not currently prepared for {cls}.", []
        removed = prep.pop(idx)
        msg = f"[Spellbook] Unprepared '{removed}' from {cls}."
        return True, msg, [build_server_chat_packet(session, msg, seq_u16=self.next_chat_seq(), msg_counter=self.next_msg_seq())]

    def scribe_scroll(
        self,
        session: TurbineSession,
        spell_query: str,
        *,
        class_name: Optional[str] = None,
    ) -> tuple[bool, str, list[bytes]]:
        from .spellbook_engine import find_class_spell, is_scribing_caster

        cls = self._resolve_casting_class(class_name)
        if cls is None:
            return False, f"[Spellbook] {class_name or self.class_name} is not a spellcasting class.", []
        if not is_scribing_caster(cls):
            return False, f"[Spellbook] {cls} does not scribe scrolls (only Wizard, Artificer, and Alchemist).", []
        sp = find_class_spell(cls, spell_query)
        if sp is None:
            return False, f"[Spellbook] Spell {spell_query!r} is not on the {cls} spell list.", []
        known = self._ensure_known_spells(cls)
        if sp.name in known:
            return False, f"[Spellbook] '{sp.name}' is already inscribed in your {cls} spellbook.", []
        cost = 0 if sp.spell_level <= 1 else sp.spell_level * 25
        if cost > 0 and self.gold < cost:
            return False, f"[Spellbook] Need {cost} gp to scribe '{sp.name}' (you have {self.gold} gp).", []
        if cost > 0:
            self.gold -= cost
        known.append(sp.name)
        cost_note = f" (-{cost} gp)" if cost > 0 else " (free starter inscription)"
        msg = f"[Spellbook] Inscribed '{sp.name}' (Lv{sp.spell_level}) into your {cls} spellbook{cost_note}!"
        return True, msg, [build_server_chat_packet(session, msg, seq_u16=self.next_chat_seq(), msg_counter=self.next_msg_seq())]

    def character_sheet_dict(self) -> dict:
        """JSON-serializable live character snapshot for the Web Panel UI."""
        from .enhancement_engine import epic_destiny_points, reaper_points_spent
        from .gear_sets_engine import compute_filigree_bonuses, compute_named_set_bonuses
        from .live_rules import patron_unlocked_tiers

        eq_names = [nm for _i, _d, nm in self.equipped_slots.values() if nm]
        _nb, named_sets = compute_named_set_bonuses(eq_names) if eq_names else ([], [])
        _fb, fil_sets = compute_filigree_bonuses(self.sentient_filigrees) if self.sentient_filigrees else ({}, [])
        h = self.active_hireling
        return {
            "name": self.player_name,
            "zone": self.zone_slug,
            "level": self.level,
            "class_name": self.class_name,
            "class_split": self.class_split_display(),
            "class_levels": dict(self.class_levels),
            "xp": self.xp,
            "gold": self.gold,
            "hp": self.hp,
            "max_hp": self.max_hp,
            "sp": self.sp,
            "max_sp": self.max_sp,
            "ac": self.effective_ac(),
            "prr": self.effective_prr(),
            "mrr": self.effective_mrr(),
            "fortification": self.effective_fortification(),
            "spell_power": self.effective_spell_power(),
            "saves": {
                "fortitude": self.saving_throw_bonus("fortitude"),
                "reflex": self.saving_throw_bonus("reflex"),
                "will": self.saving_throw_bonus("will"),
            },
            "abilities": {k: self.effective_ability(k) for k in ("STR", "DEX", "CON", "INT", "WIS", "CHA")},
            "difficulty": self.difficulty,
            "reaper_xp": self.reaper_xp,
            "reaper_points": self.reaper_points,
            "reaper_points_spent": reaper_points_spent(self.trained_reaper_nodes),
            "reaper_nodes": dict(self.trained_reaper_nodes),
            "enh_nodes": dict(self.trained_enh_nodes),
            "ap_spent": self.ap_spent,
            "destiny_points": epic_destiny_points(self.level),
            "feats": list(self.trained_feats),
            "stances": sorted(self.active_stances),
            "equipped": {sl: nm for sl, (_i, _d, nm) in self.equipped_slots.items()},
            "named_sets": named_sets,
            "augments": {k: list(v) for k, v in self.slotted_augments.items()},
            "filigrees": [{"name": n, "rare": r} for n, r in self.sentient_filigrees],
            "filigree_sets": fil_sets,
            "past_lives": dict(self.past_lives),
            "patron_favor": dict(self.patron_favor),
            "favor_tiers": [
                {"patron": p, "tier": t, "threshold": th} for p, t, th in patron_unlocked_tiers(self.patron_favor)
            ],
            "wilderness_slayers": dict(self.wilderness_slayers),
            "hireling": {"name": h.name, "role": h.role, "level": h.level} if h is not None else None,
            "spellbook": self.spellbook_dict(),
            "can_swap_spells": self.can_swap_spells(),
        }

    def scale_xp(self, xp: int) -> int:
        """Experience after this account's PANEL XP rate (a positive award never rounds to nothing)."""
        if xp <= 0 or self.xp_rate == 1.0:
            return xp
        if self.xp_rate <= 0:
            return 0
        return max(1, int(round(xp * self.xp_rate)))

    def apply_saved_progress(self, level: int, xp: int, gold: int) -> None:
        """Restore a character's saved level/XP/gold (from `offline_roster`) when entering a zone.

        Without this every zone change or relog restarted combat at level 1 / 0 XP, and the next
        kill then overwrote the saved progress with those values.
        """
        from .live_rules import MAX_CHARACTER_LEVEL

        target = max(1, min(MAX_CHARACTER_LEVEL, int(level)))
        while self.level < target:
            self._gain_level()
        self.xp = max(self.xp, int(xp))
        self.gold = max(self.gold, int(gold))
        self.check_level_ups()
        self.hp = self.max_hp
        self.sp = self.max_sp

    def next_msg_seq(self) -> int:
        self.msg_seq = (self.msg_seq + 1) & 0xFFFF
        if self.msg_seq == 0:
            self.msg_seq = 1
        return self.msg_seq

    @classmethod
    def create_for_zone(
        cls,
        zone_slug: str,
        player_name: str,
        class_did: int = 0x70000004,
        db_path: Path = DEFAULT_DB_PATH,
    ) -> "LiveZoneCombatState":
        cname = str(CLASS_DID_INFO.get(class_did, (0, "Fighter"))[1])
        base_class = _ARCHETYPE_BASE.get(cname, cname)
        prof = _CLASS_PROFILES.get(base_class, _CLASS_PROFILES["Fighter"])
        zinfo = inspect_zone_stream_state(zone_slug)
        st = cls(
            zone_slug=zone_slug,
            player_name=player_name or "Hero",
            class_name=cname,
            level=1,
            max_hp=prof["hp"],
            hp=prof["hp"],
            max_sp=prof["sp"],
            sp=prof["sp"],
            abilities={
                "STR": prof["str"],
                "DEX": prof["dex"],
                "CON": prof["con"],
                "INT": prof["int"],
                "WIS": prof["wis"],
                "CHA": prof["cha"],
            },
            attack_bonus=prof["atk"],
            weapon_damage_max=prof["dmg"],
            weapon_name="Starter Quarterstaff" if prof["sp"] >= 140 else "Starter Longsword",
            # Starter outfit: 3 armour, Dex uncapped (rules.armour_class is the client's AC sum).
            player_ac=rules.armour_class(armour=3, dex=max(0, (prof["dex"] - 10) // 2)),
            sub_seq_0440=int(zinfo["next_0440"]),
            sub_seq_0240=int(zinfo["next_0240"]),
            sub_seq_0340_05=int(zinfo["next_0340_05"]),
            entity_seqs=dict(zinfo.get("entity_next") or {}),
            entity_0300_seqs=dict(zinfo.get("entity_0300_next") or {}),
            cell_id=int(zinfo["cell_id"]),
            pos_x=float(zinfo["x"]),
            pos_y=float(zinfo["y"]),
            pos_z=float(zinfo["z"]),
            yaw_byte=int(zinfo["yaw"]),
            pos_flags=int(zinfo.get("pos_flags") or 0),
            pos_extra=zinfo.get("pos_extra"),
            room=zinfo.get("room"),
            ack_contact=zinfo.get("contact"),
            ack_ground_trailer=zinfo.get("ground_trailer"),
            ack_move_trailer=zinfo.get("move_trailer"),
            path_samples=list(zinfo.get("path_samples") or []),
            ground_samples=list(zinfo.get("ground_samples") or []),
        )
        st.class_did = class_did
        st.entity_channels = dict(zinfo.get("entity_channels") or {})
        st.water = ZONE_WATER_VOLUMES.get((zone_slug, st.cell_id & 0xFFFFFF))
        st.load_zone_spawns(db_path=db_path)
        from .terrain import zone_terrain

        st.terrain = zone_terrain(zone_slug, st.ground_samples)
        from .cellmesh import zone_dungeon

        st.dungeon = zone_dungeon(zone_slug, st.cell_id, [(x, y, z) for _r, x, y, z in st.path_samples])
        try:
            st.populate_monsters()
        except Exception:
            pass  # monsters are still created on first attack
        st.assign_patrols(getattr(st.dungeon, "patrols", None) or [])
        return st

    def assign_patrols(self, routes: list[list[tuple[float, float, float]]]) -> int:
        """Give each route to the nearest free monster posted near its first node."""
        taken = 0
        for route in routes:
            best, best_d = None, PATROL_ASSIGN_DIST
            for mob in self.monsters.values():
                if mob.home is None or mob.patrol is not None or not mob.alive:
                    continue
                d = math.hypot(mob.home[0] - route[0][0], mob.home[1] - route[0][1])
                if d < best_d:
                    best, best_d = mob, d
            if best is not None:
                best.patrol = list(route)
                best.patrol_idx = 0
                taken += 1
        return taken

    def handle_movement_packet(
        self,
        session: TurbineSession,
        sub_body: bytes,
    ) -> Optional[bytes]:
        """Process a C->S `03 40 02 ... 27` movement frame and emit an S->C `03 40 05 ... 75` physics ACK!"""
        idx = sub_body.find(b"\x03\x40\x02")
        if idx == -1 or idx + 8 > len(sub_body) or sub_body[idx + 5] != 0x27:
            return None
        # `03 40 02 <2B seq> 27 <2B len>` is ALWAYS 8 bytes (even!), whether len < 0x80 (`2e 00`) or >= 0x80 (`80 9a`)!
        d27_start = idx + 8
        if d27_start + 34 > len(sub_body):
            return None
        d27 = sub_body[d27_start:]
        client_tick = struct.unpack_from("<I", d27, 18)[0]
        # Ignore malformed/garbage ticks
        if client_tick > 0x0FFFFFFF:
            return None
        move_slots = d27[22:26]
        yaw_slots = d27[30:34]
        pitch_slots = d27[38:42].ljust(4, b"\x00")
        # Jump: a new action in the newest slot whose record carries the jump signature.
        # The client repeats an action record in the next few frames, so only the frame where the
        # signature first appears starts a jump; otherwise a landing could re-trigger it.
        jump_started = False
        sig_now = len(d27) > 42 and JUMP_ACTION_SIG in d27[38:]
        sig_new = sig_now and not self.jump_sig_prev
        self.jump_sig_prev = sig_now
        if (
            sig_new
            and d27[29] != 0
            and not self.swimming
            and client_tick != self.last_jump_tick
            and (not self.airborne or self.climbing)
        ):
            self._start_jump(client_tick)
            jump_started = True

        # The client sends a 4-tick input ring buffer (oldest -> newest). A slot whose move byte is 0x00
        # is empty (no input recorded yet). 0x80 is a real "stopped" input.
        ticks: list[tuple[int, int, int]] = []  # input, yaw and pitch, oldest -> newest
        last_yaw = self.yaw_byte
        for mb, yb, pb in zip(move_slots, yaw_slots, pitch_slots):
            if mb == 0x00:
                continue
            # Heading 0x00 is a valid direction (north); only an empty slot means "no heading".
            last_yaw = yb
            ticks.append((mb, yb, pb))
        if not ticks:
            if not jump_started:
                return None
            ticks.append((0x80, self.yaw_byte, 0))

        now_wall = time.time()
        dt = 1
        if self.last_physics_tick >= 0:
            diff = client_tick - self.last_physics_tick
            if -500 < diff <= 0:
                # If the client stalled on a tick while waiting for an ACK, flush one after 0.8s
                # so it never deadlocks.
                if (now_wall - self.last_ack_wall) >= 0.8:
                    self.last_ack_tick = client_tick
                    self.last_ack_wall = now_wall
                    sub75 = self._ack75(client_tick, vx=0.0, vy=0.0)
                    return pack_combat_sub_objects(session, [sub75])
                return None
            if 0 < diff <= 16:
                dt = diff
        self.last_physics_tick = client_tick
        landed = False

        # Integrate EVERY tick we haven't simulated yet using smooth trapezoidal velocity integration
        # (matching live DDO's ~1.8-tick acceleration ramp, ~0.6-tick braking ramp, backpedal/strafe
        # speed ratios, and uphill cos^2(slope) speed projection measured from `ddo_korthos.pcapng`).
        if dt <= len(ticks):
            sim_ticks = ticks[-dt:]
        else:
            sim_ticks = [ticks[0]] * (dt - len(ticks)) + ticks
        run_speed_mps = 6.93  # Live DDO flat run speed (`#5239`/`#5387`)
        tick_sec = 0.1        # client physics runs at 10 ticks/sec
        max_accel_dv = run_speed_mps / 1.8
        max_decel_dv = run_speed_mps / 0.6
        moved = False
        wall_blocked = False
        water = self.water
        previous_ladder = self.active_ladder
        if self.active_ladder and jump_started:
            self.active_ladder = None
        if self.active_ladder is None and not jump_started:
            ladder = (
                water.ladder if water is not None and self.swimming
                else GROTTO_DRY_LADDER if self.zone_slug == "the_grotto_dungeon" else None
            )
            if ladder is not None and (
                b"\x64\x75" + ladder.iid in d27[42:]
                and math.hypot(self.pos_x - ladder.x, self.pos_y - ladder.y) <= 1.25
                and ladder.bottom_z - 0.5 <= self.pos_z <= ladder.top_z + 0.5
            ):
                self.active_ladder = ladder
                self.pos_x, self.pos_y = ladder.x, ladder.y
                self.room = ladder.room
                self.airborne = False
                self.vel_z = 0.0
                self.vel_x = self.vel_y = 0.0
        entry_open = water is not None and (
            water.entry_after is None
            or (session.quest_runner is not None and water.entry_after in session.quest_runner.fired)
        )
        for mb, yb, pb in sim_ticks:
            if self.active_ladder:
                if self._climb_step(mb, tick_sec):
                    break
                continue
            if self.swimming:
                if self._swim_step(mb, yb, pb, tick_sec):
                    break
                continue
            f_in, s_in = decode_c2s_move_byte(mb)
            if f_in < 0.0:
                f_in *= BACKPEDAL_SPEED_RATIO
            s_in *= STRAFE_SPEED_RATIO
            mag_in = math.hypot(f_in, s_in)
            if mag_in > 1.0:
                f_in /= mag_in
                s_in /= mag_in
            theta = (yb / 256.0) * (2.0 * math.pi)
            # World velocity target: Forward = (sin(theta), cos(theta)), Right = (cos(theta), -sin(theta))
            tvx = (f_in * math.sin(theta) + s_in * math.cos(theta)) * run_speed_mps
            tvy = (f_in * math.cos(theta) - s_in * math.sin(theta)) * run_speed_mps
            # Uphill slope projection: moving up terrain of slope alpha slows horizontal progress by cos^2(alpha)
            if tvx != 0.0 or tvy != 0.0:
                probe_x = self.pos_x + tvx * tick_sec
                probe_y = self.pos_y + tvy * tick_sec
                probe_z = self._ground_at(probe_x, probe_y, self.pos_z)
                dz_up = probe_z - self.pos_z
                if dz_up > 0.01:
                    horiz = max(0.2, math.hypot(tvx, tvy) * tick_sec)
                    cos2 = (horiz * horiz) / (horiz * horiz + dz_up * dz_up)
                    tvx *= cos2
                    tvy *= cos2
            dvx = tvx - self.vel_x
            dvy = tvy - self.vel_y
            dvm = math.hypot(dvx, dvy)
            max_dv = max_decel_dv if (tvx == 0.0 and tvy == 0.0) else max_accel_dv
            if dvm > max_dv:
                nvx = self.vel_x + dvx * (max_dv / dvm)
                nvy = self.vel_y + dvy * (max_dv / dvm)
            else:
                nvx, nvy = tvx, tvy
            dx = 0.5 * (self.vel_x + nvx) * tick_sec
            dy = 0.5 * (self.vel_y + nvy) * tick_sec
            if dx or dy:
                cdx, cdy = dx, dy
                if self.dungeon is not None and (self.cell_id & 0xFF) == 0x5F:
                    # Dungeon walls (the rooms' collision shells): stop or slide along them.
                    cdx, cdy = self.dungeon.clip_move(self.pos_x, self.pos_y, self.pos_z, dx, dy, airborne=self.airborne)  # type: ignore[attr-defined]
                elif self.terrain is not None and is_shipwreck_shore_slug(self.zone_slug):
                    cdx, cdy = self.terrain.clip_shore_move(self.cell_id, self.pos_x, self.pos_y, self.pos_z, dx, dy)  # type: ignore[attr-defined]
                if cdx != dx:
                    nvx = 0.0
                    wall_blocked = True
                if cdy != dy:
                    nvy = 0.0
                    wall_blocked = True
                dx, dy = cdx, cdy
            self.vel_x, self.vel_y = nvx, nvy
            if abs(dx) > 1e-6 or abs(dy) > 1e-6:
                self.pos_x += dx
                self.pos_y += dy
                moved = True
            if (
                water is not None and entry_open
                and (dx or dy)
                and abs(self.pos_z - water.lip_z) <= 1.0
                and water.inside_opening(self.pos_x, self.pos_y)
            ):
                self.pos_z = water.surface_z
                self.room = water.room
                self.swimming = True
                self.airborne = False
                self.vel_z = 0.0
                continue
            if (dx or dy) and not self.airborne:
                self.pos_z = self._ground_at(self.pos_x, self.pos_y, self.pos_z)
            if self.airborne:
                landed = self._step_vertical(tick_sec) or landed
        self.yaw_byte = last_yaw
        if moved and not self.swimming:
            self._update_room_and_floor()

        # Velocity reported in the ACK reflects current local velocity (snapped cleanly to exact SSG axis flags).
        fwd, strafe = decode_c2s_move_byte(ticks[-1][0])
        theta_now = (last_yaw / 256.0) * (2.0 * math.pi)
        local_vx = self.vel_x * math.cos(theta_now) - self.vel_y * math.sin(theta_now)
        local_vy = self.vel_x * math.sin(theta_now) + self.vel_y * math.cos(theta_now)
        if strafe == 0.0 and abs(local_vx) < 0.6:
            local_vx = 0.0
        if fwd == 0.0 and abs(local_vy) < 0.6:
            local_vy = 0.0
        if fwd == 0.0 and strafe == 0.0 and math.hypot(self.vel_x, self.vel_y) < 0.2:
            self.vel_x = 0.0
            self.vel_y = 0.0
            local_vx = 0.0
            local_vy = 0.0

        # Throttle authoritative `03 40 05 ... 75` physics ACKs: every 5 ticks while moving (matching SSG's
        # 4-6 tick cadence in `ddo_korthos.pcapng`), every 8 ticks while idle (~0.8s, well inside DDO's
        # ~29-tick unacked prediction window). Send immediately once movement finishes settling to rest.
        is_moving = (fwd != 0.0 or strafe != 0.0 or abs(local_vx) > 0.0 or abs(local_vy) > 0.0 or self.airborne)
        just_stopped = (not is_moving) and self.was_moving
        self.was_moving = is_moving
        min_gap = 5 if is_moving else 8
        if (
            not just_stopped
            and not wall_blocked
            and not jump_started
            and not landed
            and previous_ladder is self.active_ladder
            and self.last_ack_tick >= 0
            and 0 <= (client_tick - self.last_ack_tick) < min_gap
        ):
            return None
        self.last_ack_tick = client_tick
        self.last_ack_wall = now_wall
        subs = [self._ack75(client_tick, vx=local_vx, vy=local_vy)]
        if previous_ladder is not self.active_ladder:
            iid = self.active_ladder.iid if self.active_ladder else bytes(8)
            subs.append(build_self_prop_sub_object(self.next_sub_seq(), 0x05B3, iid))
        return pack_combat_sub_objects(session, subs)

    def _lookup_item_meta(self, item_iid: bytes) -> tuple[int, str]:
        """Resolve `(item_did, display_name)` from registered items, spawns, zone stream, or templates."""
        key = item_iid[:8]
        item_did, reg_name = self.registered_items.get(key, (0, ""))
        if not item_did or not reg_name:
            sp_did, sp_name = self.spawn_names.get(key, (0, ""))
            if not item_did and sp_did:
                item_did = sp_did
            if not reg_name and sp_name:
                reg_name = sp_name
        if not item_did:
            item_did = _stream_created_dids(self.zone_slug).get(key, 0)
        if item_did and not reg_name:
            try:
                from .templates import resolve_string, template_properties

                props = template_properties(item_did) or {}
                nm = resolve_string(props.get("Name"))
                if nm:
                    reg_name = nm
            except Exception:
                pass
        return int(item_did or 0), str(reg_name or "")

    def _resolve_weapon_style(
        self, item_did: int, reg_name: str, adid: int, *, is_ammo: bool = False
    ) -> tuple[int, int, int, bool, bool, int, str]:
        """Resolve `(hand_right, combat_style, dmg_max, two_handed, finesse, enhancement, name)` for any item."""
        enh = 0
        if reg_name:
            m = re.match(r"^\s*\+(\d+)\b", reg_name)
            if m:
                enh = int(m.group(1))
        if item_did in _WEAPON_STYLE_BY_DID:
            hr, cs_enum, dmax, _ia, sname = _WEAPON_STYLE_BY_DID[item_did]
            two_h = item_did in _TWO_HANDED_DIDS or cs_enum in (
                COMBAT_STYLE_BOW, COMBAT_STYLE_CROSSBOW, COMBAT_STYLE_REPEATING_CROSSBOW,
                COMBAT_STYLE_AXE, COMBAT_STYLE_2H_SWORD, COMBAT_STYLE_STAFF, COMBAT_STYLE_POLEARM,
            )
            fin = (item_did == 0x7000B8F4) or ("rapier" in (reg_name or sname).lower())
            return hr, cs_enum, dmax, two_h, fin, enh, reg_name or sname

        if item_did and not is_ammo:
            try:
                from .templates import template_properties

                props = template_properties(item_did) or {}
            except Exception:
                props = {}
            ws = rules.weapon_stats(props) if props else None
            if ws is not None:
                hr, cs_enum, two_h, fin = _WEAPON_TYPE_STYLE.get(
                    ws.weapon_type, (2, COMBAT_STYLE_1HAND, False, False)
                )
                dmax = ws.damage_max or 8
                if "Item_EnhancementBonus" in props:
                    try:
                        enh = max(enh, int(props["Item_EnhancementBonus"]))
                    except (TypeError, ValueError):
                        pass
                return hr, cs_enum, dmax, two_h, fin, enh, reg_name or "Weapon"

        if adid == 0x70005D78:
            return 8, COMBAT_STYLE_CROSSBOW, 8, True, False, enh, reg_name or "Crossbow"
        if adid == 0x70005D79:
            return 5, COMBAT_STYLE_BOW, 8, True, False, enh, reg_name or "Longbow"
        low = (reg_name or "").lower()
        if "great axe" in low or "greataxe" in low:
            return 3, COMBAT_STYLE_AXE, 12, True, False, enh, reg_name or "Great Axe"
        if "maul" in low or "greatclub" in low or "great club" in low or "orc double axe" in low:
            return 3, COMBAT_STYLE_AXE, 10, True, False, enh, reg_name or "Great Weapon"
        if "greatsword" in low or "falchion" in low:
            return 14, COMBAT_STYLE_2H_SWORD, 12, True, False, enh, reg_name or "Greatsword"
        if "polearm" in low or "halberd" in low or "glaive" in low:
            return 17, COMBAT_STYLE_POLEARM, 10, True, False, enh, reg_name or "Polearm"
        if "quarterstaff" in low or "staff" in low:
            return 11, COMBAT_STYLE_STAFF, 8, True, False, enh, reg_name or "Quarterstaff"
        if "repeating" in low and "crossbow" in low:
            return 8, COMBAT_STYLE_REPEATING_CROSSBOW, 8, True, False, enh, reg_name or "Repeating Crossbow"
        if "crossbow" in low:
            return 8, COMBAT_STYLE_CROSSBOW, 8, True, False, enh, reg_name or "Crossbow"
        if "bow" in low:
            return 5, COMBAT_STYLE_BOW, 8, True, False, enh, reg_name or "Longbow"
        if any(k in low for k in ("shuriken", "dart", "javelin", "throwing")):
            return 12, COMBAT_STYLE_THROWN, 6, False, False, enh, reg_name or "Thrown Weapon"
        if "handwrap" in low:
            return 18, COMBAT_STYLE_PUNCH, 6, False, True, enh, reg_name or "Handwraps"
        if "dagger" in low or "kukri" in low:
            return 13, COMBAT_STYLE_KNIFE, 4, False, True, enh, reg_name or "Dagger"
        if "rapier" in low or "shortsword" in low:
            return 2, COMBAT_STYLE_1HAND, 6, False, True, enh, reg_name or "Rapier"
        if "battleaxe" in low or "battle axe" in low or "waraxe" in low or "handaxe" in low:
            return 3, COMBAT_STYLE_1HAND, 8, False, False, enh, reg_name or "Axe"
        return 2, COMBAT_STYLE_1HAND, 8, False, False, enh, reg_name or "Weapon"

    def _combat_style_subs(self, old_style: int, new_style: int, hand_right: int, two_handed: bool) -> list[bytes]:
        """Emit `CL_HandRight`, `CL_CombatStyle`, `CombatStyle_*` toggles, and `Feat_IsTwoHandedFighting`."""
        out = [
            build_self_prop_sub_object(self.next_sub_seq(), PROP_CL_HAND_RIGHT, struct.pack(">H", hand_right)),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_CL_COMBAT_STYLE, struct.pack(">H", new_style)),
        ]
        if old_style != new_style and old_style in COMBAT_STYLE_BOOL_PROP:
            out.append(build_self_prop_sub_object(self.next_sub_seq(), COMBAT_STYLE_BOOL_PROP[old_style], b"\x00"))
        if new_style != COMBAT_STYLE_UNARMED and old_style != COMBAT_STYLE_UNARMED:
            out.append(build_self_prop_sub_object(self.next_sub_seq(), COMBAT_STYLE_BOOL_PROP[COMBAT_STYLE_UNARMED], b"\x00"))
        if new_style in COMBAT_STYLE_BOOL_PROP:
            out.append(build_self_prop_sub_object(self.next_sub_seq(), COMBAT_STYLE_BOOL_PROP[new_style], b"\x01"))
        out.append(
            build_self_prop_sub_object(
                self.next_sub_seq(), PROP_FEAT_TWO_HANDED_FIGHTING, b"\x01" if two_handed else b"\x00"
            )
        )
        return out

    def handle_equip_actions(
        self,
        session: TurbineSession,
        player_iid: bytes,
        sub_body: bytes,
    ) -> list[bytes]:
        """Process live C->S `Action_Equip` / `Action_Unequip` actions and emit SSG-accurate S->C updates!

        Updates `Container_Slot` (`0x07C7`), `Inventory_CachedSlot_Weapon1/Ammo` (`0x10000F8B`/`0x10000F8D`),
        3D hand attachment (`03 00 02 ... 53`), `Render_DrawMeshes`/`Render_Opacity`, `CL_HandRight` &
        `CL_CombatStyle`, and clears `Action@Agent.m_didCurrentAction` (`0x10001A74`).
        """
        raw_actions = parse_equip_actions(sub_body)
        if not raw_actions:
            return []

        # Deduplicate DDO's 4-tick 0x27 ring buffer using (action_did, item_iid, action_ts_bytes).
        # When the action timestamp could not be found, every equip of the same item has the same key,
        # so only treat it as a resend inside a short window (the ring buffer repeats within ~0.4s);
        # otherwise equip -> unequip -> equip of the same weapon was ignored the second time.
        now = time.time()
        actions: list[tuple[int, bytes]] = []
        for adid, item_iid, ts_b in raw_actions:
            dedup_key = (adid, item_iid, ts_b)
            seen_at = self.processed_equip_keys.get(dedup_key)
            if seen_at is not None and (ts_b or now - seen_at < EQUIP_RESEND_WINDOW_SEC):
                continue
            self.processed_equip_keys[dedup_key] = now
            if len(self.processed_equip_keys) > 256:
                cutoff = now - 60.0
                for k in [k for k, t in self.processed_equip_keys.items() if t < cutoff]:
                    del self.processed_equip_keys[k]
            actions.append((adid, item_iid))
        if not actions:
            return []

        subs = self.apply_equip_actions(player_iid, actions)
        return [pack_combat_sub_objects(session, subs[i : i + 8]) for i in range(0, len(subs), 8)]

    def apply_equip_actions(self, player_iid: bytes, actions: list[tuple[int, bytes]]) -> list[bytes]:
        """Apply equipment changes from client actions or saved inventory."""
        if not actions:
            return []
        will_equip_weapon = any(
            adid in ACTION_EQUIP_DIDS and adid not in ACTION_EQUIP_AMMO_DIDS
            and not self._is_ammo_item(item_iid, adid)
            for adid, item_iid in actions
        )
        subs: list[bytes] = []
        unequipped_iids: set[bytes] = set()

        for adid, item_iid in actions:
            item_ch = self.entity_channel_for(item_iid)
            if adid in ACTION_UNEQUIP_DIDS:
                unequipped_iids.add(item_iid)
                bp_slot = self._alloc_backpack_slot(item_iid)
                subs.append(
                    build_entity_prop_sub_object(
                        self.next_entity_seq(item_iid),
                        item_iid,
                        PROP_CONTAINER_SLOT,
                        struct.pack("<I", 0),
                        channel=item_ch,
                    )
                )
                subs.append(
                    build_entity_prop_sub_object(
                        self.next_entity_seq(item_iid),
                        item_iid,
                        PROP_CONTAINER_SLOT,
                        struct.pack("<I", bp_slot),
                        channel=item_ch,
                    )
                )
                subs.append(
                    build_entity_attach_53_sub_object(
                        self.next_entity_0300_seq(item_iid),
                        item_iid,
                        player_iid,
                        attach=False,
                    )
                )
                if item_iid == self.equipped_weapon_iid:
                    old_style = self.active_combat_style
                    self.equipped_weapon_iid = b""
                    self.weapon_did = 0
                    self.active_combat_style = COMBAT_STYLE_UNARMED
                    self.equipped_combat_style = COMBAT_STYLE_UNARMED
                    self.weapon_two_handed = False
                    self.weapon_finesse = False
                    self.weapon_enhancement = 0
                    if not will_equip_weapon:
                        subs.append(
                            build_private_prop_sub_object(
                                self.next_chat_seq(),
                                PROP_CACHED_WEAPON1,
                                b"\x00" * 8,
                            )
                        )
                        subs.extend(self._combat_style_subs(old_style, COMBAT_STYLE_UNARMED, 0, False))
                elif item_iid == self.equipped_ammo_iid:
                    self.equipped_ammo_iid = b""
                    self.ammo_count = 0
                    subs.append(
                        build_private_prop_sub_object(
                            self.next_chat_seq(),
                            PROP_CACHED_AMMO,
                            b"\x00" * 8,
                        )
                    )
            elif adid in ACTION_EQUIP_DIDS:
                is_ammo = self._is_ammo_item(item_iid, adid)
                item_did, reg_name = self._lookup_item_meta(item_iid)
                hand_right, combat_style, dmg_max, two_h, fin, enh, display_name = self._resolve_weapon_style(
                    item_did, reg_name, adid, is_ammo=is_ammo
                )
                for sl, siid in list(self.backpack_slots.items()):
                    if siid == item_iid[:8]:
                        self.backpack_slots.pop(sl, None)

                if is_ammo:
                    if self.equipped_ammo_iid and self.equipped_ammo_iid != item_iid and self.equipped_ammo_iid not in unequipped_iids:
                        old_ammo = self.equipped_ammo_iid
                        old_ammo_ch = self.entity_channel_for(old_ammo)
                        subs.append(
                            build_entity_prop_sub_object(
                                self.next_entity_seq(old_ammo),
                                old_ammo,
                                PROP_CONTAINER_SLOT,
                                struct.pack("<I", self._alloc_backpack_slot(old_ammo)),
                                channel=old_ammo_ch,
                            )
                        )
                    subs.append(
                        build_entity_prop_sub_object(
                            self.next_entity_seq(item_iid),
                            item_iid,
                            PROP_CONTAINER_SLOT,
                            struct.pack("<I", SLOT_EQUIP_AMMO),
                            channel=item_ch,
                        )
                    )
                    subs.append(
                        build_private_prop_sub_object(
                            self.next_chat_seq(),
                            PROP_CACHED_AMMO,
                            item_iid[:8],
                        )
                    )
                    self.equipped_ammo_iid = item_iid
                    if self.ammo_count <= 0:
                        self.ammo_count = 1000
                else:
                    # Auto-unequip previous Weapon1 back to backpack if it wasn't already unequipped
                    if self.equipped_weapon_iid and self.equipped_weapon_iid != item_iid and self.equipped_weapon_iid not in unequipped_iids:
                        old_w = self.equipped_weapon_iid
                        old_w_ch = self.entity_channel_for(old_w)
                        subs.append(
                            build_entity_prop_sub_object(
                                self.next_entity_seq(old_w),
                                old_w,
                                PROP_CONTAINER_SLOT,
                                struct.pack("<I", 0),
                                channel=old_w_ch,
                            )
                        )
                        subs.append(
                            build_entity_prop_sub_object(
                                self.next_entity_seq(old_w),
                                old_w,
                                PROP_CONTAINER_SLOT,
                                struct.pack("<I", self._alloc_backpack_slot(old_w)),
                                channel=old_w_ch,
                            )
                        )
                        subs.append(
                            build_entity_attach_53_sub_object(
                                self.next_entity_0300_seq(old_w),
                                old_w,
                                player_iid,
                                attach=False,
                            )
                        )
                    # Attach 3D weapon mesh to player's hand & update Main Hand slot + combat style (#6085/#6086)
                    subs.append(
                        build_entity_attach_53_sub_object(
                            self.next_entity_0300_seq(item_iid),
                            item_iid,
                            player_iid,
                            attach=True,
                        )
                    )
                    subs.append(
                        build_entity_prop_sub_object(
                            self.next_entity_seq(item_iid),
                            item_iid,
                            PROP_RENDER_ORIENTATION_FRAME,
                            b"\x00\x00",
                            channel=item_ch,
                        )
                    )
                    subs.append(
                        build_entity_prop_sub_object(
                            self.next_entity_seq(item_iid),
                            item_iid,
                            PROP_CONTAINER_SLOT,
                            struct.pack("<I", SLOT_EQUIP_WEAPON1),
                            channel=item_ch,
                        )
                    )
                    subs.append(
                        build_private_prop_sub_object(
                            self.next_chat_seq(),
                            PROP_CACHED_WEAPON1,
                            item_iid[:8],
                        )
                    )
                    old_style = self.active_combat_style
                    subs.extend(self._combat_style_subs(old_style, combat_style, hand_right, two_h))
                    subs.append(
                        build_entity_prop_sub_object(
                            self.next_entity_seq(item_iid),
                            item_iid,
                            PROP_RENDER_DRAW_MESHES,
                            b"\x01",
                            channel=item_ch,
                        )
                    )
                    subs.append(
                        build_entity_prop_sub_object(
                            self.next_entity_seq(item_iid),
                            item_iid,
                            PROP_RENDER_OPACITY,
                            struct.pack("<f", 1.0),
                            channel=item_ch,
                        )
                    )
                    self.equipped_weapon_iid = item_iid
                    self.weapon_did = item_did
                    self.equipped_combat_style = combat_style
                    self.weapon_name = display_name
                    self.active_combat_style = combat_style
                    self.weapon_two_handed = two_h
                    self.weapon_finesse = fin
                    self.weapon_enhancement = enh
                    if dmg_max > 0:
                        self.weapon_damage_max = dmg_max

        # Always clear current action lock so the player can immediately swing/cast/equip again
        subs.append(
            build_self_prop_sub_object(
                self.next_sub_seq(),
                PROP_CURRENT_ACTION,
                b"\x00\x00\x00\x00",
            )
        )

        return subs

    def _is_ammo_item(self, item_iid: bytes, action_did: int) -> bool:
        if action_did in ACTION_EQUIP_AMMO_DIDS:
            return True
        item_did, _ = self._lookup_item_meta(item_iid)
        style = _WEAPON_STYLE_BY_DID.get(item_did)
        if style is not None:
            return bool(style[3])
        return item_iid[:8] == bytes.fromhex("dadb17b004002a03")

    def build_pending_physics_ack_if_stale(
        self,
        session: TurbineSession,
        now: float,
        stale_sec: float = 1.2,
    ) -> Optional[bytes]:
        """Proactively flush an authoritative `0x75` ACK if an unacked client tick has gone stale.

        Guarantees the client's ~30-tick prediction buffer can never stay starved even if it stops
        emitting `0x27` packets during dialogue or menus.
        """
        if self.last_physics_tick < 0:
            return None
        if self.last_ack_tick >= self.last_physics_tick:
            return None
        if (now - self.last_ack_wall) < stale_sec:
            return None
        self.last_ack_tick = self.last_physics_tick
        self.last_ack_wall = now
        sub75 = self._ack75(self.last_physics_tick, vx=0.0, vy=0.0)
        return pack_combat_sub_objects(session, [sub75])

    def load_zone_spawns(self, db_path: Path = DEFAULT_DB_PATH) -> None:
        # Entities added from a recorded live run ship with the quest script (names + positions).
        try:
            from .quest_script import load_quest_script

            script = load_quest_script(catalog_zone_slug(self.zone_slug))
            for beat in (script or {}).get("beats", []):
                for key in ("iid", "npc"):
                    if beat.get(key) and beat.get("kind") in ("use", "conversation"):
                        self.quest_friendly.add(bytes.fromhex(beat[key]))
            for sp in (script or {}).get("spawns", []):
                iid_b = bytes.fromhex(sp["iid"])
                self.spawn_names.setdefault(iid_b, (int(sp.get("did", 0)), str(sp.get("name") or "")))
                self.spawn_pos.setdefault(iid_b, (float(sp["x"]), float(sp["y"]), float(sp.get("z") or 0.0)))
        except (KeyError, ValueError, TypeError):
            pass
        # The objects this session actually streams. The spawn database is indexed from the imported
        # zone, whose static objects can carry another instance byte (the beach: 0x3f vs 0x57 in the
        # stream we send), so take each object's weenie from the stream itself.
        stream_dids, stream_positions = _stream_spawn_data(self.zone_slug)
        self.streamed_iids = set(stream_dids)
        shore_guide = None
        for iid_b, did in stream_dids.items():
            self.spawn_names.setdefault(iid_b, (did, ""))
        for iid_b, position in stream_positions.items():
            self.spawn_pos.setdefault(iid_b, position)
        if is_shipwreck_shore_slug(self.zone_slug):
            from .shore_escort import TALBRON_DID, TALBRON_IID

            shore_guide = TALBRON_IID
            self.quest_friendly.update(iid for iid, did in stream_dids.items() if did in (TALBRON_DID, 0x7000B90A))
        if not db_path.exists():
            return
        conn = sqlite3.connect(str(db_path))
        try:
            rows = conn.execute(
                "SELECT entity_iid, entity_did, name, x, y, z FROM zone_spawns WHERE zone_slug = ?",
                (catalog_zone_slug(self.zone_slug),),
            ).fetchall()
            for iid_hex, did, nm, sx, sy, sz in rows:
                try:
                    iid_b = bytes.fromhex(iid_hex)
                except ValueError:
                    continue
                if len(iid_b) == 8:
                    self.spawn_names[iid_b] = (int(did), str(nm or ""))
                    # (0, 0, 0) means the import never saw where it stands: keep the quest script's
                    # position, or none (a monster sent "home" to the zone origin vanishes).
                    if iid_b == shore_guide and iid_b in stream_positions:
                        continue
                    if sx is not None and sy is not None and (sx, sy, sz or 0.0) != (0.0, 0.0, 0.0):
                        self.spawn_pos[iid_b] = (float(sx), float(sy), float(sz or 0.0))
        except sqlite3.Error:
            pass
        finally:
            conn.close()

    def _get_or_create_monster(self, target_iid: bytes) -> Optional[LiveMonster]:
        if target_iid in self.monsters:
            return self.monsters[target_iid]
        if target_iid in self.quest_friendly:
            return None
        did, raw_name = self.spawn_names.get(target_iid, (0, ""))
        clean_name = raw_name.split("[")[0].strip() if raw_name else f"Foe ({target_iid[:2].hex().upper()})"
        low = clean_name.lower()
        # Do not attack friendly NPCs / doors / shrines!
        if any(w in low for w in _NON_HOSTILE_WORDS) and not any(w in low for w in _HOSTILE_WORDS):
            return None
        if did in _STORY_NPC_DIDS:
            return None
        from .live_rules import classify_monster_traits, parse_difficulty
        from .templates import monster_for

        diff = parse_difficulty(self.difficulty)
        real = monster_for(did, clean_name)
        if real is not None:
            # The object's own template (client_gamelogic.dat): real name, hostility, HP and challenge.
            if not real.hostile or _is_friendly_name(real.name):
                # Story NPCs (Jeets, Talbron) are marked as attacking players in their templates.
                return None
            rname = real.name or clean_name
            traits = classify_monster_traits(rname, real.level)
            scaled_hp = max(1, int(round(real.max_hp * diff.hp_mult)))
            mob = LiveMonster(
                iid=target_iid,
                entity_did=did,
                name=rname,
                max_hp=scaled_hp,
                hp=scaled_hp,
                ac=max(5, real.ac + diff.ac_mod),
                attack_bonus=real.attack_bonus + diff.atk_mod,
                damage_max=max(2, int(round(real.damage_max * diff.dmg_mult))),
                xp_reward=max(1, int(round(real.xp * diff.xp_mult))),
                gold_reward=max(1, int(real.challenge * 8) or 2),
                home=self.spawn_pos.get(target_iid),
                dr=traits.dr,
                dr_bypass=traits.dr_bypass,
                fortification=traits.fortification,
                spell_resistance=traits.spell_resistance,
                creature_type=traits.creature_type,
                immunities=traits.immunities,
                vulnerabilities=traits.vulnerabilities,
                is_caster=traits.is_caster,
                caster_spells=traits.caster_spells,
                blood_frenzy=traits.blood_frenzy,
                fort_save=real.fort + diff.save_mod,
                ref_save=real.reflex + diff.save_mod,
                will_save=real.will + diff.save_mod,
                level=max(1, real.level),
                damage_bonus=real.damage_bonus,
            )
            if real.kit is not None:
                self._apply_kit(mob, real.kit)
            self.monsters[target_iid] = mob
            return mob
        # Assign authentic low-level DDO stats based on creature type
        if "boss" in low or "priestess" in low or "devourer" in low or "jacoby" in low or "flayer" in low:
            mhp, mac, matk, mdmg, mxp, mgold = 45, 14, 4, 6, 350, 25
        elif "sahuagin" in low or "skeleton" in low or "zombie" in low:
            mhp, mac, matk, mdmg, mxp, mgold = 22, 12, 3, 5, 125, 10
        elif "spider" in low or "rat" in low or "kobold" in low or "vermin" in low:
            mhp, mac, matk, mdmg, mxp, mgold = 14, 11, 2, 4, 75, 5
        else:
            mhp, mac, matk, mdmg, mxp, mgold = 20, 12, 3, 5, 100, 8
        traits = classify_monster_traits(clean_name, max(1, mhp // 10))
        scaled_hp = max(1, int(round(mhp * diff.hp_mult)))
        mob = LiveMonster(
            iid=target_iid,
            entity_did=did,
            name=clean_name,
            max_hp=scaled_hp,
            hp=scaled_hp,
            ac=max(5, mac + diff.ac_mod),
            attack_bonus=matk + diff.atk_mod,
            damage_max=max(2, int(round(mdmg * diff.dmg_mult))),
            xp_reward=max(1, int(round(mxp * diff.xp_mult))),
            gold_reward=mgold,
            home=self.spawn_pos.get(target_iid),
            dr=traits.dr,
            dr_bypass=traits.dr_bypass,
            fortification=traits.fortification,
            spell_resistance=traits.spell_resistance,
            creature_type=traits.creature_type,
            immunities=traits.immunities,
            vulnerabilities=traits.vulnerabilities,
            is_caster=traits.is_caster,
            caster_spells=traits.caster_spells,
            blood_frenzy=traits.blood_frenzy,
            fort_save=max(0, mhp // 12 + 1) + diff.save_mod,
            ref_save=max(0, mhp // 12) + diff.save_mod,
            will_save=max(0, mhp // 12) + diff.save_mod,
        )
        self.monsters[target_iid] = mob
        return mob

    def _apply_kit(self, mob: LiveMonster, kit) -> None:
        """Give `mob` the attacks, spells and resistances its template declares (monster_ai.MonsterKit).

        A caster whose spells can't be read from the client data fights as ranged (if it has a
        missile) or melee, rather than standing back with nothing to cast."""
        mob.attacks = tuple(kit.attacks)
        mob.spell_resistance = max(mob.spell_resistance, int(kit.spell_resistance))
        mob.energy_resist = dict(kit.energy_resist)
        mob.prr, mob.mrr = int(kit.prr), int(kit.mrr)
        role = kit.role
        if kit.spells:
            from .spells import spell_info

            usable = []
            for did in kit.spells[:12]:
                try:
                    info = spell_info(did)
                except Exception:
                    info = None
                if info is not None and info.dice:
                    usable.append(info)
            mob.spells = tuple(usable)
            if not any(sp.harmful for sp in usable):
                role = "ranged" if kit.missile_did else "melee"
        mob.role = role

    def populate_monsters(self) -> int:
        """Create every hostile monster the client was sent in this zone's stream, up front.

        Monsters used to exist only once you attacked them, so they couldn't notice you first, and
        patrol routes (assigned at zone load) found nobody to walk them. Only objects whose own
        template says they are hostile creatures are created here; anything else still waits until
        it is attacked."""
        from .templates import WEENIE_TYPE_MONSTER, monster_for

        made = 0
        for iid in sorted(self.streamed_iids):
            if iid in self.monsters or iid in self.quest_friendly or iid not in self.spawn_pos:
                continue
            did, raw_name = self.spawn_names.get(iid, (0, ""))
            if not did:
                continue
            try:
                real = monster_for(did, (raw_name or "").split("[")[0].strip())
            except Exception:
                real = None
            # Only real creatures (WeenieType 65615): NPC templates can carry NPC_AttackPlayers too.
            if real is None or not real.hostile or real.weenie_type != WEENIE_TYPE_MONSTER:
                continue
            if did in _STORY_NPC_DIDS or _is_friendly_name(real.name) or _is_friendly_name(raw_name):
                continue
            if self._get_or_create_monster(iid) is not None:
                made += 1
        return made

    def build_player_stats_sync_packet(self, session: TurbineSession) -> bytes:
        """Build a live `04 40 ... 5f` packet syncing the character's REAL abilities, HP, and SP!"""
        subs = [
            build_self_prop_sub_object(self.next_sub_seq(), PROP_STRENGTH, encode_signed_int32_wire(self.abilities["STR"])),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_DEXTERITY, encode_signed_int32_wire(self.abilities["DEX"])),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_CONSTITUTION, encode_signed_int32_wire(self.abilities["CON"])),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_INTELLIGENCE, encode_signed_int32_wire(self.abilities["INT"])),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_WISDOM, encode_signed_int32_wire(self.abilities["WIS"])),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_CHARISMA, encode_signed_int32_wire(self.abilities["CHA"])),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_MAX_HIT_POINTS, encode_signed_int32_wire(self.max_hp)),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_HIT_POINTS, encode_signed_int32_wire(self.hp)),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_MAX_SPELL_POINTS, encode_signed_int32_wire(self.max_sp)),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_SPELL_POINTS, encode_signed_int32_wire(self.sp)),
            build_self_prop_sub_object(self.next_sub_seq(), 0x000002AC, b"\x00"),  # Ensure Movement_Frozen = False!
            # The Grotto/Shipwreck Shore capture ends while the wake-up script still has the player in
            # combat mode (the live server clears it a few seconds later, packet #338 in shipwreck_shore).
            # Leaving it set kept the client in a scripted/combat UI state.
            build_self_prop_sub_object(self.next_sub_seq(), PROP_IN_COMBAT_MODE, b"\x00"),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_IN_COMBAT, b"\x00"),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_NOT_DETECTABLE, b"\x00"),
            *self._class_sync_subs(),
            *self._action_point_subs(),
            build_server_chat_sub_object(
                self.next_chat_seq(),
                self.next_msg_seq(),
                f"[Offline] {self.player_name} ({self.class_name} Lv{self.level}) ready! "
                f"HP {self.hp}/{self.max_hp} | SP {self.sp}/{self.max_sp} | Commands: !tp <zone>, !rest, !stats",
            ),
        ]
        return pack_combat_sub_objects(session, subs)

    def _class_sync_subs(self) -> list[bytes]:
        """Sync `Character_Class`, `Character_PrimaryClass_Cache`, and `Character_<Class>Level`."""
        cls_info = CLASS_DID_INFO.get(self.class_did)
        if cls_info is None:
            return []
        target_pid = cls_info[0]
        subs: list[bytes] = []
        for old_pid in _RECORDED_CLASS_LEVEL_PIDS:
            if old_pid != target_pid:
                subs.append(build_self_prop_sub_object(self.next_sub_seq(), old_pid, encode_signed_int32_wire(0)))
        subs.append(build_self_prop_sub_object(self.next_sub_seq(), target_pid, encode_signed_int32_wire(self.level)))
        class_le = struct.pack("<I", self.class_did & 0xFFFFFFFF)
        subs.append(build_self_prop_sub_object(self.next_sub_seq(), PROP_CHARACTER_CLASS, class_le))
        subs.append(build_private_prop_sub_object(self.next_chat_seq(), PROP_PRIMARY_CLASS_CACHE, class_le))
        return subs

    def _action_point_subs(self) -> list[bytes]:
        """Advancement_TotalActionPoints / _ActionPointsSpent, when the client data is available."""
        from .enhancements import property_id, total_action_points

        subs = []
        for name, value in (
            ("Advancement_TotalActionPoints", total_action_points(self.level)),
            ("Advancement_ActionPointsSpent", self.ap_spent),
        ):
            pid = property_id(name)
            if pid:
                subs.append(build_self_prop_sub_object(self.next_sub_seq(), pid, encode_signed_int32_wire(value)))
        return subs

    def build_train_enhancements(self, session: TurbineSession, ranks: list) -> list[bytes]:
        """Grant enhancement ranks named in a client request (see enhancements.py) and spend their AP."""
        from .enhancements import total_action_points

        subs: list[bytes] = []
        for enh in ranks:
            if enh.did in self.enh_owned:
                continue
            left = total_action_points(self.level) - self.ap_spent
            if enh.cost > left or (enh.level_required and self.level < enh.level_required):
                msg = f"[ENH] Can't train {enh.name} (rank {enh.rank}): needs {enh.cost} AP, level {enh.level_required or 1}; {left} AP left."
            else:
                self.enh_owned.add(enh.did)
                self.enh_costs[enh.did] = int(enh.cost)
                self.ap_spent += enh.cost
                subs.append(build_self_prop_sub_object(self.next_sub_seq(), enh.counter_id, encode_signed_int32_wire(1)))
                msg = f"[ENH] Trained {enh.name} (rank {enh.rank}) for {enh.cost} AP; {left - enh.cost} AP left."
            subs.append(build_server_chat_sub_object(self.next_chat_seq(), self.next_msg_seq(), msg))
        if not subs:
            return []
        subs += self._action_point_subs()
        return [pack_combat_sub_objects(session, subs)]

    def restore_enhancements(self, saved: dict[int, int]) -> list[bytes]:
        """Restore saved `{enh_did: ap_cost}` ranks on zone entry and return property sync sub-objects."""
        from .enhancements import enhancement_for

        subs: list[bytes] = []
        self.enh_owned.clear()
        self.enh_costs.clear()
        self.ap_spent = 0
        for did, cost in saved.items():
            self.enh_owned.add(int(did))
            self.enh_costs[int(did)] = max(1, int(cost))
            self.ap_spent += max(1, int(cost))
            enh = enhancement_for(int(did))
            if enh is not None and enh.counter_id:
                subs.append(build_self_prop_sub_object(self.next_sub_seq(), enh.counter_id, encode_signed_int32_wire(1)))
        if saved:
            subs += self._action_point_subs()
        return subs

    def build_reset_enhancements(self, session: TurbineSession) -> list[bytes]:
        """Refund all spent enhancement Action Points and reset Enhancement counters to 0."""
        from .enhancements import enhancement_for, total_action_points

        subs: list[bytes] = []
        refunded = self.ap_spent
        count = len(self.enh_owned)
        for did in list(self.enh_owned):
            enh = enhancement_for(did)
            if enh is not None and enh.counter_id:
                subs.append(build_self_prop_sub_object(self.next_sub_seq(), enh.counter_id, encode_signed_int32_wire(0)))
        self.enh_owned.clear()
        self.enh_costs.clear()
        self.ap_spent = 0
        subs += self._action_point_subs()
        ap_total = total_action_points(self.level)
        subs.append(
            build_server_chat_sub_object(
                self.next_chat_seq(),
                self.next_msg_seq(),
                f"[Trainer] Reset {count} enhancement(s), refunding {refunded} AP ({ap_total}/{ap_total} AP available).",
            )
        )
        return [pack_combat_sub_objects(session, subs)]

    def build_rest_packets(self, session: TurbineSession) -> list[bytes]:
        """Restore player HP & SP to full and send live S->C property deltas + chat message."""
        self.hp = self.max_hp
        self.sp = self.max_sp
        swap_note = ""
        if self._resolve_casting_class() is not None:
            self.shrine_swapping_ready = True
            swap_note = " Spellbook swapping unlocked until you enter combat."
        subs = [
            build_self_prop_sub_object(self.next_sub_seq(), PROP_HIT_POINTS, encode_signed_int32_wire(self.hp)),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_SPELL_POINTS, encode_signed_int32_wire(self.sp)),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_IN_COMBAT, b"\x00"),
            build_server_chat_sub_object(
                self.next_chat_seq(),
                self.next_msg_seq(),
                f"[Shrine] Rested! HP restored to {self.hp}/{self.max_hp}, SP restored to {self.sp}/{self.max_sp}.{swap_note}",
            ),
        ]
        return [pack_combat_sub_objects(session, subs)]

    # ------------------------------------------------------------------ player attacks

    def _weapon_stats(self) -> Optional["rules.WeaponStats"]:
        """The equipped weapon's own numbers from its template, when the client data is available."""
        if not self.weapon_did:
            return None
        cache = self.__dict__.setdefault("_weapon_stats_cache", {})
        if self.weapon_did not in cache:
            try:
                from .templates import template_properties
                props = template_properties(self.weapon_did)
            except Exception:
                props = None
            cache[self.weapon_did] = rules.weapon_stats(props) if props else None
        return cache[self.weapon_did]

    def _weapon_profile(self) -> tuple[int, int, bool, bool]:
        """(crit_threat_min, crit_mult, is_ranged, two_handed) for the equipped weapon."""
        ws = self._weapon_stats()
        if ws is not None:
            two_h = self.weapon_two_handed or _WEAPON_TYPE_STYLE.get(ws.weapon_type, (0, 0, False, False))[2]
            return ws.threat_min, ws.crit_multiplier, ws.ranged, two_h
        if self.weapon_did in _WEAPON_CRIT_BY_DID:
            crit_min, crit_mult, ranged = _WEAPON_CRIT_BY_DID[self.weapon_did]
            return crit_min, crit_mult, ranged, (self.weapon_did in _TWO_HANDED_DIDS or self.weapon_two_handed)
        cstyle = self.combat_style()
        ranged = cstyle in (
            COMBAT_STYLE_BOW, COMBAT_STYLE_CROSSBOW, COMBAT_STYLE_REPEATING_CROSSBOW,
            COMBAT_STYLE_DUAL_CROSSBOW, COMBAT_STYLE_THROWN,
        )
        return 20, 2, ranged, self.weapon_two_handed

    def _attack_bonus_for(self, ranged: bool, now: Optional[float] = None) -> int:
        """Class/multiclass BAB + STR (melee) or DEX (ranged / Finesse) + weapon enh + buffs/passive."""
        from .live_rules import multiclass_bab, stack_bonuses

        ts = time.time() if now is None else now
        str_mod = (self.effective_ability("STR", ts) - 10) // 2
        dex_mod = (self.effective_ability("DEX", ts) - 10) // 2
        use_dex = ranged or self.weapon_did == 0x7000B8F4 or (self.weapon_finesse and dex_mod > str_mod)
        mod = dex_mod if use_dex else str_mod
        base = multiclass_bab(self._class_levels_map(), self.level)
        atk_bonuses: list[tuple[str, int]] = [
            (b.bonus_type, b.bonus) for b in self.active_buffs.values() if b.stat == "attack" and b.expires_at > ts
        ]
        atk_bonuses.extend(self._all_passive_bonuses().get("attack", ()))
        atk_buff = stack_bonuses(atk_bonuses)
        if use_dex:
            return base + mod + atk_buff + self.weapon_enhancement
        stance_pen = -2 if self.defensive_fighting else 0
        lvl1_base = _base_attack_bonus(_ARCHETYPE_BASE.get(self.class_name, self.class_name), 1)
        return max(self.attack_bonus + (base - lvl1_base), base + mod) + atk_buff + self.weapon_enhancement + stance_pen

    def _roll_weapon_damage(
        self, r: random.Random, ranged: bool, two_handed: bool, now: Optional[float] = None
    ) -> int:
        from .live_rules import stack_bonuses

        ts = time.time() if now is None else now
        str_mod = (self.effective_ability("STR", ts) - 10) // 2
        dmg_bonuses: list[tuple[str, int]] = [
            (b.bonus_type, b.bonus) for b in self.active_buffs.values() if b.stat == "damage" and b.expires_at > ts
        ]
        dmg_bonuses.extend(self._all_passive_bonuses().get("damage", ()))
        dmg_buff = stack_bonuses(dmg_bonuses)
        ws = self._weapon_stats()
        if ws is not None and rules.dice_max(ws.dice) > 0:
            dmg = rules.roll_dice(ws.dice, r)
        else:
            dmg = r.randint(1, max(1, self.weapon_damage_max))
        if not ranged or (ws is not None and ws.thrown):
            dmg += int(str_mod * 1.5) if (two_handed and str_mod > 0) else str_mod
        return max(1, dmg + dmg_buff + self.weapon_enhancement)

    def _engage(self, mob: LiveMonster, now: float) -> None:
        self.shrine_swapping_ready = False
        mob.last_player_hit_ts = now
        mob.returning = False
        if not mob.engaged:
            mob.engaged = True
            mob.next_swing_ts = now + MONSTER_FIRST_SWING_SEC

    # ------------------------------------------------------------------ action scripts

    def combat_style(self) -> int:
        style = _WEAPON_STYLE_BY_DID.get(self.weapon_did)
        if style:
            return style[1]
        if self.equipped_weapon_iid:
            if self.active_combat_style != COMBAT_STYLE_UNARMED:
                return self.active_combat_style
            if self.equipped_combat_style != COMBAT_STYLE_UNARMED:
                return self.equipped_combat_style
        ws = self._weapon_stats()
        if ws is not None and ws.weapon_type in _WEAPON_TYPE_STYLE:
            return _WEAPON_TYPE_STYLE[ws.weapon_type][1]
        low = (self.weapon_name or "").lower()
        if "crossbow" in low:
            return COMBAT_STYLE_CROSSBOW
        if "bow" in low:
            return COMBAT_STYLE_BOW
        if any(k in low for k in ("shuriken", "dart", "throwing")):
            return COMBAT_STYLE_THROWN
        if "great axe" in low or "greataxe" in low:
            return COMBAT_STYLE_AXE
        return COMBAT_STYLE_UNARMED

    def _action_where(self) -> dict:
        return {
            "landblock": self.cell_id,
            "pos_flags": self.pos_flags,
            "room": self.room,
            "xyz": (self.pos_x, self.pos_y, self.pos_z),
            "yaw": self.yaw_byte,
        }

    def _action_subs(self, parts: list[tuple[str, bytes]]) -> list[bytes]:
        """`04 40` sub-objects for ActionPlayer output (all share the player property channel)."""
        subs = []
        for kind, body in parts:
            op = {"4e": b"\x4E", "5f": b"\x5F", "4d": b"\x4D"}[kind]
            prefix = b"\x04\x40\x01\x00" + struct.pack("<H", self.next_sub_seq()) + op
            subs.append(_encode_compact_len_5f(prefix, len(body)) + body)
        return subs

    def attack_animation_subs(self, player_iid: bytes, target_iid: Optional[bytes], now: float) -> list[bytes]:
        """The weapon's next combo swing (the client animates whatever action the server runs)."""
        act = self.actions.next_attack(self.combat_style(), now)
        if act is None:
            return []
        return self._action_subs(self.actions.start(act, player_iid, self._action_where(), target_iid, turbine_server_time()))

    def start_item_use(self, session: TurbineSession, player_iid: bytes, item_iid: bytes) -> list[bytes]:
        """Begin using an inventory item: play its use action (the item's `Usage@Usable.m_didAction`,
        e.g. a tome's 10 s "Reading..." bar) and finish when the bar does (see `due_item_uses`)."""
        from .action_script import action_hold_seconds
        from .templates import template_properties

        key = item_iid[:8]
        if any(k == key for _t, k in self.pending_uses):
            return []
        item_did = self.registered_items.get(key, (0, ""))[0]
        action = 0
        try:
            v = (template_properties(item_did) or {}).get("Usage@Usable.m_didAction") if item_did else None
            action = int(v, 16) if isinstance(v, str) else int(v or 0)
        except (TypeError, ValueError):
            action = 0
        act = self.actions.library.resolve(action, self.combat_style(), 0) if action else None
        hold = action_hold_seconds(action, 0.0) if act is not None else 0.0
        self.pending_uses.append((time.time() + hold, key))
        if act is None:
            return []
        subs = self._action_subs(self.actions.start(act, player_iid, self._action_where(), key, turbine_server_time()))
        return [pack_combat_sub_objects(session, subs)] if subs else []

    def start_object_skill_use(self, session: TurbineSession, player_iid: bytes, obj_iid: bytes) -> list[bytes]:
        """Use an object that needs a skill (a trap's control panel, a lock): play the skill's
        progress action and roll the check when it finishes (see `due_skill_uses`)."""
        from .skills import skill_use_for

        key = obj_iid[:8]
        if key in self.disabled_objects or any(k == key for _t, k, _u in self.pending_skill_uses):
            return []
        did = self.spawn_names.get(key, (0, ""))[0]
        use = skill_use_for(did) if did else None
        if use is None:
            return []
        self.pending_skill_uses.append((time.time() + use.hold, key, use))
        act = self.actions.library.resolve(use.action, self.combat_style(), 0)
        if act is None:
            return []
        subs = self._action_subs(self.actions.start(act, player_iid, self._action_where(), key, turbine_server_time()))
        return [pack_combat_sub_objects(session, subs)] if subs else []

    def due_skill_uses(self, session: TurbineSession, now: Optional[float] = None, rng: Optional[random.Random] = None) -> list[bytes]:
        """Finish skill uses whose progress bar has ended: roll, disable the object on success."""
        from .skills import SKILL_LABELS, roll_check, skill_bonus

        now = time.time() if now is None else now
        done = [(k, u) for t, k, u in self.pending_skill_uses if t <= now]
        self.pending_skill_uses = [(t, k, u) for t, k, u in self.pending_skill_uses if t > now]
        out: list[bytes] = []
        for key, use in done:
            label = SKILL_LABELS.get(use.skill, use.skill.replace("Skill_", ""))
            bonus = skill_bonus(use.skill, self.class_name, self.level, self.abilities.get(use.ability, 10))
            result, total = roll_check(use, bonus, rng)
            subs: list[bytes] = []
            if result == "success":
                self.disabled_objects.add(key)
                self.entity_seqs.setdefault(key, 1)
                subs.append(build_entity_prop_sub_object(self.next_entity_seq(key), key, PROP_TOGGLE_STATE, b"\x01"))
                msg = f"[{label}] Success ({total} vs DC {use.dc})."
            elif result == "untrained":
                msg = f"[{label}] You need training in {label} to do that."
            elif result == "critical":
                msg = f"[{label}] Critical failure ({total} vs DC {use.dc})!"
            else:
                msg = f"[{label}] Failed ({total} vs DC {use.dc}). Try again."
            subs.append(build_server_chat_sub_object(self.next_chat_seq(), self.next_msg_seq(), msg))
            out.append(pack_combat_sub_objects(session, subs))
        return out

    def due_item_uses(self, now: Optional[float] = None) -> list[bytes]:
        """Item iids whose use has finished."""
        now = time.time() if now is None else now
        done = [k for t, k in self.pending_uses if t <= now]
        self.pending_uses = [(t, k) for t, k in self.pending_uses if t > now]
        return done

    def handle_client_action(
        self,
        session: TurbineSession,
        player_iid: bytes,
        requested: int,
        target_iid: Optional[bytes],
        *,
        cancel: bool = False,
    ) -> list[bytes]:
        """Run a non-attack action the client asked for (search, sneak, defensive fighting, rest, stances, ...)."""
        now = time.time()
        dedup_key = (requested, cancel)
        if now - self.last_client_action.get(dedup_key, 0.0) < 0.8:
            return []
        self.last_client_action[dedup_key] = now
        if self.life_state != LIFE_ALIVE:
            return []
        if requested == ACTION_SNEAK:
            return self.toggle_stealth(session, player_iid=player_iid, enabled=not cancel)
        if requested == ACTION_SEARCH:
            return self.perform_search(session, player_iid)
        if requested == ACTION_BLOCK:
            return self.toggle_blocking(session, enabled=not cancel)
        if requested == ACTION_DEFENSIVE_FIGHTING:
            out = self.toggle_defensive_fighting(session, enabled=not cancel)
            if not cancel:
                act = self.actions.library.resolve(requested, self.combat_style(), 0)
                if act is not None:
                    subs = self._action_subs(self.actions.start(act, player_iid, self._action_where(), target_iid, turbine_server_time()))
                    if subs:
                        out.insert(0, pack_combat_sub_objects(session, subs))
            return out
        act = self.actions.library.resolve(requested, self.combat_style(), 0)
        if act is None:
            return []
        subs = self._action_subs(self.actions.start(act, player_iid, self._action_where(), target_iid, turbine_server_time()))
        subs += self._action_subs(self.actions.followup(player_iid, self._action_where(), target_iid, turbine_server_time()))
        return [pack_combat_sub_objects(session, subs)] if subs else []

    def handle_free_swing(self, session: TurbineSession, player_iid: bytes) -> list[bytes]:
        """Play the equipped weapon's swing/shot combo when attacking without a selected target."""
        now = time.time()
        if (now - self.last_attack_ts) < 0.65 or self.life_state != LIFE_ALIVE:
            return []
        self.last_attack_ts = now
        swing = self.attack_animation_subs(player_iid, None, now)
        if not swing:
            return []
        subs = [build_self_prop_sub_object(self.next_sub_seq(), PROP_IN_COMBAT_MODE, b"\x01"), *swing]
        return [pack_combat_sub_objects(session, subs)]

    def is_breakable(self, target_iid: bytes) -> bool:
        did, raw_name = self.spawn_names.get(target_iid[:8], (0, ""))
        if did in _BREAKABLE_DIDS:
            return True
        low = (raw_name or "").split("[")[0].strip().lower()
        return any(w in low.split() for w in _BREAKABLE_WORDS)

    def break_object(self, target_iid: bytes) -> list[bytes]:
        """Smash a barrel/crate the way the live server did: toggled, walk-through, break animation."""
        key = target_iid[:8]
        if key in self.broken:
            return []
        self.broken.add(key)
        # live: a zone object's own update channel starts at #1 (it has no #0 update)
        self.entity_seqs.setdefault(key, 1)
        return [
            build_entity_prop_sub_object(self.next_entity_seq(key), key, PROP_TOGGLE_STATE, b"\x01"),
            build_entity_prop_sub_object(self.next_entity_seq(key), key, PROP_ETHEREALITY_TYPE, struct.pack("<I", ETHEREAL_BROKEN)),
            build_entity_prop_sub_object(self.next_entity_seq(key), key, PROP_TOGGLE_IN_TRANSITION, b"\x01"),
            build_entity_prop_sub_object(self.next_entity_seq(key), key, PROP_TOGGLE_IN_TRANSITION, b"\x00"),
        ]

    def toggle_blocking(self, session: TurbineSession, *, enabled: Optional[bool] = None) -> list[bytes]:
        self.blocking_active = (not self.blocking_active) if enabled is None else bool(enabled)
        state = "ACTIVE (+2 AC, blocking DR)" if self.blocking_active else "OFF"
        return [
            build_server_chat_packet(
                session, f"[Combat] Blocking is now {state}.",
                seq_u16=self.next_chat_seq(), msg_counter=self.next_msg_seq(),
            )
        ]

    def toggle_power_attack(self, session: TurbineSession, *, enabled: Optional[bool] = None) -> list[bytes]:
        self.power_attack = (not self.power_attack) if enabled is None else bool(enabled)
        if self.power_attack:
            self.precision_active = False
        state = "ON (-5 Attack, +5/+10 Damage)" if self.power_attack else "OFF"
        return [
            build_server_chat_packet(
                session, f"[Stance] Power Attack: {state}.",
                seq_u16=self.next_chat_seq(), msg_counter=self.next_msg_seq(),
            )
        ]

    def toggle_precision(self, session: TurbineSession, *, enabled: Optional[bool] = None) -> list[bytes]:
        self.precision_active = (not self.precision_active) if enabled is None else bool(enabled)
        if self.precision_active:
            self.power_attack = False
        state = "ON (+2 Attack, -25% Enemy Fortification)" if self.precision_active else "OFF"
        return [
            build_server_chat_packet(
                session, f"[Stance] Precision: {state}.",
                seq_u16=self.next_chat_seq(), msg_counter=self.next_msg_seq(),
            )
        ]

    def toggle_metamagic(self, session: TurbineSession, name: str) -> list[bytes]:
        key = (name or "").strip().lower()
        if not key:
            active = ", ".join(sorted(self.metamagic)) or "none"
            return [
                build_server_chat_packet(
                    session, f"[Metamagic] Active: {active}. Toggle with !meta <maximize|empower|extend|quicken>.",
                    seq_u16=self.next_chat_seq(), msg_counter=self.next_msg_seq(),
                )
            ]
        if key not in _METAMAGIC_COSTS:
            return [
                build_server_chat_packet(
                    session, f"[Metamagic] Unknown {name!r}. Choose: maximize, empower, extend, quicken.",
                    seq_u16=self.next_chat_seq(), msg_counter=self.next_msg_seq(),
                )
            ]
        if key in self.metamagic:
            self.metamagic.discard(key)
            state = "OFF"
        else:
            self.metamagic.add(key)
            state = f"ON (+{_METAMAGIC_COSTS[key]} SP)"
        return [
            build_server_chat_packet(
                session, f"[Metamagic] {key.title()}: {state}.",
                seq_u16=self.next_chat_seq(), msg_counter=self.next_msg_seq(),
            )
        ]

    def equip_backpack_item(self, session: TurbineSession, player_iid: bytes, query: str) -> list[bytes]:
        """Equip a backpack item into Armor, Weapon1, Weapon2/Shield, or an Accessory slot."""
        from .live_rules import lookup_item_rules

        found = self.find_backpack_item(query)
        if found is None:
            return [
                build_server_chat_packet(
                    session, f"[Equip] No unequipped backpack item matching {query!r}.",
                    seq_u16=self.next_chat_seq(), msg_counter=self.next_msg_seq(),
                )
            ]
        item_iid, item_did, item_name, _price = found
        ir = lookup_item_rules(item_name)
        low = item_name.lower()
        subs: list[bytes] = []
        slot_key = "weapon1"
        if ir and ir.shield_bonus > 0 or any(k in low for k in ("shield", "buckler", "tower")):
            slot_key = "weapon2"
        elif (ir and ir.armor_bonus > 0) or any(k in low for k in ("chainshirt", "chainmail", "plate", "armor", "leather", "robe", "brigandine", "breastplate")):
            slot_key = "armor"
        elif ir and ir.slot and ir.slot.lower() not in ("weapon", "mainhand", ""):
            slot_key = ir.slot.lower().replace(" ", "")
        elif self.equipped_weapon_iid and not self.weapon_two_handed and any(k in low for k in ("dagger", "shortsword", "rapier", "kukri", "scimitar", "kama")):
            slot_key = "weapon2"

        if slot_key == "weapon1":
            subs.extend(self.apply_equip_actions(player_iid, [(0x70002530, item_iid[:8])]))
            self.equipped_slots["weapon1"] = (item_iid[:8], item_did, item_name)
        elif slot_key == "armor":
            self.equipped_slots["armor"] = (item_iid[:8], item_did, item_name)
            subs.append(build_entity_prop_sub_object(
                self.next_entity_seq(item_iid[:8]), item_iid[:8], PROP_CONTAINER_SLOT,
                struct.pack("<I", SLOT_EQUIP_ARMOR), channel=self.entity_channel_for(item_iid[:8]),
            ))
            subs.append(build_private_prop_sub_object(self.next_chat_seq(), PROP_CACHED_ARMOR, item_iid[:8]))
        elif slot_key == "weapon2":
            self.equipped_slots["weapon2"] = (item_iid[:8], item_did, item_name)
            subs.append(build_entity_prop_sub_object(
                self.next_entity_seq(item_iid[:8]), item_iid[:8], PROP_CONTAINER_SLOT,
                struct.pack("<I", SLOT_EQUIP_WEAPON2), channel=self.entity_channel_for(item_iid[:8]),
            ))
            subs.append(build_private_prop_sub_object(self.next_chat_seq(), PROP_CACHED_WEAPON2, item_iid[:8]))
            if ir and ir.shield_bonus > 0:
                self.active_combat_style = COMBAT_STYLE_SHIELD
            else:
                self.active_combat_style = COMBAT_STYLE_DUAL
        else:
            self.equipped_slots[slot_key] = (item_iid[:8], item_did, item_name)

        subs.append(build_server_chat_sub_object(
            self.next_chat_seq(), self.next_msg_seq(),
            f"[Equip] Equipped {item_name} in [{slot_key}] (Effective AC {self.effective_ac()}).",
        ))
        return [pack_combat_sub_objects(session, subs[i : i + 8]) for i in range(0, len(subs), 8)]

    def unequip_slot(self, session: TurbineSession, player_iid: bytes, slot_name: str) -> list[bytes]:
        key = (slot_name or "").strip().lower()
        if key == "weapon1" and self.equipped_weapon_iid:
            subs = self.apply_equip_actions(player_iid, [(0x70002544, self.equipped_weapon_iid[:8])])
            self.equipped_slots.pop("weapon1", None)
            subs.append(build_server_chat_sub_object(self.next_chat_seq(), self.next_msg_seq(), "[Equip] Unequipped main-hand weapon."))
            return [pack_combat_sub_objects(session, subs[i : i + 8]) for i in range(0, len(subs), 8)]
        if key not in self.equipped_slots:
            return [
                build_server_chat_packet(
                    session, f"[Equip] Nothing equipped in [{key}].",
                    seq_u16=self.next_chat_seq(), msg_counter=self.next_msg_seq(),
                )
            ]
        item_iid, _did, nm = self.equipped_slots.pop(key)
        subs: list[bytes] = []
        bp_slot = self._alloc_backpack_slot(item_iid)
        subs.append(build_entity_prop_sub_object(
            self.next_entity_seq(item_iid), item_iid, PROP_CONTAINER_SLOT,
            struct.pack("<I", bp_slot), channel=self.entity_channel_for(item_iid),
        ))
        if key == "armor":
            subs.append(build_private_prop_sub_object(self.next_chat_seq(), PROP_CACHED_ARMOR, b"\x00" * 8))
        elif key == "weapon2":
            subs.append(build_private_prop_sub_object(self.next_chat_seq(), PROP_CACHED_WEAPON2, b"\x00" * 8))
            self.active_combat_style = self.equipped_combat_style
        subs.append(build_server_chat_sub_object(
            self.next_chat_seq(), self.next_msg_seq(),
            f"[Equip] Unequipped {nm} from [{key}] (Effective AC {self.effective_ac()}).",
        ))
        return [pack_combat_sub_objects(session, subs[i : i + 8]) for i in range(0, len(subs), 8)]

    def perform_tactical_attack(
        self,
        session: TurbineSession,
        player_iid: bytes,
        kind: str,
        target_iid: Optional[bytes],
        rng: Optional[random.Random] = None,
    ) -> list[bytes]:
        """Execute Cleave (AoE), Trip (Prone), Sunder (-5 AC), or Stunning Blow (Stunned)."""
        now = time.time()
        k = (kind or "").strip().lower()
        cd_map = {"cleave": 5.0, "trip": 10.0, "sunder": 10.0, "stun": 12.0}
        if k not in cd_map or self.life_state != LIFE_ALIVE:
            return []
        cd_until = self.tactical_cooldowns.get(k, 0.0)
        if rng is None and now < cd_until:
            rem = max(0.1, cd_until - now)
            return [
                build_server_chat_packet(
                    session, f"[Tactical] {k.title()} is recharging ({rem:.1f}s left).",
                    seq_u16=self.next_chat_seq(), msg_counter=self.next_msg_seq(),
                )
            ]
        self.tactical_cooldowns[k] = now + cd_map[k]
        r = rng or random
        subs: list[bytes] = []

        if k == "cleave":
            targets: list[LiveMonster] = []
            for m in self.monsters.values():
                if not m.alive:
                    continue
                if m.pos is None or math.hypot(m.pos[0] - self.pos_x, m.pos[1] - self.pos_y) <= 4.5:
                    targets.append(m)
            if not targets and target_iid:
                m = self._get_or_create_monster(target_iid)
                if m and m.alive:
                    targets.append(m)
            if not targets:
                return [
                    build_server_chat_packet(
                        session, "[Tactical] Cleave hits nothing in melee range.",
                        seq_u16=self.next_chat_seq(), msg_counter=self.next_msg_seq(),
                    )
                ]
            parts: list[str] = []
            for mob in targets:
                dmg = self._roll_weapon_damage(r, False, self.weapon_two_handed, now) + 2
                if mob.is_incapacitated(now):
                    dmg = int(round(dmg * 1.5))
                mob.hp = max(0, mob.hp - dmg)
                self._engage(mob, now)
                subs.append(build_entity_prop_sub_object(
                    self.next_entity_seq(mob.iid), mob.iid, PROP_HIT_POINTS_SHARED, encode_signed_int32_wire(mob.hp)
                ))
                parts.append(f"{mob.name} ({dmg} dmg)")
                if mob.hp <= 0:
                    subs.extend(self._finish_monster_kill(mob))
            subs.append(build_server_chat_sub_object(
                self.next_chat_seq(), self.next_msg_seq(),
                f"[Tactical] Cleave sweeps {len(targets)} foe(s): {', '.join(parts)}!",
            ))
            return [pack_combat_sub_objects(session, subs[i : i + 8]) for i in range(0, len(subs), 8)]

        mob = self._get_or_create_monster(target_iid) if (target_iid and len(target_iid) == 8) else None
        if mob is None or not mob.alive:
            return [
                build_server_chat_packet(
                    session, f"[Tactical] Select an enemy before using {k.title()}.",
                    seq_u16=self.next_chat_seq(), msg_counter=self.next_msg_seq(),
                )
            ]
        str_mod = (self.effective_ability("STR", now) - 10) // 2
        dc = 10 + max(1, self.level) + max(0, str_mod)
        save_kind = "reflex" if k == "trip" else "fortitude"
        s_roll = r.randint(1, 20)
        saved = s_roll == 20 or (s_roll != 1 and s_roll + mob.save_bonus(save_kind) >= dc)
        dmg = self._roll_weapon_damage(r, False, self.weapon_two_handed, now)
        mob.hp = max(0, mob.hp - dmg)
        self._engage(mob, now)
        subs.append(build_entity_prop_sub_object(
            self.next_entity_seq(mob.iid), mob.iid, PROP_HIT_POINTS_SHARED, encode_signed_int32_wire(mob.hp)
        ))
        if not saved and mob.hp > 0:
            if k == "trip":
                mob.apply_debuff("Prone", "incapacitate", 0, 8.0, now)
                fx_txt = "knocked PRONE (8s)"
            elif k == "sunder":
                mob.apply_debuff("Sundered", "ac_penalty", 5, 12.0, now)
                fx_txt = "SUNDERED (-5 AC, 12s)"
            else:
                mob.apply_debuff("Stunned", "incapacitate", 0, 6.0, now)
                fx_txt = "STUNNED (6s)"
        else:
            fx_txt = f"resisted ({save_kind.title()} {s_roll + mob.save_bonus(save_kind)} vs DC {dc})"
        subs.append(build_server_chat_sub_object(
            self.next_chat_seq(), self.next_msg_seq(),
            f"[Tactical] {k.title()} hits {mob.name} for {dmg} dmg — {fx_txt}!",
        ))
        if mob.hp <= 0:
            subs.extend(self._finish_monster_kill(mob))
        return [pack_combat_sub_objects(session, subs[i : i + 8]) for i in range(0, len(subs), 8)]

    def open_dynamic_chest(
        self,
        session: TurbineSession,
        player_iid: bytes,
        chest_iid: bytes,
        rng: Optional[random.Random] = None,
    ) -> list[bytes]:
        """Roll level-appropriate chest loot from SQLite `game_entities` and send `0x8412/0x25`."""
        from .live_rules import lookup_random_loot
        from .protocol_ui_rpc import build_open_loot_sub

        key = chest_iid[:8]
        if key not in self.active_chest_loot:
            loot = lookup_random_loot(self.level, count=2, rng=rng)
            out_items: list[dict] = []
            for idx, entry in enumerate(loot, 1):
                item_iid = struct.pack("<I", 0xB3C00000 + (self.store_items_delivered * 4 + idx)) + b"\x04\x00\x2a\x03"
                self.store_items_delivered += 1
                out_items.append({
                    "item_iid": item_iid,
                    "did": int(entry.get("did", 0x7000B7DE)),
                    "name": str(entry.get("name", "Dungeon Treasure")),
                    "price": int(entry.get("price", 50)),
                })
            self.active_chest_loot[key] = out_items
        items = self.active_chest_loot[key]
        subs: list[bytes] = [build_open_loot_sub(self.next_chat_seq(), key)]
        if items:
            names = ", ".join(f"{i}. {it['name']}" for i, it in enumerate(items, 1))
            subs.append(build_server_chat_sub_object(
                self.next_chat_seq(), self.next_msg_seq(),
                f"[Chest] Loot inside ({len(items)} item(s)): {names}. Say !loot to take all!",
            ))
        else:
            subs.append(build_server_chat_sub_object(
                self.next_chat_seq(), self.next_msg_seq(), "[Chest] This chest has already been looted.",
            ))
        return [pack_combat_sub_objects(session, subs)]

    def take_dynamic_chest_item(
        self,
        session: TurbineSession,
        player_iid: bytes,
        item_iid: bytes,
    ) -> list[bytes]:
        """Take one item from an open dynamic chest into the player's backpack."""
        from .protocol_ui_rpc import build_loot_item_removed_sub
        from .store_delivery import build_store_delivery

        key = item_iid[:8]
        for chest_key, items in list(self.active_chest_loot.items()):
            for idx, it in enumerate(items):
                if it["item_iid"][:8] == key:
                    taken = items.pop(idx)
                    subs = build_store_delivery(
                        self, taken["did"], player_iid, turbine_server_time(),
                        item_name=taken["name"], price=taken["price"],
                    )
                    if not subs:
                        self.register_item(taken["item_iid"], taken["did"], taken["name"], price=taken["price"])
                        subs = []
                    subs.append(build_loot_item_removed_sub(self.next_chat_seq(), taken["item_iid"]))
                    subs.append(build_server_chat_sub_object(
                        self.next_chat_seq(), self.next_msg_seq(),
                        f"[Chest] Looted {taken['name']} into your backpack!",
                    ))
                    return [pack_combat_sub_objects(session, subs[i : i + 8]) for i in range(0, len(subs), 8)]
        return []

    def loot_all_dynamic_chest(self, session: TurbineSession, player_iid: bytes) -> list[bytes]:
        """Take all remaining items from all open dynamic chests."""
        packets: list[bytes] = []
        for chest_key, items in list(self.active_chest_loot.items()):
            for it in list(items):
                packets.extend(self.take_dynamic_chest_item(session, player_iid, it["item_iid"]))
        if not packets:
            return [
                build_server_chat_packet(
                    session, "[Chest] No unlooted chest items available.",
                    seq_u16=self.next_chat_seq(), msg_counter=self.next_msg_seq(),
                )
            ]
        return packets

    def check_traps_and_spot(
        self,
        session: TurbineSession,
        now: float,
        rng: Optional[random.Random] = None,
    ) -> list[bytes]:
        """Passive Spot checks near hidden traps/doors and Reflex+Evasion damage if stepping on an armed trap."""
        from .live_rules import class_has_evasion
        from .skills import compute_skill_bonus

        if self.life_state != LIFE_ALIVE:
            return []
        r = rng or random
        subs: list[bytes] = []
        spot_bonus = compute_skill_bonus(
            "Skill_Spot", self.class_name, self.level, self.effective_ability("WIS", now),
            custom_ranks=self.trained_skills or None,
        ) or 0
        for iid, (did, raw_name) in list(self.spawn_names.items()):
            if iid in self.disabled_objects:
                continue
            low = (raw_name or "").lower()
            if not any(k in low for k in ("trap", "blade", "spike", "secret door")):
                continue
            pos = self.spawn_pos.get(iid)
            if pos is None:
                continue
            dist = math.hypot(pos[0] - self.pos_x, pos[1] - self.pos_y)
            dc = 12 + self.level
            if dist <= 8.0 and iid not in self.spotted_hazards:
                roll = r.randint(1, 20)
                if roll + spot_bonus >= dc:
                    self.spotted_hazards.add(iid)
                    subs.append(build_server_chat_sub_object(
                        self.next_chat_seq(), self.next_msg_seq(),
                        f"[Spot] Danger! You spot {raw_name or 'a hidden hazard'} nearby (Roll {roll}+{spot_bonus} vs DC {dc}).",
                    ))
            if "trap" in low and dist <= 2.0 and (now - self.triggered_traps.get(iid, 0.0)) >= 6.0:
                self.triggered_traps[iid] = now
                passed, s_roll, s_tot = self.roll_saving_throw("reflex", dc, rng=r, now=now)
                raw_dmg = r.randint(4, 10) + self.level
                if passed and class_has_evasion(self.class_name, self.level):
                    dmg = 0
                    note = f"EVADED (Reflex {s_tot} vs DC {dc})!"
                elif passed:
                    dmg = max(1, raw_dmg // 2)
                    note = f"Reflex SAVE ({s_tot} vs DC {dc}): {dmg} dmg (halved)"
                else:
                    dmg = raw_dmg
                    note = f"Reflex FAIL ({s_tot} vs DC {dc}): {dmg} dmg!"
                if dmg > 0:
                    self.hp = max(0, self.hp - dmg)
                    subs.append(build_self_prop_sub_object(
                        self.next_sub_seq(), PROP_HIT_POINTS, encode_signed_int32_wire(self.hp)
                    ))
                subs.append(build_server_chat_sub_object(
                    self.next_chat_seq(), self.next_msg_seq(),
                    f"[Trap] {raw_name or 'Trap'} springs! {note}",
                ))
        return [pack_combat_sub_objects(session, subs)] if subs else []

    def spawn_practice_monster(self, session: TurbineSession, name: str = "Sahuagin Warrior") -> LiveMonster:
        """Spawn a live fightable monster right in front of the player (for `!spawn` / unrecorded DAT areas)."""
        from .live_rules import classify_monster_traits, parse_difficulty

        idx = len(self.monsters) + 1
        iid = struct.pack("<I", 0xB9000000 + idx) + b"\x04\x00\x2a\x03"
        clean = (name or "Sahuagin Warrior").strip()
        traits = classify_monster_traits(clean, self.level)
        diff = parse_difficulty(self.difficulty)
        base_hp = max(18, self.level * 14)
        scaled_hp = max(1, int(round(base_hp * diff.hp_mult)))
        mob = LiveMonster(
            iid=iid,
            entity_did=0x7000B82C,
            name=clean,
            max_hp=scaled_hp,
            hp=scaled_hp,
            ac=max(8, 11 + self.level + diff.ac_mod),
            attack_bonus=2 + self.level + diff.atk_mod,
            damage_max=max(4, int(round((4 + self.level * 2) * diff.dmg_mult))),
            xp_reward=max(25, int(round(120 * self.level * diff.xp_mult))),
            gold_reward=max(5, 8 * self.level),
            home=(self.pos_x + 2.0, self.pos_y, self.pos_z),
            pos=[self.pos_x + 2.0, self.pos_y, self.pos_z],
            dr=traits.dr,
            dr_bypass=traits.dr_bypass,
            fortification=traits.fortification,
            spell_resistance=traits.spell_resistance,
            creature_type=traits.creature_type,
            immunities=traits.immunities,
            vulnerabilities=traits.vulnerabilities,
            is_caster=traits.is_caster,
            caster_spells=traits.caster_spells,
            blood_frenzy=traits.blood_frenzy,
            fort_save=self.level + 1 + diff.save_mod,
            ref_save=self.level + diff.save_mod,
            will_save=self.level + diff.save_mod,
        )
        self.monsters[iid] = mob
        self.spawn_names[iid] = (mob.entity_did, mob.name)
        self.spawn_pos[iid] = (self.pos_x + 2.0, self.pos_y, self.pos_z)
        return mob

    def handle_attack(
        self,
        session: TurbineSession,
        player_iid: bytes,
        target_iid: Optional[bytes],
        rng: Optional[random.Random] = None,
    ) -> list[bytes]:
        """Resolve a live 3D melee/ranged attack against `target_iid` and emit HP/death/combat-log packets.

        d20 + BAB + STR (melee) / DEX (ranged, Rapier) vs the monster's AC; natural 1 always misses,
        natural 20 always hits; rolls in the weapon's threat range crit on a confirming hit, for the
        weapon's multiplier. The monster then fights back on its own timer (see `tick`).
        """
        if not target_iid or len(target_iid) != 8 or target_iid in (bytes(8), player_iid):
            target_iid = None
        if player_iid and len(player_iid) >= 8 and player_iid[:8] != bytes(8):
            self.player_iid = bytes(player_iid[:8])
        now = time.time()
        if (now - self.last_attack_ts) < 0.65 and rng is None:
            return []
        self.last_attack_ts = now

        if self.life_state != LIFE_ALIVE:
            return []
        if target_iid is None:
            swing = self.attack_animation_subs(player_iid, None, now)
            if not swing:
                return []
            subs = [build_self_prop_sub_object(self.next_sub_seq(), PROP_IN_COMBAT_MODE, b"\x01"), *swing]
            return [pack_combat_sub_objects(session, subs)]
        if self.is_breakable(target_iid):
            position = self.spawn_pos.get(target_iid)
            _, _, ranged, _ = self._weapon_profile()
            in_reach = ranged or (
                position is not None
                and math.dist((self.pos_x, self.pos_y, self.pos_z), position) <= PLAYER_MELEE_REACH
            )
            subs = self.attack_animation_subs(player_iid, target_iid if in_reach else None, now)
            if in_reach:
                was_broken = target_iid[:8] in self.broken
                subs += self.break_object(target_iid)
                if not was_broken:
                    r_loot = rng or random
                    coins = r_loot.randint(2, 12)
                    self.gold += coins
                    loot_msg = f"[Loot] You smash the container and find {coins} gp!"
                    if r_loot.random() < 0.20:
                        pot_iid = struct.pack("<I", 0xB3E00000 + self.store_items_delivered + 1) + b"\x04\x00\x2a\x03"
                        self.store_items_delivered += 1
                        self.register_item(pot_iid, 0x700033FA, "Starter Potion of Cure Light Wounds", price=15)
                        self.item_stacks[pot_iid] = 1
                        loot_msg += " Found Starter Potion of Cure Light Wounds!"
                    subs.append(build_server_chat_sub_object(self.next_chat_seq(), self.next_msg_seq(), loot_msg))
            return [pack_combat_sub_objects(session, subs)] if subs else []
        swing = self.attack_animation_subs(player_iid, target_iid, now)
        mob = self._get_or_create_monster(target_iid)
        if mob is None or not mob.alive:
            return [pack_combat_sub_objects(session, swing)] if swing else []

        from .live_rules import lookup_item_rules, sneak_attack_dice

        r = rng or random
        crit_min, crit_mult, ranged, two_handed = self._weapon_profile()
        cstyle = self.combat_style()
        if cstyle in (COMBAT_STYLE_BOW, COMBAT_STYLE_CROSSBOW, COMBAT_STYLE_REPEATING_CROSSBOW, COMBAT_STYLE_DUAL_CROSSBOW, COMBAT_STYLE_THROWN):
            ranged = True
        atk = self._attack_bonus_for(ranged)
        if self.power_attack and not ranged:
            atk -= 5
        elif self.precision_active:
            atk += 2
        d20 = r.randint(1, 20)
        total_atk = d20 + atk
        subs: list[bytes] = swing + [
            build_self_prop_sub_object(self.next_sub_seq(), PROP_IN_COMBAT, b"\x01"),
            build_entity_prop_sub_object(self.next_entity_seq(mob.iid), mob.iid, PROP_NPC_ENEMY, player_iid[:8]),
        ]
        if mob.pos is not None:
            dist = math.hypot(mob.pos[0] - self.pos_x, mob.pos[1] - self.pos_y)
            max_reach = 35.0 if ranged else 4.5
            if dist > max_reach:
                subs_oos = swing + [
                    build_server_chat_sub_object(
                        self.next_chat_seq(),
                        self.next_msg_seq(),
                        f"[Combat] {mob.name} is out of {'ranged' if ranged else 'melee'} range ({dist:.1f}m).",
                    )
                ]
                return [pack_combat_sub_objects(session, subs_oos)]
        # Track ammo consumption for bow/crossbow attacks when equipped ammo is tracked.
        if cstyle in (COMBAT_STYLE_BOW, COMBAT_STYLE_CROSSBOW, COMBAT_STYLE_REPEATING_CROSSBOW, COMBAT_STYLE_DUAL_CROSSBOW) and self.ammo_count > 0:
            self.ammo_count = max(0, self.ammo_count - 1)
            if self.ammo_count in (10, 0):
                subs.append(
                    build_server_chat_sub_object(
                        self.next_chat_seq(),
                        self.next_msg_seq(),
                        f"[Ammo] {'Out of tracked ammo (using reserve shots)!' if self.ammo_count == 0 else 'Low ammo: 10 remaining.'}",
                    )
                )
        was_sneaking = self.stealth_active
        if was_sneaking:
            self.stealth_active = False
            subs.extend(self._stealth_prop_subs(False))
            if self.stealth_effect_id:
                from .effect_bar import build_remove_effect_sub

                subs.append(build_remove_effect_sub(self.next_chat_seq(), self.stealth_effect_id))
                self.stealth_effect_id = 0
        self._engage(mob, now)
        verb = "shoot at" if ranged else "swing at"

        mob_ac = mob.effective_ac(now)
        if self.modern_hit_chance:
            chance = round(monster_ai.modern_hit_chance(atk, mob_ac) * 100)
            pct = r.randint(1, 100)
            hit = pct <= chance
            roll_text = f"{chance}% to hit vs AC {mob_ac}, rolled {pct}"
            hit_text = roll_text
        else:
            hit = d20 == 20 or (d20 != 1 and total_atk >= mob_ac)
            roll_text = f"Roll {d20}+{atk}={total_atk} vs AC {mob_ac}"
            hit_text = f"Roll {d20}+{atk}={total_atk}"
        if not hit:
            subs.append(
                build_server_chat_sub_object(
                    self.next_chat_seq(),
                    self.next_msg_seq(),
                    f"[Combat] You {verb} {mob.name} ({roll_text}): Miss!",
                )
            )
            return [pack_combat_sub_objects(session, subs)]

        from .feat_stance_engine import feat_combat_modifiers

        fmods = feat_combat_modifiers(self.trained_feats) if self.trained_feats else {}
        if fmods.get("crit_double"):
            threat_span = max(1, 21 - crit_min)
            crit_min = max(2, 21 - threat_span * 2)
        if fmods.get("overwhelming_crit") and d20 >= 19:
            crit_mult += 1

        eff_fort = max(0, mob.fortification - self.effective_fort_bypass())
        fort_blocked = False
        crit = False
        if d20 >= crit_min:
            confirm = r.randint(1, 20)
            crit = confirm == 20 or (confirm != 1 and confirm + atk >= mob_ac)
            if crit and eff_fort > 0 and r.randint(1, 100) <= eff_fort:
                crit = False
                fort_blocked = True
        dmg = self._roll_weapon_damage(r, ranged, two_handed)
        if self.power_attack and not ranged:
            dmg += 10 if two_handed else 5
        if crit:
            dmg = sum(self._roll_weapon_damage(r, ranged, two_handed) for _ in range(crit_mult - 1)) + dmg
        helpless = mob.is_incapacitated(now)
        if helpless:
            dmg = int(round(dmg * 1.5))

        from .live_rules import multiclass_sneak_attack_dice

        sneak_bonus = 0
        if (was_sneaking or helpless) and not (eff_fort >= 100 and rng is None):
            dice_n = multiclass_sneak_attack_dice(self._class_levels_map())
            if was_sneaking or dice_n > 1 or self.class_name in ("Rogue", "Dark Hunter"):
                if eff_fort == 0 or r.randint(1, 100) > eff_fort:
                    sneak_bonus = sum(r.randint(1, 6) for _ in range(dice_n))
        dmg += sneak_bonus
        dr_note = ""
        ir = lookup_item_rules(self.weapon_name)
        if mob.dr > 0:
            bypasses = self.effective_dr_bypasses()
            if mob.dr_bypass.lower() not in bypasses:
                blocked = min(mob.dr, max(0, dmg - 1))
                dmg = max(1, dmg - blocked)
                if blocked > 0:
                    dr_note = f" [{blocked} DR/{mob.dr_bypass}]"
        dmg = rules.mitigate(dmg, mob.prr)
        proc_notes: list[str] = []
        active_procs = list(ir.elemental_procs) if (ir is not None and ir.elemental_procs) else []
        crafted_w = self.crafted_items.get(self.weapon_name)
        if crafted_w:
            active_procs.extend(tuple(p) for p in crafted_w.get("elemental_procs", ()))
        if active_procs:
            for pdtype, pd_num, pd_sides in active_procs:
                if pdtype == "vampirism":
                    vheal = sum(r.randint(1, pd_sides) for _ in range(pd_num))
                    if self.hp < self.max_hp:
                        self.hp = min(self.max_hp, self.hp + vheal)
                        subs.append(build_self_prop_sub_object(self.next_sub_seq(), PROP_HIT_POINTS, encode_signed_int32_wire(self.hp)))
                    proc_notes.append(f"+{vheal} drain")
                elif pdtype not in mob.immunities:
                    pdmg = sum(r.randint(1, pd_sides) for _ in range(pd_num))
                    if pdtype in mob.vulnerabilities:
                        pdmg = int(round(pdmg * 1.5))
                    dmg += pdmg
                    proc_notes.append(f"+{pdmg} {pdtype}")
        proc_tag = f" [{' '.join(proc_notes)}]" if proc_notes else ""
        mob.hp = max(0, mob.hp - dmg)
        crit_tag = f" CRITICAL HIT (x{crit_mult})!" if crit else (" [Fortified]" if fort_blocked else "")
        helpless_tag = " [Helpless +50%]" if helpless else ""
        sneak_tag = f" [Sneak Attack +{sneak_bonus}]" if sneak_bonus else ""
        subs.append(
            build_entity_prop_sub_object(
                self.next_entity_seq(mob.iid),
                mob.iid,
                PROP_HIT_POINTS_SHARED,
                encode_signed_int32_wire(mob.hp),
            )
        )
        subs.append(
            build_server_chat_sub_object(
                self.next_chat_seq(),
                self.next_msg_seq(),
                f"[Combat] You hit {mob.name} for {dmg} damage!{crit_tag}{helpless_tag}{sneak_tag}{proc_tag}{dr_note} "
                f"({hit_text}, HP {mob.hp}/{mob.max_hp})",
            )
        )
        # Two-Weapon Fighting off-hand swing when weapon2 is an off-hand weapon (not a shield)
        if not ranged and "weapon2" in self.equipped_slots and mob.hp > 0:
            w2_ir = lookup_item_rules(self.equipped_slots["weapon2"][2])
            if w2_ir is None or w2_ir.shield_bonus == 0:
                twf_t = int(fmods.get("twf_tier", 0))
                oh_pen = max(0, 2 - twf_t)
                oh_scale = 0.5 + 0.25 * min(2, twf_t)
                oh_roll = r.randint(1, 20)
                if oh_roll == 20 or (oh_roll != 1 and oh_roll + atk - oh_pen >= mob_ac):
                    oh_dmg = max(1, int(round(self._roll_weapon_damage(r, False, False) * oh_scale)))
                    mob.hp = max(0, mob.hp - oh_dmg)
                    subs.append(build_entity_prop_sub_object(
                        self.next_entity_seq(mob.iid), mob.iid, PROP_HIT_POINTS_SHARED, encode_signed_int32_wire(mob.hp)
                    ))
                    subs.append(build_server_chat_sub_object(
                        self.next_chat_seq(), self.next_msg_seq(),
                        f"[Combat] Off-hand hits {mob.name} for {oh_dmg} damage! (HP {mob.hp}/{mob.max_hp})",
                    ))
        # Two-Handed Glancing Blow splash to up to 2 nearby enemies within 3.5m
        if two_handed and not ranged and mob.pos is not None:
            g_mult = float(fmods.get("thf_glancing_mult", 0.0)) or 0.3
            splash = max(1, int(round(dmg * g_mult)))
            splashed = 0
            for other in list(self.monsters.values()):
                if not other.alive or other is mob or other.pos is None or splashed >= 2:
                    continue
                if math.hypot(other.pos[0] - mob.pos[0], other.pos[1] - mob.pos[1]) <= 3.5:
                    splashed += 1
                    other.hp = max(0, other.hp - splash)
                    subs.append(build_entity_prop_sub_object(
                        self.next_entity_seq(other.iid), other.iid, PROP_HIT_POINTS_SHARED, encode_signed_int32_wire(other.hp)
                    ))
                    subs.append(build_server_chat_sub_object(
                        self.next_chat_seq(), self.next_msg_seq(),
                        f"[Glancing Blow] {other.name} takes {splash} splash damage! (HP {other.hp}/{other.max_hp})",
                    ))
                    if other.hp <= 0:
                        subs.extend(self._finish_monster_kill(other))

        # the recorded hit effect of the swing
        subs.extend(self._action_subs(self.actions.followup(player_iid, self._action_where(), mob.iid, turbine_server_time())))
        if mob.hp <= 0:
            subs.extend(self._finish_monster_kill(mob))
        return [pack_combat_sub_objects(session, subs)]

    # ------------------------------------------------------------------ monster behaviour

    def tick(self, session: TurbineSession, now: Optional[float] = None, rng: Optional[random.Random] = None) -> list[bytes]:
        """Run monster AI: engaged monsters attack on their own timer, and give up (healing back to full)
        when you stop fighting them or run far from where they spawned. Called ~20x/sec."""
        now = time.time() if now is None else now
        self.last_tick_now = now
        r = rng or random
        subs: list[bytes] = []
        if self.life_state != LIFE_ALIVE:
            if now < self.dead_until:
                return []
            self.life_state = LIFE_ALIVE
            self.hp = self.max_hp
            self.sp = self.max_sp
            subs = [
                build_self_prop_sub_object(self.next_sub_seq(), PROP_DEATH_LIFE_STATE, b"\x00\x04"),
                build_self_prop_sub_object(self.next_sub_seq(), PROP_HIT_POINTS, encode_signed_int32_wire(self.hp)),
                build_self_prop_sub_object(self.next_sub_seq(), PROP_SPELL_POINTS, encode_signed_int32_wire(self.sp)),
                build_server_chat_sub_object(
                    self.next_chat_seq(), self.next_msg_seq(), "[Revived] The Spirit Binder restores you to full HP/SP."
                ),
            ]
            return [pack_combat_sub_objects(session, subs)]
        subs.extend(self._breath_subs(now, r))
        if self.life_state != LIFE_ALIVE:
            return [pack_combat_sub_objects(session, subs)]
        if self.pending_fall_damage > 0:
            fdmg = min(self.hp, self.pending_fall_damage)
            fheight = self.pending_fall_height
            self.pending_fall_damage = 0
            self.pending_fall_height = 0.0
            self.hp = max(0, self.hp - fdmg)
            subs.append(build_self_prop_sub_object(self.next_sub_seq(), PROP_HIT_POINTS, encode_signed_int32_wire(self.hp)))
            subs.append(build_server_chat_sub_object(
                self.next_chat_seq(), self.next_msg_seq(),
                f"[Fall] You fell {fheight:.1f}m and suffered {fdmg} damage! (HP {self.hp}/{self.max_hp})",
            ))
            if self.hp == 0:
                self.deaths += 1
                self.life_state = LIFE_DEAD
                self.dead_until = now + DEATH_RELEASE_SEC
                subs.append(build_self_prop_sub_object(self.next_sub_seq(), PROP_DEATH_LIFE_STATE, b"\x00\x03"))
                return [pack_combat_sub_objects(session, subs)]

        was_fighting = any(m.alive and m.engaged for m in self.monsters.values())
        # The Shipwreck Shore intro is scripted (Jeets, his weapons, Talbron's escort): its monsters
        # only fight when you attack them, as before.
        if self.monster_aggro and not is_shipwreck_shore_slug(self.zone_slug):
            subs.extend(self._proximity_aggro(session, now))
        for mob in list(self.monsters.values()):
            if self.life_state != LIFE_ALIVE:
                break  # a blow this tick killed you; every monster has already reset
            if not mob.alive:
                continue
            # Tick Damage-over-Time effects on alive monsters
            if mob.dots:
                for dname, (dtype, ddmg, next_t, exp_t) in list(mob.dots.items()):
                    if now >= next_t and mob.alive:
                        mob.hp = max(0, mob.hp - ddmg)
                        subs.append(build_entity_prop_sub_object(
                            self.next_entity_seq(mob.iid), mob.iid, PROP_HIT_POINTS_SHARED, encode_signed_int32_wire(mob.hp)
                        ))
                        subs.append(build_server_chat_sub_object(
                            self.next_chat_seq(), self.next_msg_seq(),
                            f"[DoT] {mob.name} burns from {dname} for {ddmg} {dtype} damage! (HP {mob.hp}/{mob.max_hp})",
                        ))
                        if mob.hp <= 0:
                            subs.extend(self._finish_monster_kill(mob))
                            mob.dots.clear()
                            break
                        if next_t + 2.0 <= exp_t:
                            mob.dots[dname] = (dtype, ddmg, next_t + 2.0, exp_t)
                        else:
                            mob.dots.pop(dname, None)
                    elif now >= exp_t:
                        mob.dots.pop(dname, None)
                if not mob.alive:
                    continue
            if mob.returning:
                self._return_step(mob, now, subs)
                continue
            if not mob.engaged and mob.patrol:
                near = mob.pos is None or math.hypot(self.pos_x - mob.pos[0], self.pos_y - mob.pos[1]) < 120.0
                if near:
                    self._patrol_step(mob, now, subs)
                continue
            if not mob.engaged:
                continue
            far = False
            if mob.home is not None:
                far = math.hypot(self.pos_x - mob.home[0], self.pos_y - mob.home[1]) > MONSTER_LEASH_DIST
            if far or (now - mob.last_player_hit_ts) > MONSTER_LEASH_SEC:
                subs.extend(self._disengage(mob, reset_hp=True, reason="loses interest" if not far else "gives up the chase"))
                continue
            mob.prune_debuffs(now)
            if mob.is_incapacitated(now):
                mob.strike_due = 0.0  # a held or webbed monster's swing never lands
                continue
            # Fallback caster monster AI when no decoded template spell list exists
            if mob.is_caster and not mob.spells and now >= mob.next_spell_ts:
                mob.next_spell_ts = now + 6.0
                from .live_rules import class_has_evasion

                spell_nm = mob.caster_spells[0] if mob.caster_spells else "Burning Hands"
                dc = 10 + max(1, mob.max_hp // 10)
                passed, _sr, stot = self.roll_saving_throw("reflex", dc, rng=r, now=now)
                raw_sd = r.randint(2, max(4, mob.damage_max + 2))
                if passed and class_has_evasion(self.class_name, self.level):
                    sdmg = 0
                    snote = f"EVADED (Reflex {stot} vs DC {dc})"
                elif passed:
                    sdmg = max(1, raw_sd // 2)
                    snote = f"SAVE ({stot} vs DC {dc}): {sdmg} dmg"
                else:
                    sdmg = raw_sd
                    snote = f"FAIL ({stot} vs DC {dc}): {sdmg} dmg"
                if sdmg > 0:
                    self.hp = max(0, self.hp - sdmg)
                    subs.append(build_self_prop_sub_object(
                        self.next_sub_seq(), PROP_HIT_POINTS, encode_signed_int32_wire(self.hp)
                    ))
                subs.append(build_server_chat_sub_object(
                    self.next_chat_seq(), self.next_msg_seq(),
                    f"[Enemy Spell] {mob.name} casts {spell_nm}! {snote} (HP {self.hp}/{self.max_hp})",
                ))
                if self.hp <= 0:
                    self.deaths += 1
                    self.life_state = LIFE_DEAD
                    self.dead_until = now + DEATH_RELEASE_SEC
                    subs.append(build_self_prop_sub_object(self.next_sub_seq(), PROP_DEATH_LIFE_STATE, b"\x00\x03"))
                    break
            if mob.strike_due and now >= mob.strike_due:
                mob.strike_due = 0.0
                subs.extend(self._land_strike(mob, r))
                if self.life_state != LIFE_ALIVE:
                    break
            in_reach = self._combat_move(mob, now, subs)
            if in_reach and now >= mob.next_swing_ts and not mob.strike_due:
                mob.next_swing_ts = now + MONSTER_SWING_SEC
                subs.extend(self._start_monster_action(mob, now, r))
        if was_fighting and not any(m.alive and m.engaged for m in self.monsters.values()):
            subs.append(build_self_prop_sub_object(self.next_sub_seq(), PROP_IN_COMBAT, b"\x00"))

        # Autonomous Hireling Companion AI
        if self.active_hireling is not None and self.life_state == LIFE_ALIVE:
            from .hireling import tick_hireling

            subs.extend(tick_hireling(self, self.active_hireling, now, r))

        # Expire timed buffs cleanly
        for expired in self.prune_expired_buffs(now):
            if expired.effect_id:
                from .effect_bar import build_remove_effect_sub

                subs.append(build_remove_effect_sub(self.next_chat_seq(), expired.effect_id))
            subs.append(
                build_server_chat_sub_object(
                    self.next_chat_seq(),
                    self.next_msg_seq(),
                    f"[Buff] {expired.name} (+{expired.bonus} {expired.stat.upper()}) has worn off.",
                )
            )

        # Out-of-combat passive HP/SP regeneration (faster in taverns / safe hub zones)
        in_combat = any(m.alive and m.engaged for m in self.monsters.values())
        if not in_combat and (self.hp < self.max_hp or (self.max_sp > 0 and self.sp < self.max_sp)):
            if self.last_regen_ts <= 0.0:
                self.last_regen_ts = now
            elif (now - self.last_regen_ts) >= OUT_OF_COMBAT_REGEN_SEC:
                self.last_regen_ts = now
                in_hub = catalog_zone_slug(self.zone_slug) in _SAFE_HUB_ZONES
                if self.hp < self.max_hp:
                    hp_gain = max(2, self.max_hp // (5 if in_hub else 15))
                    self.hp = min(self.max_hp, self.hp + hp_gain)
                    subs.append(
                        build_self_prop_sub_object(
                            self.next_sub_seq(), PROP_HIT_POINTS, encode_signed_int32_wire(self.hp)
                        )
                    )
                if self.max_sp > 0 and self.sp < self.max_sp:
                    sp_gain = max(3, self.max_sp // (5 if in_hub else 20))
                    self.sp = min(self.max_sp, self.sp + sp_gain)
                    subs.append(
                        build_self_prop_sub_object(
                            self.next_sub_seq(), PROP_SPELL_POINTS, encode_signed_int32_wire(self.sp)
                        )
                    )
        else:
            self.last_regen_ts = now

        if not subs:
            return []
        packets: list[bytes] = []
        for i in range(0, len(subs), 8):
            packets.append(pack_combat_sub_objects(session, subs[i : i + 8]))
        return packets

    def _mob_move_sub(self, mob: LiveMonster, vx: Optional[float] = None, vy: Optional[float] = None) -> bytes:
        assert mob.pos is not None
        dx, dy = (vx, vy) if vx is not None else (self.pos_x - mob.pos[0], self.pos_y - mob.pos[1])
        return build_entity_move_53(
            self.next_entity_0300_seq(mob.iid),
            mob.iid,
            self.cell_id,
            mob.pos[0],
            mob.pos[1],
            mob.pos[2],
            heading_to_yaw_byte(dx or 0.0, dy or 0.0),
            pos_flags=self.pos_flags & ~0x08,
            room=self.room if (self.pos_flags & 0x08) else None,
            vx=vx,
            vy=vy,
        )

    def _patrol_step(self, mob: LiveMonster, now: float, subs: list[bytes]) -> None:
        """Walk a patrol route node to node, then back along it (ping-pong)."""
        route = mob.patrol or []
        if len(route) < 2:
            return
        if mob.pos is None:
            mob.pos = list(route[0])
            mob.last_move_ts = now
            mob.moving = False
        if mob.moving and now - mob.last_move_ts < MONSTER_MOVE_UPDATE_SEC:
            return
        dt = max(0.0, min(1.0, now - mob.last_move_ts)) if mob.moving else 0.0
        tx, ty, tz = route[mob.patrol_idx]
        dx, dy = tx - mob.pos[0], ty - mob.pos[1]
        dist = math.hypot(dx, dy)
        step = MONSTER_WALK_SPEED * dt
        if dist <= max(step, 0.25):
            mob.pos = [tx, ty, tz]
            nxt = mob.patrol_idx + mob.patrol_step
            if not 0 <= nxt < len(route):
                mob.patrol_step = -mob.patrol_step
                nxt = mob.patrol_idx + mob.patrol_step
            mob.patrol_idx = nxt
            tx, ty, tz = route[nxt]
            dx, dy = tx - mob.pos[0], ty - mob.pos[1]
            dist = math.hypot(dx, dy) or 1.0
        else:
            mob.pos[0] += dx / dist * step
            mob.pos[1] += dy / dist * step
            mob.pos[2] = tz
            dx, dy = tx - mob.pos[0], ty - mob.pos[1]
            dist = math.hypot(dx, dy) or 1.0
        mob.home = (mob.pos[0], mob.pos[1], mob.pos[2])  # leash and reset from where it was walking
        mob.moving = True
        mob.last_move_ts = now
        subs.append(self._mob_move_sub(mob, dx / dist * MONSTER_WALK_SPEED, dy / dist * MONSTER_WALK_SPEED))

    # ---- monster movement: steering around walls and each other, on the real floor

    def _mob_blocked(self, x0: float, y0: float, x1: float, y1: float, z: float) -> bool:
        """Would a monster walking (x0, y0) -> (x1, y1) go through a dungeon wall or off its floor?"""
        if self.dungeon is None or (self.cell_id & 0xFF) != 0x5F:
            return False
        dx, dy = x1 - x0, y1 - y0
        try:
            cdx, cdy = self.dungeon.clip_move(x0, y0, z, dx, dy)  # type: ignore[attr-defined]
        except Exception:
            return False
        return abs(cdx - dx) > 1e-6 or abs(cdy - dy) > 1e-6

    def _mob_ground(self, x: float, y: float, z: float) -> float:
        """Floor height for a monster at (x, y): the zone's real ground when loaded (dungeon rooms or
        terrain), else your own height as before."""
        try:
            real = self._terrain_ground(x, y, z)
        except Exception:
            real = None
        if real is not None:
            return z + max(-1.5, min(1.5, real - z))
        return self.pos_z

    def _line_of_sight(self, a, b) -> bool:
        """Can a monster at `a` see `b` (x, y, z)? Dungeon walls block; anywhere else it can."""
        if self.dungeon is None or (self.cell_id & 0xFF) != 0x5F:
            return True
        floor = getattr(self.dungeon, "floor", None)
        if floor is None:
            return True
        z = min(float(a[2]), float(b[2]))
        length = math.hypot(b[0] - a[0], b[1] - a[1])
        steps = max(1, math.ceil(length / 3.0))
        try:
            for i in range(steps):
                f0, f1 = i / steps, (i + 1) / steps
                if floor.wall_between(
                    a[0] + (b[0] - a[0]) * f0, a[1] + (b[1] - a[1]) * f0,
                    a[0] + (b[0] - a[0]) * f1, a[1] + (b[1] - a[1]) * f1,
                    z, reach=0.0,
                ):
                    return False
        except Exception:
            return True
        return True

    def _advance_mob(self, mob: LiveMonster, tx: float, ty: float, travel: float) -> tuple[float, float]:
        """Move `mob` up to `travel` metres toward (tx, ty), steering round walls and other monsters.
        Returns the unit direction it moved (or wanted to, when stuck)."""
        assert mob.pos is not None
        x, y, z = mob.pos
        dx, dy = tx - x, ty - y
        dist = math.hypot(dx, dy)
        if dist < 1e-6:
            return 0.0, 0.0
        ux, uy = dx / dist, dy / dist
        if travel <= 0.0:
            return ux, uy
        others = [
            (m.pos[0], m.pos[1]) for m in self.monsters.values() if m is not mob and m.alive and m.pos is not None
        ]
        step = monster_ai.steer(
            x, y, tx, ty, travel, lambda a, b, c, d: self._mob_blocked(a, b, c, d, z), others, mob.steer_side
        )
        if step is None:
            return ux, uy  # boxed in: stay put this update
        nx, ny, turn = step
        if turn:
            mob.steer_side = turn
        moved = math.hypot(nx - x, ny - y)
        mob.pos[0], mob.pos[1] = nx, ny
        mob.pos[2] = self._mob_ground(nx, ny, z)
        return ((nx - x) / moved, (ny - y) / moved) if moved > 1e-6 else (ux, uy)

    def _combat_move(self, mob: LiveMonster, now: float, subs: list[bytes]) -> bool:
        """Move an engaged monster for its role; True when it can attack this tick."""
        if mob.home is None:
            return True
        if mob.role in ("ranged", "caster"):
            return self._keepaway_step(mob, now, subs)
        return self._chase_step(mob, now, subs)

    def _chase_step(self, mob: LiveMonster, now: float, subs: list[bytes]) -> bool:
        """Run `mob` toward the player. Returns True once it is close enough to swing."""
        if mob.pos is None:
            mob.pos = list(mob.home) if mob.home is not None else [self.pos_x, self.pos_y, self.pos_z]
            mob.last_move_ts = now
        dt = max(0.0, min(1.0, now - mob.last_move_ts)) if mob.moving else 0.0
        dist = math.hypot(self.pos_x - mob.pos[0], self.pos_y - mob.pos[1])
        if dist <= MONSTER_MELEE_RANGE:
            if mob.moving:
                mob.moving = False
                mob.last_move_ts = now
                subs.append(self._mob_move_sub(mob))
            return True
        if mob.moving and dt < MONSTER_MOVE_UPDATE_SEC:
            return False
        travel = min(MONSTER_RUN_SPEED * dt, max(0.0, dist - MONSTER_MELEE_RANGE))
        ux, uy = self._advance_mob(mob, self.pos_x, self.pos_y, travel)
        mob.last_move_ts = now
        dist = math.hypot(self.pos_x - mob.pos[0], self.pos_y - mob.pos[1])
        if dist <= MONSTER_MELEE_RANGE:
            mob.moving = False
            subs.append(self._mob_move_sub(mob))
            return True
        mob.moving = True
        subs.append(self._mob_move_sub(mob, ux * MONSTER_RUN_SPEED, uy * MONSTER_RUN_SPEED))
        return False

    def _keepaway_step(self, mob: LiveMonster, now: float, subs: list[bytes]) -> bool:
        """Ranged monsters and casters hold 8-10 m from you, closing in when they can't see you or
        you are out of range. True when it can shoot or cast at you."""
        if mob.pos is None:
            mob.pos = list(mob.home) if mob.home is not None else [self.pos_x, self.pos_y, self.pos_z]
            mob.last_move_ts = now
        me = (self.pos_x, self.pos_y, self.pos_z)
        dist = math.hypot(me[0] - mob.pos[0], me[1] - mob.pos[1])
        sees = self._line_of_sight(mob.pos, me)
        can_shoot = sees and dist <= monster_ai.RANGED_ATTACK_RANGE
        goal: Optional[tuple[float, float]]
        if not can_shoot:
            goal = (me[0], me[1])
            limit = max(0.0, dist - MONSTER_MELEE_RANGE)
        else:
            goal = monster_ai.keepaway_goal(mob.pos[0], mob.pos[1], me[0], me[1])
            limit = math.hypot(goal[0] - mob.pos[0], goal[1] - mob.pos[1]) if goal is not None else 0.0
        if goal is None or limit < 0.25:
            if mob.moving:
                mob.moving = False
                mob.last_move_ts = now
                subs.append(self._mob_move_sub(mob))
            return can_shoot
        dt = max(0.0, min(1.0, now - mob.last_move_ts)) if mob.moving else 0.0
        if mob.moving and dt < MONSTER_MOVE_UPDATE_SEC:
            return can_shoot
        ux, uy = self._advance_mob(mob, goal[0], goal[1], min(MONSTER_RUN_SPEED * dt, limit))
        mob.last_move_ts = now
        mob.moving = True
        subs.append(self._mob_move_sub(mob, ux * MONSTER_RUN_SPEED, uy * MONSTER_RUN_SPEED))
        return can_shoot

    def _return_step(self, mob: LiveMonster, now: float, subs: list[bytes]) -> None:
        """Walk a monster that gave up back to its post (snapping there if it can't get back)."""
        home = mob.home
        if home is None or mob.pos is None:
            mob.returning = False
            return
        dist = math.hypot(home[0] - mob.pos[0], home[1] - mob.pos[1])
        if dist <= 0.5 or now - mob.return_started > MONSTER_RETURN_TIMEOUT_SEC:
            mob.pos = list(home)
            mob.moving = False
            mob.returning = False
            mob.last_move_ts = now
            subs.append(self._mob_move_sub(mob))
            return
        dt = max(0.0, min(1.0, now - mob.last_move_ts)) if mob.moving else 0.0
        if mob.moving and dt < MONSTER_MOVE_UPDATE_SEC:
            return
        ux, uy = self._advance_mob(mob, home[0], home[1], min(MONSTER_RUN_SPEED * dt, dist))
        mob.last_move_ts = now
        mob.moving = True
        subs.append(self._mob_move_sub(mob, ux * MONSTER_RUN_SPEED, uy * MONSTER_RUN_SPEED))

    # ---- noticing the player

    def _player_iid_for(self, session: TurbineSession) -> bytes:
        zt = getattr(session, "zone_transfer", None)
        iid = getattr(zt, "char_iid", None)
        if isinstance(iid, (bytes, bytearray)) and len(iid) >= 8:
            return bytes(iid[:8])
        return self.player_iid

    def _proximity_aggro(self, session: TurbineSession, now: float) -> list[bytes]:
        """Idle hostile monsters that can see you close by join the fight, with their nearby friends."""
        if self.life_state != LIFE_ALIVE:
            return []
        radius = monster_ai.STEALTH_AGGRO_RADIUS if self.stealth_active else monster_ai.AGGRO_RADIUS
        me = (self.pos_x, self.pos_y, self.pos_z)

        def idle(m: LiveMonster) -> bool:
            return m.alive and not m.engaged and not m.returning and (m.pos or m.home) is not None

        woke: list[LiveMonster] = []
        for mob in self.monsters.values():
            if not idle(mob):
                continue
            p = mob.pos or mob.home
            if math.hypot(p[0] - me[0], p[1] - me[1]) > radius or abs(p[2] - me[2]) > monster_ai.AGGRO_MAX_DZ:
                continue
            if self._line_of_sight(p, me):
                woke.append(mob)
        if not woke:
            return []
        for mob in list(woke):
            p = mob.pos or mob.home
            for other in self.monsters.values():
                if other in woke or not idle(other):
                    continue
                q = other.pos or other.home
                if (
                    math.hypot(q[0] - p[0], q[1] - p[1]) <= monster_ai.ASSIST_RADIUS
                    and abs(q[2] - p[2]) <= monster_ai.AGGRO_MAX_DZ
                    and self._line_of_sight(p, q)
                ):
                    woke.append(other)
        piid = self._player_iid_for(session)
        subs = [build_self_prop_sub_object(self.next_sub_seq(), PROP_IN_COMBAT, b"\x01")]
        for mob in woke:
            self._engage(mob, now)
            if mob.pos is None and mob.home is not None:
                mob.pos = list(mob.home)
            if piid:
                subs.append(build_entity_prop_sub_object(self.next_entity_seq(mob.iid), mob.iid, PROP_NPC_ENEMY, piid))
        who = woke[0].name if len(woke) == 1 else f"{woke[0].name} and {len(woke) - 1} other(s)"
        verb = "notices" if len(woke) == 1 else "notice"
        subs.append(build_server_chat_sub_object(self.next_chat_seq(), self.next_msg_seq(), f"[Combat] {who} {verb} you!"))
        return subs

    # ---- attacks: a swing or shot starts, then lands at its hit frame / after its flight

    def _start_monster_action(self, mob: LiveMonster, now: float, r) -> list[bytes]:
        """Begin `mob`'s next attack: cast a spell if it is a caster and has one ready, else start a
        swing (lands after HIT_FRAME_SEC) or a shot (lands after its flight time)."""
        if mob.spells:
            cast = self._caster_action(mob, now, r)
            if cast is not None:
                return cast
        mob.strike_ranged = mob.role in ("ranged", "caster")
        if mob.strike_ranged and mob.pos is not None:
            dist = math.hypot(self.pos_x - mob.pos[0], self.pos_y - mob.pos[1])
            mob.strike_due = now + max(0.2, dist / monster_ai.PROJECTILE_SPEED)
        else:
            mob.strike_due = now + monster_ai.HIT_FRAME_SEC
        # Turn to face you as it attacks (a stationary position update with its heading).
        return [self._mob_move_sub(mob)] if (mob.pos is not None and not mob.moving) else []

    def _land_strike(self, mob: LiveMonster, r) -> list[bytes]:
        """The started blow or missile arrives: it misses if you stepped out of reach (melee) or
        a wall is now in the way (missiles)."""
        me = (self.pos_x, self.pos_y, self.pos_z)
        if mob.pos is not None:
            dist = math.hypot(me[0] - mob.pos[0], me[1] - mob.pos[1])
            if not mob.strike_ranged and dist > MONSTER_MELEE_RANGE + monster_ai.HIT_FRAME_SLACK:
                return [
                    build_server_chat_sub_object(
                        self.next_chat_seq(), self.next_msg_seq(),
                        f"[Combat] {mob.name}'s attack misses as you step out of reach.",
                    )
                ]
            if mob.strike_ranged and not self._line_of_sight(mob.pos, me):
                return [
                    build_server_chat_sub_object(
                        self.next_chat_seq(), self.next_msg_seq(), f"[Combat] {mob.name}'s shot hits a wall."
                    )
                ]
        # A monster trading blows with you hasn't lost interest, even if you aren't hitting back.
        mob.last_player_hit_ts = max(mob.last_player_hit_ts, self.last_tick_now or time.time())
        return self._monster_counter_attack(mob, r, ranged=mob.strike_ranged)

    def _caster_action(self, mob: LiveMonster, now: float, r) -> Optional[list[bytes]]:
        """A spell from `mob`'s list: heal the most hurt friend nearby (itself included) below 75%
        HP, else (casters) a damage spell at you, Reflex save for half. None when nothing fits."""
        if now < mob.spell_ready_ts:
            return None
        here = mob.pos or mob.home
        heals = [sp for sp in mob.spells if not sp.harmful]
        if heals and here is not None:
            wounded = []
            for m in self.monsters.values():
                there = m.pos or m.home
                if (
                    m.alive and there is not None and (m is mob or m.engaged)
                    and m.hp < m.max_hp * monster_ai.HEAL_BELOW
                    and math.hypot(there[0] - here[0], there[1] - here[1]) <= monster_ai.HEAL_RANGE
                ):
                    wounded.append(m)
            if wounded:
                target = min(wounded, key=lambda m: m.hp / max(1, m.max_hp))
                spell = heals[0]
                amount = max(1, spell.roll(mob.level, r))
                target.hp = min(target.max_hp, target.hp + amount)
                mob.spell_ready_ts = now + monster_ai.MONSTER_SPELL_COOLDOWN
                who = "itself" if target is mob else target.name
                return [
                    build_entity_prop_sub_object(
                        self.next_entity_seq(target.iid), target.iid, PROP_HIT_POINTS_SHARED,
                        encode_signed_int32_wire(target.hp),
                    ),
                    build_server_chat_sub_object(
                        self.next_chat_seq(), self.next_msg_seq(),
                        f"[Combat] {mob.name} casts {spell.name} on {who} (+{amount} HP, {target.hp}/{target.max_hp}).",
                    ),
                ]
        nukes = [sp for sp in mob.spells if sp.harmful]
        if mob.role != "caster" or not nukes:
            return None
        me = (self.pos_x, self.pos_y, self.pos_z)
        if mob.pos is not None and (
            math.hypot(me[0] - mob.pos[0], me[1] - mob.pos[1]) > monster_ai.RANGED_ATTACK_RANGE
            or not self._line_of_sight(mob.pos, me)
        ):
            return None
        spell = nukes[min(len(nukes), max(1, r.randint(1, len(nukes)))) - 1]
        dmg = spell.roll(mob.level, r)
        # Save DC: 10 + spell level + half the monster's level (its casting ability isn't decoded).
        dc = 10 + max(1, spell.level) + mob.level // 2
        passed, _roll, total = self.roll_saving_throw("reflex", dc, r, now)
        from .live_rules import multiclass_has_evasion

        if passed and multiclass_has_evasion(self._class_levels_map()):
            dmg = 0
        elif passed:
            dmg //= 2
        dmg = rules.mitigate(dmg, self.effective_mrr())
        mob.spell_ready_ts = now + monster_ai.MONSTER_SPELL_COOLDOWN
        mob.last_player_hit_ts = max(mob.last_player_hit_ts, now)
        save_text = f"Reflex {'save' if passed else 'fail'} {total} vs DC {dc}"
        face = [self._mob_move_sub(mob)] if (mob.pos is not None and not mob.moving) else []
        if dmg <= 0:
            return face + [
                build_server_chat_sub_object(
                    self.next_chat_seq(), self.next_msg_seq(),
                    f"[Combat] {mob.name} casts {spell.name} at you, but it does no harm ({save_text}).",
                )
            ]
        return face + self._apply_player_damage(
            mob, dmg, f"{mob.name} casts {spell.name} at you for {dmg} damage ({save_text})!"
        )

    def _disengage(self, mob: LiveMonster, reset_hp: bool, reason: str = "") -> list[bytes]:
        mob.engaged = False
        mob.strike_due = 0.0
        out = [build_entity_prop_sub_object(self.next_entity_seq(mob.iid), mob.iid, PROP_NPC_ENEMY, b"\x00" * 8)]
        if mob.pos is not None and mob.home is not None:
            if math.hypot(mob.pos[0] - mob.home[0], mob.pos[1] - mob.home[1]) > 1.0:
                # Walk back to its post, as live does (see `_return_step`).
                mob.returning = True
                mob.return_started = self.last_tick_now or time.time()
                mob.moving = False
            else:
                mob.pos = list(mob.home)
                mob.moving = False
                out.append(self._mob_move_sub(mob))
        if reset_hp and mob.hp < mob.max_hp:
            mob.hp = mob.max_hp
            out.append(
                build_entity_prop_sub_object(
                    self.next_entity_seq(mob.iid), mob.iid, PROP_HIT_POINTS_SHARED, encode_signed_int32_wire(mob.hp)
                )
            )
        if reason:
            out.append(
                build_server_chat_sub_object(self.next_chat_seq(), self.next_msg_seq(), f"[Combat] {mob.name} {reason}.")
            )
        return out

    def handle_spell_cast(
        self,
        session: TurbineSession,
        player_iid: bytes,
        ability_did: int,
        target_iid: bytes,
        rng: Optional[random.Random] = None,
        now: Optional[float] = None,
    ) -> list[bytes]:
        """Resolve a live 3D spell/feat activation (`0x8AE1`), enforcing cooldowns, deducting SP,
        and applying offensive damage, healing, or timed buffs!"""
        r = rng or random
        ts = time.time() if now is None else now
        if player_iid and len(player_iid) >= 8 and player_iid[:8] != bytes(8):
            self.player_iid = bytes(player_iid[:8])
        from .spells import spell_info

        # Enforce per-spell cooldown unless a deterministic test explicitly bypasses with rng
        cd_until = self.spell_cooldowns.get(ability_did, 0.0)
        if rng is None and ts < cd_until:
            rem = max(0.1, cd_until - ts)
            return [
                build_server_chat_packet(
                    session,
                    f"[Spell] Ability is recharging ({rem:.1f}s remaining).",
                    seq_u16=self.next_chat_seq(),
                    msg_counter=self.next_msg_seq(),
                )
            ]

        spell = spell_info(ability_did, self.class_did)
        base_sp_cost = (spell.sp_cost if spell is not None else 10) if self.max_sp > 0 else 0
        meta_cost = sum(_METAMAGIC_COSTS.get(m, 0) for m in self.metamagic) if self.max_sp > 0 else 0
        sp_cost = base_sp_cost + meta_cost
        if sp_cost > 0 and self.sp < sp_cost:
            return [
                build_server_chat_packet(
                    session,
                    f"[Spell] Not enough Spell Points ({self.sp}/{self.max_sp})! Type !rest to restore SP.",
                    seq_u16=self.next_chat_seq(),
                    msg_counter=self.next_msg_seq(),
                )
            ]

        cd_sec = 0.75 if "quicken" in self.metamagic else DEFAULT_SPELL_COOLDOWN_SEC
        self.spell_cooldowns[ability_did] = ts + cd_sec
        self.sp = max(0, self.sp - sp_cost)
        subs: list[bytes] = []
        if self.max_sp > 0:
            subs.append(
                build_self_prop_sub_object(
                    self.next_sub_seq(), PROP_SPELL_POINTS, encode_signed_int32_wire(self.sp)
                )
            )

        from .live_rules import lookup_spell_rules, parse_difficulty

        # If targeting a valid hostile monster (or casting a recognised AoE spell), cast offensive magic!
        mob = self._get_or_create_monster(target_iid) if (target_iid and len(target_iid) == 8 and target_iid != player_iid) else None
        if spell is not None and not spell.harmful:
            mob = None  # healing/buff spells don't hurt monsters
        label = spell.name if spell is not None else f"ability 0x{ability_did:08X}"
        db_spell = lookup_spell_rules(label) if spell is not None else None
        dmg_type = db_spell.damage_type.lower() if db_spell is not None else ""

        def _scale_spell_dmg(val: int, tmob: Optional[LiveMonster] = None) -> tuple[int, str]:
            out = val
            sp_pow = self.effective_spell_power(dmg_type)
            if sp_pow > 0:
                out = int(round(out * (100 + sp_pow) / 100.0))
            if "maximize" in self.metamagic:
                out = int(round(out * 1.5))
            if "empower" in self.metamagic:
                out = int(round(out * 1.25))
            note = ""
            if tmob is not None and dmg_type:
                if dmg_type in tmob.immunities:
                    return 0, f" [IMMUNE {dmg_type}]"
                if dmg_type in tmob.vulnerabilities:
                    out = int(round(out * 1.5))
                    note = f" [VULNERABLE {dmg_type} x1.5]"
            return max(0, out), note

        # Area-of-Effect (AoE) harmful / crowd-control spell handling with saving throws!
        aoe_spec = _match_aoe_spell(label) if (spell is None or spell.harmful) else None
        if aoe_spec is not None:
            radius, save_kind, debuff_spec = aoe_spec
            center = (
                (mob.pos[0], mob.pos[1])
                if (mob is not None and mob.pos is not None)
                else (self.pos_x, self.pos_y)
            )
            targets: list[LiveMonster] = []
            if mob is not None and mob.alive:
                targets.append(mob)
            for cand in self.monsters.values():
                if not cand.alive or cand in targets:
                    continue
                if cand.pos is None:
                    if cand.engaged:
                        targets.append(cand)
                elif math.hypot(cand.pos[0] - center[0], cand.pos[1] - center[1]) <= radius:
                    targets.append(cand)
            if targets:
                dc = self.spell_dc(spell.level if spell is not None else 1, ts)
                subs.append(build_self_prop_sub_object(self.next_sub_seq(), PROP_IN_COMBAT, b"\x01"))
                hit_parts: list[str] = []
                for tmob in targets:
                    resisted = self._spell_resisted(tmob, r)
                    if resisted:
                        subs.append(
                            build_entity_prop_sub_object(
                                self.next_entity_seq(tmob.iid), tmob.iid, PROP_NPC_ENEMY, player_iid[:8]
                            )
                        )
                        hit_parts.append(f"{tmob.name} ({resisted})")
                        self._engage(tmob, ts)
                        continue
                    s_roll = r.randint(1, 20)
                    s_tot = s_roll + tmob.save_bonus(save_kind)
                    saved = s_roll == 20 or (s_roll != 1 and s_tot >= dc)
                    has_dmg = (spell is not None and bool(spell.dice)) or debuff_spec is None
                    dmg = 0
                    if has_dmg:
                        raw_dmg = (
                            spell.roll(self.level, r)
                            if (spell is not None and spell.dice)
                            else r.randint(6, 16) + max(0, (self.spell_dc(1, ts) - 11))
                        )
                        dmg = max(1, raw_dmg // 2) if saved else raw_dmg
                        dmg = self._spell_damage_to(tmob, label, dmg)
                        tmob.hp = max(0, tmob.hp - dmg)
                        subs.append(
                            build_entity_prop_sub_object(
                                self.next_entity_seq(tmob.iid),
                                tmob.iid,
                                PROP_HIT_POINTS_SHARED,
                                encode_signed_int32_wire(tmob.hp),
                            )
                        )
                    subs.append(
                        build_entity_prop_sub_object(
                            self.next_entity_seq(tmob.iid), tmob.iid, PROP_NPC_ENEMY, player_iid[:8]
                        )
                    )
                    note = f"{tmob.name} ({save_kind.title()} {'SAVE' if saved else 'FAIL'} {s_tot} vs DC {dc}"
                    if dmg > 0:
                        note += f", {dmg} dmg"
                    if debuff_spec is not None and not saved and tmob.hp > 0:
                        dname, dkind, dmag, ddur = debuff_spec
                        tmob.apply_debuff(dname, dkind, dmag, ddur, ts)
                        note += f", {dname} {int(ddur)}s"
                    note += ")"
                    hit_parts.append(note)
                    if tmob.hp <= 0:
                        subs.extend(self._finish_monster_kill(tmob))
                    else:
                        self._engage(tmob, ts)
                subs.append(
                    build_server_chat_sub_object(
                        self.next_chat_seq(),
                        self.next_msg_seq(),
                        f"[Spell AoE] {label} hits {len(targets)} foe(s): {'; '.join(hit_parts)} (SP {self.sp}/{self.max_sp}).",
                    )
                )
                return [pack_combat_sub_objects(session, subs)]

        if mob is not None and mob.alive:
            cc_spec = _match_cc_spell(label)
            resisted = self._spell_resisted(mob, r)
            if resisted:
                subs.append(build_self_prop_sub_object(self.next_sub_seq(), PROP_IN_COMBAT, b"\x01"))
                subs.append(build_entity_prop_sub_object(self.next_entity_seq(mob.iid), mob.iid, PROP_NPC_ENEMY, player_iid[:8]))
                subs.append(
                    build_server_chat_sub_object(
                        self.next_chat_seq(),
                        self.next_msg_seq(),
                        f"[Spell] {mob.name} shrugs off {label} ({resisted}, SP {self.sp}/{self.max_sp}).",
                    )
                )
                self._engage(mob, ts)
                return [pack_combat_sub_objects(session, subs)]
            if cc_spec is not None and (spell is None or not spell.dice):
                save_kind, (dname, dkind, dmag, ddur) = cc_spec
                dc = self.spell_dc(spell.level if spell is not None else 1, ts)
                s_roll = r.randint(1, 20)
                s_tot = s_roll + mob.save_bonus(save_kind)
                saved = s_roll == 20 or (s_roll != 1 and s_tot >= dc)
                subs.append(build_self_prop_sub_object(self.next_sub_seq(), PROP_IN_COMBAT, b"\x01"))
                subs.append(build_entity_prop_sub_object(self.next_entity_seq(mob.iid), mob.iid, PROP_NPC_ENEMY, player_iid[:8]))
                if saved:
                    msg = f"[Spell] {mob.name} resists {label} ({save_kind.title()} SAVE {s_tot} vs DC {dc}, SP {self.sp}/{self.max_sp})."
                else:
                    mob.apply_debuff(dname, dkind, dmag, ddur, ts)
                    msg = f"[Spell] {label} inflicts {dname} on {mob.name} for {int(ddur)}s ({save_kind.title()} FAIL {s_tot} vs DC {dc}, SP {self.sp}/{self.max_sp})."
                subs.append(build_server_chat_sub_object(self.next_chat_seq(), self.next_msg_seq(), msg))
                self._engage(mob, ts)
                return [pack_combat_sub_objects(session, subs)]

            if spell is not None and spell.dice:
                dmg = spell.roll(self.level, r)
            elif db_spell is not None and db_spell.dice_num > 0 and db_spell.dice_sides > 0:
                cl = min(self.level, db_spell.max_caster_level or self.level)
                dmg = sum(r.randint(1, db_spell.dice_sides) for _ in range(cl * db_spell.dice_num)) + cl * db_spell.flat_per_cl
            else:
                dmg = r.randint(6, 14) + max(0, (max(self.abilities["INT"], self.abilities["CHA"], self.abilities["WIS"]) - 10) // 2)
            dmg, elem_note = _scale_spell_dmg(dmg, mob)
            dmg = self._spell_damage_to(mob, label, dmg)
            dot_spec = _match_dot_spell(label)
            dot_note = ""
            if dot_spec is not None and mob.hp > 0:
                dt_kind, dt_dmg, dt_dur = dot_spec
                if "extend" in self.metamagic:
                    dt_dur *= 2.0
                mob.dots[label] = (dt_kind, dt_dmg, ts + 2.0, ts + dt_dur)
                dot_note = f" [DoT {dt_dmg}/{dt_kind} {int(dt_dur)}s]"
            mob.hp = max(0, mob.hp - dmg)
            subs.append(build_self_prop_sub_object(self.next_sub_seq(), PROP_IN_COMBAT, b"\x01"))
            subs.append(build_entity_prop_sub_object(self.next_entity_seq(mob.iid), mob.iid, PROP_NPC_ENEMY, player_iid[:8]))
            subs.append(
                build_entity_prop_sub_object(
                    self.next_entity_seq(mob.iid), mob.iid, PROP_HIT_POINTS_SHARED, encode_signed_int32_wire(mob.hp)
                )
            )
            subs.append(
                build_server_chat_sub_object(
                    self.next_chat_seq(),
                    self.next_msg_seq(),
                    f"[Spell] {label} hits {mob.name} for {dmg} damage!{elem_note}{dot_note} "
                    f"(SP {self.sp}/{self.max_sp}, Foe HP {mob.hp}/{mob.max_hp})",
                )
            )
            if mob.hp <= 0:
                subs.extend(self._finish_monster_kill(mob))
            else:
                self._engage(mob, ts)
            return [pack_combat_sub_objects(session, subs)]

        # Recognised buff spell (or non-harmful spell with no healing dice) -> timed ActiveBuff!
        buff_spec = _match_buff_spell_typed(label) if (spell is None or not spell.harmful) else None
        if buff_spec is not None or (spell is not None and not spell.harmful and not spell.dice):
            from .effect_bar import build_add_effect_sub, build_remove_effect_sub, effect_did_for_buff

            stat, bonus, dur, btype = buff_spec if buff_spec is not None else ("ac", 2, 180.0, "untyped")
            if "extend" in self.metamagic:
                dur *= 2.0
            prev_buff = self.active_buffs.get(label.lower())
            if prev_buff is not None and prev_buff.effect_id:
                subs.append(build_remove_effect_sub(self.next_chat_seq(), prev_buff.effect_id))
            edid = effect_did_for_buff(label) or (ability_did if (ability_did >> 24) == 0x70 else 0)
            eid = self.alloc_effect_id() if edid else 0
            self.apply_buff(label, stat, bonus, dur, now=ts, effect_id=eid, effect_did=edid, bonus_type=btype)
            if edid and eid:
                subs.append(build_add_effect_sub(self.next_chat_seq(), edid, eid, duration_sec=dur, applied_at=turbine_server_time()))
            subs.append(
                build_server_chat_sub_object(
                    self.next_chat_seq(),
                    self.next_msg_seq(),
                    f"[Buff] {label} active: +{bonus} {stat.upper()} ({btype}) for {int(dur)}s "
                    f"(Effective AC {self.effective_ac(ts)}, SP {self.sp}/{self.max_sp}).",
                )
            )
            return [pack_combat_sub_objects(session, subs)]

        # Otherwise treat as self-heal (applying Reaper self-healing penalty)!
        raw_heal = spell.roll(self.level, r) if (spell is not None and spell.dice) else r.randint(8, 16)
        raw_heal, _ = _scale_spell_dmg(raw_heal)
        diff = parse_difficulty(self.difficulty)
        heal = max(1, int(round(raw_heal * diff.self_heal_mult)))
        reaper_note = f" [Reaper x{diff.self_heal_mult:.2f}]" if diff.reaper_skulls > 0 else ""
        self.hp = min(self.max_hp, self.hp + heal)
        subs.append(build_self_prop_sub_object(self.next_sub_seq(), PROP_HIT_POINTS, encode_signed_int32_wire(self.hp)))
        subs.append(
            build_server_chat_sub_object(
                self.next_chat_seq(),
                self.next_msg_seq(),
                f"[Spell] {label}: restored {heal} HP{reaper_note} "
                f"(HP {self.hp}/{self.max_hp}, SP {self.sp}/{self.max_sp}).",
            )
        )
        return [pack_combat_sub_objects(session, subs)]

    def _spell_resisted(self, mob: LiveMonster, r) -> str:
        """Spell resistance: '' when the spell gets through, else the combat-log note."""
        resisted, roll = monster_ai.spell_resistance_check(self.level, mob.spell_resistance, r)
        if not resisted:
            return ""
        return f"spell resistance {mob.spell_resistance}: rolled {roll}+{self.level}={roll + self.level}"

    def _spell_damage_to(self, mob: LiveMonster, label: str, dmg: int) -> int:
        """Spell damage after the monster's energy resistance (by the spell's element) and its MRR."""
        kind = monster_ai.energy_of(label)
        if kind and mob.energy_resist.get(kind):
            dmg = max(0, dmg - mob.energy_resist[kind])
        return rules.mitigate(dmg, mob.mrr) if dmg > 0 else 0

    def _finish_monster_kill(self, mob: LiveMonster) -> list[bytes]:
        from .live_rules import parse_difficulty
        from .protocol_ui_rpc import build_xp_popup_sub

        self.recent_kills.append(mob.iid)
        mob.alive = False
        mob.engaged = False
        mob.hp = -10
        self.kills += 1
        xp_gain = self.scale_xp(mob.xp_reward)
        gold_gain = max(0, int(round(mob.gold_reward * self.gold_rate)))
        self.xp += xp_gain
        self.gold += gold_gain
        diff = parse_difficulty(self.difficulty)
        reaper_note = ""
        if diff.reaper_skulls > 0:
            rxp = max(1, diff.reaper_xp_bonus // 4)
            self.reaper_xp += rxp
            new_pts = self.reaper_xp // 1000
            if new_pts > self.reaper_points:
                self.reaper_points = new_pts
                reaper_note = f" +{rxp} RXP (REAPER POINT EARNED: {self.reaper_points}!)"
            else:
                reaper_note = f" +{rxp} RXP"
        lvl_msg = ""
        if self.check_level_ups():
            lvl_msg = f" LEVEL UP! Now Level {self.level} (Max HP {self.max_hp}, Max SP {self.max_sp})!"

        slayer_note = ""
        slayer_xp = 0
        zslug = catalog_zone_slug(self.zone_slug)
        if zslug not in _SAFE_HUB_ZONES and (zslug == "korthos_island" or (self.cell_id & 0xFF) == 0xDF):
            scnt = int(self.wilderness_slayers.get(zslug, 0)) + 1
            self.wilderness_slayers[zslug] = scnt
            if scnt in (10, 25, 50, 100, 200):
                slayer_xp = self.scale_xp(scnt * 15)
                self.xp += slayer_xp
                slayer_note = f" [Slayer Milestone: {scnt} kills! +{slayer_xp} XP]"
                if self.check_level_ups():
                    lvl_msg = f" LEVEL UP! Now Level {self.level} (Max HP {self.max_hp}, Max SP {self.max_sp})!"

        out = [
            build_entity_prop_sub_object(self.next_entity_seq(mob.iid), mob.iid, PROP_DEATH_LIFE_STATE, b"\x00\x03"),
            build_entity_prop_sub_object(self.next_entity_seq(mob.iid), mob.iid, PROP_DEATH_LIFE_STATE, b"\x00\x02"),
            build_entity_prop_sub_object(
                self.next_entity_seq(mob.iid), mob.iid, PROP_HIT_POINTS_SHARED, encode_signed_int32_wire(-10)
            ),
            build_entity_prop_sub_object(self.next_entity_seq(mob.iid), mob.iid, PROP_NPC_ENEMY, b"\x00" * 8),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_IN_COMBAT, b"\x00"),
            build_xp_popup_sub(self.next_chat_seq(), max(1, xp_gain + slayer_xp)),
            build_server_chat_sub_object(
                self.next_chat_seq(),
                self.next_msg_seq(),
                f"[Victory] You slew {mob.name}! +{xp_gain} XP{reaper_note}, +{gold_gain} gp "
                f"(Total XP {self.xp}, Kills {self.kills}).{slayer_note}{lvl_msg}",
            ),
        ]
        if lvl_msg:
            out.append(build_self_prop_sub_object(self.next_sub_seq(), PROP_MAX_HIT_POINTS, encode_signed_int32_wire(self.max_hp)))
            out.append(build_self_prop_sub_object(self.next_sub_seq(), PROP_HIT_POINTS, encode_signed_int32_wire(self.hp)))
            if self.max_sp > 0:
                out.append(build_self_prop_sub_object(self.next_sub_seq(), PROP_MAX_SPELL_POINTS, encode_signed_int32_wire(self.max_sp)))
                out.append(build_self_prop_sub_object(self.next_sub_seq(), PROP_SPELL_POINTS, encode_signed_int32_wire(self.sp)))
        return out

    def _monster_counter_attack(self, mob: LiveMonster, r: random.Random, ranged: bool = False) -> list[bytes]:
        """One attack by `mob` against the player: its attack bonus against your effective AC (d20, or
        the current game's hit chance when that setting is on), damage from one of its innate attacks
        picked at random, after your physical resistance rating."""
        now = self.last_tick_now or time.time()
        m_atk = mob.effective_attack_bonus(now)
        ac = self.effective_ac(now)
        hit, _m_roll, roll_text = monster_ai.attack_roll(m_atk, ac, r, self.modern_hit_chance)
        if not hit:
            verb = "shoots at you" if ranged else "attacks you"
            return [
                build_server_chat_sub_object(
                    self.next_chat_seq(),
                    self.next_msg_seq(),
                    f"[Combat] {mob.name} {verb} and misses ({roll_text}).",
                )
            ]
        if mob.attacks:
            from .spells import roll_dice

            pick = min(len(mob.attacks), max(1, r.randint(1, len(mob.attacks)))) - 1
            m_dmg = max(1, roll_dice(mob.attacks[pick], r) + mob.damage_bonus)
        else:
            m_dmg = r.randint(1, max(1, mob.damage_max))
        if mob.blood_frenzy and mob.hp < mob.max_hp // 2:
            m_dmg += 2
        m_dmg = rules.mitigate(m_dmg, self.effective_prr())
        block_note = ""
        if self.blocking_active:
            bab = _base_attack_bonus(_ARCHETYPE_BASE.get(self.class_name, self.class_name), self.level)
            cstyle = self.combat_style()
            b_style = "shield" if cstyle == COMBAT_STYLE_SHIELD else ("two_weapon" if cstyle == COMBAT_STYLE_DUAL else "other")
            dr = rules.blocking_damage_reduction(bab, b_style)
            reduced = min(dr, m_dmg)
            m_dmg = max(0, m_dmg - reduced)
            block_note = f" [Block -{reduced} DR]"
        return self._apply_player_damage(mob, m_dmg, f"{mob.name} {'shoots' if ranged else 'hits'} you for {m_dmg} damage!{block_note}")

    def _apply_player_damage(self, mob: LiveMonster, m_dmg: int, text: str) -> list[bytes]:
        """Take `m_dmg` from `mob`; at 0 HP you die and every monster fighting you resets."""
        self.hp -= m_dmg
        if self.hp <= 0:
            # Defeated: you lie dead (life state 3, as live) and every monster fighting you resets;
            # the Spirit Binder revives you after DEATH_RELEASE_SEC (see `tick`).
            self.deaths += 1
            self.hp = 0
            self.life_state = LIFE_DEAD
            self.dead_until = (self.last_tick_now or time.time()) + DEATH_RELEASE_SEC
            out: list[bytes] = []
            for other in self.monsters.values():
                if other.alive and other.engaged:
                    out.extend(self._disengage(other, reset_hp=True))
            out += [
                build_self_prop_sub_object(self.next_sub_seq(), PROP_HIT_POINTS, encode_signed_int32_wire(0)),
                build_self_prop_sub_object(self.next_sub_seq(), PROP_DEATH_LIFE_STATE, b"\x00\x03"),
                build_self_prop_sub_object(self.next_sub_seq(), PROP_IN_COMBAT, b"\x00"),
                build_server_chat_sub_object(
                    self.next_chat_seq(),
                    self.next_msg_seq(),
                    f"[Defeated] {mob.name} hit you for {m_dmg} damage and you fell! "
                    f"The Spirit Binder will revive you in {int(DEATH_RELEASE_SEC)} seconds.",
                ),
            ]
            return out
        return [
            build_self_prop_sub_object(self.next_sub_seq(), PROP_HIT_POINTS, encode_signed_int32_wire(self.hp)),
            build_server_chat_sub_object(
                self.next_chat_seq(),
                self.next_msg_seq(),
                f"[Combat] {text} (HP {self.hp}/{self.max_hp})",
            ),
        ]

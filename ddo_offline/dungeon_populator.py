"""Automatic Dungeon Population Engine for DDO Offline.

Uses decoded room geometry (`cellmesh.DungeonReader.rooms`) and verified `0x70xxxxxx`
templates to automatically populate uncaptured/empty dungeons with themed monsters,
a boss, a mid-dungeon Rest Shrine, interactable levers/doors, breakables, and an
End Treasure Chest — so entering a dungeon or starting a quest immediately delivers
a complete playable run with zero manual chat commands.
"""

from __future__ import annotations

import math
import re
import struct
from typing import Any, Optional

from .live_rules import classify_monster_traits, parse_difficulty

# Verified object templates from client_gamelogic.dat / live captures.
MOB_MELEE_DID = 0x7000B82C     # Devourer Minion (melee creature template)
MOB_CASTER_DID = 0x7000B82F    # Devourer Acolyte (caster creature template)
SHRINE_TEMPLATE_DID = 0x7000018E
CHEST_TEMPLATE_DID = 0x7000B589
LEVER_TEMPLATE_DID = 0x7000B58A
BREAKABLE_TEMPLATE_DID = 0x700033F9

DUNGEON_THEMES: dict[str, dict[str, Any]] = {
    "sahuagin": {
        "mobs": (("Sahuagin Warrior", MOB_MELEE_DID), ("Sahuagin Acolyte", MOB_CASTER_DID)),
        "boss": ("Sahuagin High Priestess", MOB_CASTER_DID),
    },
    "undead": {
        "mobs": (("Skeleton Warrior", MOB_MELEE_DID), ("Zombie", MOB_MELEE_DID), ("Necromancer Acolyte", MOB_CASTER_DID)),
        "boss": ("Necromancer Lord", MOB_CASTER_DID),
    },
    "kobold": {
        "mobs": (("Kobold Warrior", MOB_MELEE_DID), ("Kobold Shaman", MOB_CASTER_DID)),
        "boss": ("Kobold Chieftain", MOB_MELEE_DID),
    },
    "spider": {
        "mobs": (("Giant Spider", MOB_MELEE_DID), ("Cave Scorpion", MOB_MELEE_DID)),
        "boss": ("Broodmother Spider", MOB_MELEE_DID),
    },
    "construct": {
        "mobs": (("Iron Construct", MOB_MELEE_DID), ("Arcane Sentry", MOB_CASTER_DID)),
        "boss": ("Warforged Foreman", MOB_MELEE_DID),
    },
    "hobgoblin": {
        "mobs": (("Hobgoblin Soldier", MOB_MELEE_DID), ("Hobgoblin Witch Doctor", MOB_CASTER_DID)),
        "boss": ("Hobgoblin Warlord", MOB_MELEE_DID),
    },
    "pirate": {
        "mobs": (("Bloodtide Buccaneer", MOB_MELEE_DID), ("Pirate Swashbuckler", MOB_CASTER_DID)),
        "boss": ("Captain Bloodtide", MOB_MELEE_DID),
    },
    "dragon": {
        "mobs": (("Draconic Cultist", MOB_CASTER_DID), ("Fire Giant", MOB_MELEE_DID)),
        "boss": ("Red Dragon Velah", MOB_MELEE_DID),
    },
    "vampire": {
        "mobs": (("Vampire Spawn", MOB_MELEE_DID), ("Barovian Werewolf", MOB_MELEE_DID), ("Strahd Acolyte", MOB_CASTER_DID)),
        "boss": ("Strahd's Lieutenant", MOB_CASTER_DID),
    },
    "default": {
        "mobs": (("Bandit Marauder", MOB_MELEE_DID), ("Cultist Mage", MOB_CASTER_DID)),
        "boss": ("Dungeon Guardian", MOB_MELEE_DID),
    },
}


def pick_dungeon_theme(area_name: str, quest_name: str = "") -> str:
    """Choose an authentic enemy theme for a dungeon from its area or quest name."""
    low = f"{area_name} {quest_name}".lower()
    if any(w in low for w in ("sahuagin", "korthos", "redemption", "sacrifice", "misery", "grotto", "wave", "tidal")) or re.search(r"\bsea\b", low):
        return "sahuagin"
    if any(w in low for w in ("ravenloft", "strahd", "barovia", "vampire", "castle")):
        return "vampire"
    if any(w in low for w in ("crypt", "tomb", "rest", "necro", "doom", "undead", "catacomb", "delera", "grave", "barrow")):
        return "undead"
    if any(w in low for w in ("shan", "tangleroot", "splinterskull", "hobgoblin")):
        return "hobgoblin"
    if any(w in low for w in ("pirate", "three_barrel", "three-barrel", "cove", "bloodtide")):
        return "pirate"
    if any(w in low for w in ("vault_of_night", "vault of night", "gianthold", "dragon", "velah", "giant")):
        return "dragon"
    if any(w in low for w in ("kobold", "waterworks", "sewer", "durk", "baudry", "smuggler", "mine", "gnash")):
        return "kobold"
    if any(w in low for w in ("spider", "miller", "scorpion", "haverdasher", "web", "vermin", "nest", "cellar")):
        return "spider"
    if any(w in low for w in ("warehouse", "information", "construct", "cannith", "forge", "clockwork", "golem", "sharn", "forged", "blades")):
        return "construct"
    return "default"


def _room_xyz(room: Any) -> tuple[float, float, float]:
    return (float(getattr(room, "x", 0.0)), float(getattr(room, "y", 0.0)), float(getattr(room, "z", 0.0)))


def _room_cell(room: Any) -> int:
    return int(getattr(room, "cell", 0))


def build_dungeon_population_entries(
    area: Any,
    rooms: list[Any],
    *,
    region: int,
    start_xyz: tuple[float, float, float],
    first_index: int = 0x400,
    max_monsters: int = 8,
) -> list[dict]:
    """Build real zone-stream `03 00 02` / `04 00 01` spawn entries across non-starting dungeon rooms."""
    from .npc_places import NpcPlace, npc_spawn_entry

    if not rooms or getattr(area, "public", False):
        return []

    theme_key = pick_dungeon_theme(str(getattr(area, "name", "")))
    theme = DUNGEON_THEMES[theme_key]
    mobs = theme["mobs"]
    boss_name, boss_did = theme["boss"]

    sx, sy, sz = start_xyz
    far_rooms = sorted(
        [r for r in rooms if math.hypot(_room_xyz(r)[0] - sx, _room_xyz(r)[1] - sy) >= 10.0],
        key=lambda r: math.hypot(_room_xyz(r)[0] - sx, _room_xyz(r)[1] - sy),
    )
    if not far_rooms:
        far_rooms = list(rooms)

    entries: list[dict] = []
    idx = first_index

    def _emit(did: int, name: str, room: Any, ox: float = 0.0, oy: float = 0.0) -> None:
        nonlocal idx
        rx, ry, rz = _room_xyz(room)
        place = NpcPlace(
            area=int(area.did),
            template=int(did),
            name=name,
            region=int(region),
            block_x=int(area.block_x),
            block_y=int(area.block_y),
            room=_room_cell(room),
            x=rx + ox,
            y=ry + oy,
            z=rz,
            yaw=0.0,
        )
        entries.append(npc_spawn_entry(idx, place))
        idx += 1

    # Regular monsters spread across non-starting rooms
    for i in range(min(max_monsters, len(far_rooms))):
        m_name, m_did = mobs[i % len(mobs)]
        _emit(m_did, m_name, far_rooms[i])

    # Midpoint Rest Shrine + Breakables + Lever
    mid_room = far_rooms[len(far_rooms) // 2]
    _emit(SHRINE_TEMPLATE_DID, "Rest Shrine", mid_room, ox=2.0)
    _emit(BREAKABLE_TEMPLATE_DID, "Wooden Crate", far_rooms[0], ox=-2.0)
    if len(far_rooms) > 1:
        _emit(LEVER_TEMPLATE_DID, "Ancient Lever", far_rooms[min(1, len(far_rooms) - 1)], oy=2.0)
        _emit(BREAKABLE_TEMPLATE_DID, "Supply Barrel", far_rooms[min(2, len(far_rooms) - 1)], oy=-2.0)

    # Farthest room: Boss + End Treasure Chest
    boss_room = far_rooms[-1]
    _emit(boss_did, boss_name, boss_room)
    _emit(CHEST_TEMPLATE_DID, "Treasure Chest", boss_room, ox=3.0)
    return entries


def populate_combat_state_encounters(
    combat_st: Any,
    *,
    theme_hint: str = "",
    boss_name_override: str = "",
    level: Optional[int] = None,
    count: int = 5,
) -> dict[str, Any]:
    """Populate live runtime encounters (monsters, boss, shrine, lever, breakable, chest) into `combat_st`."""
    from .world_combat import LiveMonster

    theme_key = pick_dungeon_theme(str(getattr(combat_st, "zone_slug", "")), theme_hint)
    theme = DUNGEON_THEMES[theme_key]
    mobs_tpl = theme["mobs"]
    boss_name, boss_did = theme["boss"]
    if boss_name_override:
        if boss_name_override.lower() not in boss_name.lower():
            boss_name = f"{boss_name_override.title()} ({boss_name})" if " " not in boss_name_override else boss_name_override

    lvl = max(1, int(level or getattr(combat_st, "level", 1)))
    diff = parse_difficulty(getattr(combat_st, "difficulty", "normal"))

    # Pick positions from loaded dungeon rooms if available, otherwise forward corridor
    px = float(getattr(combat_st, "pos_x", 0.0))
    py = float(getattr(combat_st, "pos_y", 0.0))
    pz = float(getattr(combat_st, "pos_z", 0.0))
    positions: list[tuple[float, float, float]] = []
    dungeon = getattr(combat_st, "dungeon", None)
    rooms = list(getattr(dungeon, "rooms", None) or [])
    if rooms:
        far_rooms = sorted(
            [r for r in rooms if math.hypot(_room_xyz(r)[0] - px, _room_xyz(r)[1] - py) >= 10.0],
            key=lambda r: math.hypot(_room_xyz(r)[0] - px, _room_xyz(r)[1] - py),
        )
        for r in far_rooms:
            positions.append(_room_xyz(r))
    if not positions:
        for i in range(max(4, count + 2)):
            positions.append((px + 12.0 + i * 7.5, py + (2.5 if i % 2 else -2.5), pz))

    base_seq = len(combat_st.monsters) + len(combat_st.spawn_names) + 1
    created_mobs: list[str] = []

    def _make_mob(idx_off: int, did: int, name: str, pos: tuple[float, float, float], is_boss: bool = False) -> LiveMonster:
        iid = struct.pack("<I", 0xBA000000 + base_seq + idx_off) + b"\x04\x00\x2a\x03"
        traits = classify_monster_traits(name, lvl + (1 if is_boss else 0))
        base_hp = max(18, lvl * (28 if is_boss else 14))
        scaled_hp = max(1, int(round(base_hp * diff.hp_mult)))
        mob = LiveMonster(
            iid=iid,
            entity_did=did,
            name=name,
            max_hp=scaled_hp,
            hp=scaled_hp,
            ac=max(8, 11 + lvl + (2 if is_boss else 0) + diff.ac_mod),
            attack_bonus=2 + lvl + (2 if is_boss else 0) + diff.atk_mod,
            damage_max=max(4, int(round((4 + lvl * 2 + (3 if is_boss else 0)) * diff.dmg_mult))),
            xp_reward=max(30, int(round((260 if is_boss else 100) * lvl * diff.xp_mult))),
            gold_reward=max(5, (25 if is_boss else 8) * lvl),
            home=pos,
            pos=list(pos),
            level=lvl + (1 if is_boss else 0),
            role="caster" if traits.is_caster else "melee",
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
            fort_save=lvl + (2 if is_boss else 1) + diff.save_mod,
            ref_save=lvl + (1 if is_boss else 0) + diff.save_mod,
            will_save=lvl + (2 if is_boss else 0) + diff.save_mod,
        )
        combat_st.monsters[iid] = mob
        combat_st.spawn_names[iid] = (did, name)
        combat_st.spawn_pos[iid] = pos
        return mob

    for i in range(max(1, count)):
        m_name, m_did = mobs_tpl[i % len(mobs_tpl)]
        pos = positions[i % len(positions)]
        _make_mob(i, m_did, m_name, pos, is_boss=False)
        created_mobs.append(m_name)

    boss_pos = positions[-1]
    _make_mob(count + 1, boss_did, boss_name, boss_pos, is_boss=True)

    # Register interactive props: Rest Shrine, Lever, Breakable, End Treasure Chest
    shrine_pos = positions[len(positions) // 2]
    shrine_iid = struct.pack("<I", 0xBA100000 + base_seq) + b"\x04\x00\x2a\x03"
    combat_st.spawn_names[shrine_iid] = (SHRINE_TEMPLATE_DID, "Rest Shrine")
    combat_st.spawn_pos[shrine_iid] = (shrine_pos[0] + 2.0, shrine_pos[1], shrine_pos[2])

    lever_iid = struct.pack("<I", 0xBA100001 + base_seq) + b"\x04\x00\x2a\x03"
    combat_st.spawn_names[lever_iid] = (LEVER_TEMPLATE_DID, "Ancient Lever")
    combat_st.spawn_pos[lever_iid] = (positions[0][0] + 1.5, positions[0][1], positions[0][2])

    breakable_iid = struct.pack("<I", 0xBA100002 + base_seq) + b"\x04\x00\x2a\x03"
    combat_st.spawn_names[breakable_iid] = (BREAKABLE_TEMPLATE_DID, "Wooden Crate")
    combat_st.spawn_pos[breakable_iid] = (positions[0][0] - 1.5, positions[0][1], positions[0][2])
    if hasattr(combat_st, "breakables"):
        combat_st.breakables.add(breakable_iid)

    chest_iid = struct.pack("<I", 0xBA100003 + base_seq) + b"\x04\x00\x2a\x03"
    combat_st.spawn_names[chest_iid] = (CHEST_TEMPLATE_DID, "Treasure Chest")
    combat_st.spawn_pos[chest_iid] = (boss_pos[0] + 2.5, boss_pos[1], boss_pos[2])

    return {
        "theme": theme_key,
        "monsters": created_mobs,
        "boss": boss_name,
        "chest_iid": chest_iid,
        "shrine_iid": shrine_iid,
        "lever_iid": lever_iid,
        "breakable_iid": breakable_iid,
    }

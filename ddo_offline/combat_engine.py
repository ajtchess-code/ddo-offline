"""Authentic D&D 3.5e / DDO d20 Combat, Spellcasting, and Encounter Simulator.

Reads real Weapon and Spell definitions from SQLite (`game_entities`) and runs
full d20 attack rolls, critical threat/confirmation, DR bypass, spell DCs,
Reflex/Fortitude/Will saves, and Korthos/Stormreach quest encounters.
"""

from __future__ import annotations

import json
import math
import random
from dataclasses import dataclass, field
from typing import Any, Optional

from .character_service import CharacterSheet
from .rules_db import OfflineRulesDB


@dataclass
class EnemyTemplate:
    id: str
    name: str
    cr: int
    max_hp: int
    ac: int
    attack_bonus: int
    damage_dice: tuple[int, int, int]  # (num, sides, flat)
    fort: int
    refl: int
    will: int
    dr: int = 0
    dr_bypass: str = "Magic"
    xp_reward: int = 120
    plat_reward: int = 12
    zone: str = "Korthos Island"


KORTHOS_ENCOUNTERS: dict[str, EnemyTemplate] = {
    "sahuagin_warrior": EnemyTemplate(
        id="sahuagin_warrior",
        name="Sahuagin Warrior",
        cr=1,
        max_hp=28,
        ac=14,
        attack_bonus=4,
        damage_dice=(1, 6, 2),
        fort=3,
        refl=2,
        will=1,
        xp_reward=180,
        plat_reward=15,
        zone="The Grotto / Korthos Village",
    ),
    "kobold_shaman": EnemyTemplate(
        id="kobold_shaman",
        name="Kobold Thrower / Shaman",
        cr=2,
        max_hp=36,
        ac=15,
        attack_bonus=5,
        damage_dice=(1, 8, 2),
        fort=2,
        refl=5,
        will=4,
        xp_reward=260,
        plat_reward=22,
        zone="Waterworks / Stormreach Harbor",
    ),
    "devourer_acolyte": EnemyTemplate(
        id="devourer_acolyte",
        name="Cult of the Devourer Acolyte",
        cr=3,
        max_hp=54,
        ac=16,
        attack_bonus=7,
        damage_dice=(1, 8, 4),
        fort=4,
        refl=3,
        will=6,
        dr=2,
        dr_bypass="Magic",
        xp_reward=420,
        plat_reward=35,
        zone="Redemption / Korthos Island",
    ),
    "ice_flenser": EnemyTemplate(
        id="ice_flenser",
        name="Mind Flayer of Misery's Peak",
        cr=5,
        max_hp=115,
        ac=19,
        attack_bonus=10,
        damage_dice=(2, 6, 5),
        fort=5,
        refl=6,
        will=9,
        dr=5,
        dr_bypass="Cold Iron",
        xp_reward=950,
        plat_reward=90,
        zone="Misery's Peak",
    ),
    "velah_scion": EnemyTemplate(
        id="velah_scion",
        name="Red Dragon Wyrmling (Vault Trial)",
        cr=10,
        max_hp=320,
        ac=25,
        attack_bonus=16,
        damage_dice=(2, 10, 9),
        fort=11,
        refl=9,
        will=10,
        dr=10,
        dr_bypass="Magic",
        xp_reward=3200,
        plat_reward=350,
        zone="Vault of Night",
    ),
}


def roll_dice(num: int, sides: int, rng: random.Random) -> list[int]:
    return [rng.randint(1, max(1, sides)) for _ in range(max(1, num))]


def roll_weapon_attack(
    sheet: CharacterSheet,
    enemy: EnemyTemplate,
    rng: Optional[random.Random] = None,
) -> dict[str, Any]:
    """Resolve one D&D 3.5e / DDO weapon swing from `sheet` against `enemy`."""
    r = rng or random.Random()
    w = sheet.equipped_weapon or {
        "name": "Unarmed Strike",
        "attack_mod": "Strength",
        "w_mult": 1.0,
        "dice_num": 1,
        "dice_sides": 4,
        "enhancement": 0,
        "crit_range": 1,
        "crit_mult": 2,
        "dr_bypass": ["Bludgeon"],
    }
    atk_stat = str(w.get("attack_mod", "Strength"))
    stat_mod = sheet.ability_mods.get(atk_stat, sheet.ability_mods["Strength"])
    enh = int(w.get("enhancement", 0))
    total_atk_bonus = sheet.bab + stat_mod + enh

    d20 = r.randint(1, 20)
    total_roll = d20 + total_atk_bonus
    crit_min = 21 - max(1, int(w.get("crit_range", 1)))
    is_nat1 = d20 == 1
    is_nat20 = d20 == 20
    hit = (not is_nat1) and (is_nat20 or total_roll >= enemy.ac)

    is_crit = False
    confirm_roll = None
    if hit and d20 >= crit_min:
        c20 = r.randint(1, 20)
        confirm_roll = c20 + total_atk_bonus
        is_crit = c20 == 20 or confirm_roll >= enemy.ac

    damage = 0
    dr_blocked = 0
    rolls: list[int] = []
    if hit:
        dice_n = max(1, int(math.ceil(float(w.get("w_mult", 1.0)) * int(w.get("dice_num", 1)))))
        dice_s = int(w.get("dice_sides", 8))
        rolls = roll_dice(dice_n, dice_s, r)
        raw_dmg = sum(rolls) + max(0, stat_mod) + enh
        if is_crit:
            raw_dmg *= max(2, int(w.get("crit_mult", 2)))
        bypasses = set(str(x).lower() for x in (w.get("dr_bypass") or []))
        if enemy.dr > 0 and enemy.dr_bypass.lower() not in bypasses:
            dr_blocked = min(enemy.dr, raw_dmg)
        damage = max(1, raw_dmg - dr_blocked)

    summary = (
        f"{sheet.name} swings {w['name']} -> d20({d20}) + {total_atk_bonus} = {total_roll} vs AC {enemy.ac}: "
        + (
            f"CRITICAL HIT ({confirm_roll}) for {damage} dmg!"
            if is_crit
            else (f"HIT for {damage} dmg" + (f" ({dr_blocked} DR)" if dr_blocked else "") if hit else "MISS!")
        )
    )
    return {
        "action": "weapon_attack",
        "weapon": w["name"],
        "d20": d20,
        "attack_bonus": total_atk_bonus,
        "total_attack": total_roll,
        "target_ac": enemy.ac,
        "hit": hit,
        "critical": is_crit,
        "confirm_roll": confirm_roll,
        "dice_rolls": rolls,
        "dr_blocked": dr_blocked,
        "damage": damage,
        "log": summary,
    }


def cast_spell_at_enemy(
    db: OfflineRulesDB,
    sheet: CharacterSheet,
    spell_name: str,
    enemy: EnemyTemplate,
    rng: Optional[random.Random] = None,
) -> dict[str, Any]:
    """Resolve casting any real DDO spell from SQLite against `enemy`."""
    r = rng or random.Random()
    row = db.conn.execute(
        "SELECT name, description, attributes_json FROM game_entities WHERE category='spell' AND name LIKE ? LIMIT 1",
        (spell_name,),
    ).fetchone()
    if not row:
        row = db.conn.execute(
            "SELECT name, description, attributes_json FROM game_entities WHERE category='spell' AND name LIKE ? LIMIT 1",
            (f"%{spell_name}%",),
        ).fetchone()
    attrs = json.loads(row["attributes_json"]) if row else {}
    resolved_name = row["name"] if row else spell_name

    # Find spell level & cost from character's spell list if present
    spell_level = 1
    sp_cost = 10
    for s in sheet.spells:
        if s["name"].lower() == resolved_name.lower():
            spell_level = int(s["level"])
            sp_cost = int(s["cost"])
            break

    max_cl = int(attrs.get("MaxCasterLevel", 10) or 10)
    cl = min(sheet.level, max_cl)
    cstat = sheet.casting_stat or "Intelligence"
    cmod = sheet.ability_mods.get(cstat, 0)
    dc = 10 + spell_level + cmod

    # Parse SpellDamage if present
    dmg_info = attrs.get("SpellDamage") or {}
    if isinstance(dmg_info, list):
        dmg_info = dmg_info[0] if dmg_info else {}
    dmg_type = str(dmg_info.get("Damage", "Force"))
    sdice = dmg_info.get("SpellDice") or {}
    if isinstance(sdice, list):
        sdice = sdice[0] if sdice else {}
    bonus_dice = sdice.get("BonusDice") or sdice.get("Dice") or {}
    if isinstance(bonus_dice, list):
        bonus_dice = bonus_dice[0] if bonus_dice else {}

    per_cl_num = int(bonus_dice.get("Number", 1) or 1)
    sides = int(bonus_dice.get("Sides", 6) or 6)
    flat_per_cl = int(bonus_dice.get("Bonus", 2) or 2)

    total_dice = max(1, cl * per_cl_num)
    rolls = roll_dice(total_dice, sides, r)
    raw_dmg = sum(rolls) + cl * flat_per_cl

    # Check saving throw from SpellDC
    dc_info = attrs.get("SpellDC") or {}
    if isinstance(dc_info, list):
        dc_info = dc_info[0] if dc_info else {}
    save_stat = str(dc_info.get("DCVersus", "")).strip()
    saved = False
    save_roll = None
    if save_stat:
        enemy_bonus = {"Fortitude": enemy.fort, "Reflex": enemy.refl, "Will": enemy.will}.get(save_stat, enemy.refl)
        s20 = r.randint(1, 20)
        save_roll = s20 + enemy_bonus
        saved = s20 == 20 or (s20 != 1 and save_roll >= dc)
        if saved:
            raw_dmg = max(1, raw_dmg // 2)

    save_txt = f" ({save_stat} save {save_roll} vs DC {dc}: {'SAVED - half' if saved else 'FAILED'})" if save_stat else ""
    summary = (
        f"{sheet.name} casts {resolved_name} (CL {cl}, -{sp_cost} SP) -> "
        f"{raw_dmg} {dmg_type} dmg!{save_txt}"
    )
    return {
        "action": "cast_spell",
        "spell": resolved_name,
        "school": attrs.get("School", "Universal"),
        "caster_level": cl,
        "sp_cost": sp_cost,
        "dc": dc,
        "save_type": save_stat or None,
        "save_roll": save_roll,
        "saved": saved,
        "damage_type": dmg_type,
        "dice_rolls": rolls,
        "damage": raw_dmg,
        "log": summary,
    }


def roll_enemy_attack(
    enemy: EnemyTemplate,
    sheet: CharacterSheet,
    rng: Optional[random.Random] = None,
) -> dict[str, Any]:
    r = rng or random.Random()
    d20 = r.randint(1, 20)
    total = d20 + enemy.attack_bonus
    hit = d20 != 1 and (d20 == 20 or total >= sheet.ac)
    dmg = 0
    if hit:
        n, s, flat = enemy.damage_dice
        dmg = sum(roll_dice(n, s, r)) + flat
    return {
        "attacker": enemy.name,
        "d20": d20,
        "total_attack": total,
        "target_ac": sheet.ac,
        "hit": hit,
        "damage": dmg,
        "log": (
            f"{enemy.name} attacks {sheet.name} -> d20({d20})+{enemy.attack_bonus}={total} vs AC {sheet.ac}: "
            + (f"HIT for {dmg} dmg!" if hit else "MISS!")
        ),
    }


def simulate_full_encounter(
    db: OfflineRulesDB,
    sheet: CharacterSheet,
    enemy_id: str,
    spell_name: Optional[str] = None,
    seed: Optional[int] = None,
) -> dict[str, Any]:
    """Run a complete turn-based DDO encounter and return the combat log + outcome."""
    enemy = KORTHOS_ENCOUNTERS.get(enemy_id) or KORTHOS_ENCOUNTERS["sahuagin_warrior"]
    rng = random.Random(seed)
    p_hp = sheet.current_hp
    p_sp = sheet.current_sp
    e_hp = enemy.max_hp
    logs: list[str] = [
        f"=== Encounter: {sheet.name} (L{sheet.level} {sheet.race} {sheet.primary_class}) vs {enemy.name} (CR {enemy.cr}, {e_hp} HP, AC {enemy.ac}) ==="
    ]
    rounds = 0

    while p_hp > 0 and e_hp > 0 and rounds < 30:
        rounds += 1
        if spell_name and p_sp >= 10:
            res = cast_spell_at_enemy(db, sheet, spell_name, enemy, rng=rng)
            p_sp = max(0, p_sp - res["sp_cost"])
        else:
            res = roll_weapon_attack(sheet, enemy, rng=rng)
        e_hp = max(0, e_hp - res["damage"])
        logs.append(f"[R{rounds}] {res['log']} (Enemy HP: {e_hp}/{enemy.max_hp})")
        if e_hp <= 0:
            break
        eres = roll_enemy_attack(enemy, sheet, rng=rng)
        p_hp = max(0, p_hp - eres["damage"])
        logs.append(f"[R{rounds}] {eres['log']} ({sheet.name} HP: {p_hp}/{sheet.max_hp})")

    victory = e_hp <= 0
    if victory:
        logs.append(f"VICTORY! Defeated {enemy.name} in {rounds} round(s). Earned +{enemy.xp_reward} XP and +{enemy.plat_reward} Platinum!")
    else:
        logs.append(f"DEFEAT! {sheet.name} was incapacitated after {rounds} round(s). Rest at a Spirit Binder / Shrine to recover.")

    return {
        "victory": victory,
        "rounds": rounds,
        "enemy": {
            "id": enemy.id,
            "name": enemy.name,
            "cr": enemy.cr,
            "zone": enemy.zone,
            "remaining_hp": e_hp,
            "max_hp": enemy.max_hp,
        },
        "player_remaining_hp": p_hp,
        "player_remaining_sp": p_sp,
        "xp_awarded": enemy.xp_reward if victory else 0,
        "platinum_awarded": enemy.plat_reward if victory else 0,
        "logs": logs,
    }

"""Live DDO rules, progression, bonus stacking, difficulty, and SQLite entity lookups.

Bridges the 16,662-row `game_entities` table in `data/ddo_offline.db` with the
client-decoded formulas in `rules.py`, `character_service.py`, and D&D 3.5e / DDO Wiki
mechanics so the live 3D UDP server computes authentic:
  - Heroic (1-20), Epic (21-30), and Legendary (31-34) XP & level-ups
  - Class Good/Poor saving throws, SP tables, Evasion, Divine Grace, and Sneak Attack dice
  - Typed DDO bonus stacking (Dodge & Untyped stack; all other types take highest)
  - Quest Difficulty & Reaper 1-10 scaling (HP, DMG, AC, ATK, saves, XP, favor, self-heal penalty)
  - Cached Item, Spell, Quest, and random Loot lookups from `game_entities`
  - Monster traits (DR/bypass, Fortification, SR, immunities, vulnerabilities, casters, Blood Frenzy)
"""

from __future__ import annotations

import json
import math
import random
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

from .character_service import HEROIC_XP_TABLE, SAVE_TYPE1_POOR, SAVE_TYPE2_GOOD
from .config import default_db_path
from . import rules

MAX_CHARACTER_LEVEL = 34

# Cumulative XP thresholds for levels 1..34 (index = level - 1).
# Levels 1..20 match HEROIC_XP_TABLE; 21..30 follow DDO's Epic table; 31..34 Legendary.
EPIC_XP_TABLE: tuple[int, ...] = tuple(HEROIC_XP_TABLE) + (
    561_000,    # L21
    811_000,    # L22
    1_111_000,  # L23
    1_461_000,  # L24
    1_861_000,  # L25
    2_311_000,  # L26
    2_811_000,  # L27
    3_361_000,  # L28
    3_961_000,  # L29
    4_611_000,  # L30
    5_411_000,  # L31
    6_311_000,  # L32
    7_311_000,  # L33
    8_411_000,  # L34
)

ICONIC_RACES: frozenset[str] = frozenset({
    "Bladeforged",
    "Morninglord",
    "Purple Dragon Knight",
    "Shadar-kai",
    "Deep Gnome",
    "Scourge Aasimar",
    "Razorclaw Shifter",
    "Trailblazer Tabaxi",
    "Chaosmancer",
    "Eladrin Chaosmancer",
})

STACKING_BONUS_TYPES: frozenset[str] = frozenset({"dodge", "untyped", "stacking"})

_ARCHETYPE_TO_BASE: dict[str, str] = {
    "Acolyte of the Skin": "Warlock",
    "Blightcaster": "Druid",
    "Dark Apostate": "Cleric",
    "Dark Hunter": "Ranger",
    "Dragon Lord": "Fighter",
    "Dragon Disciple": "Monk",
    "Sacred Fist": "Paladin",
    "Stormsinger": "Bard",
    "Wild Mage": "Sorcerer",
    "Fist of the Light": "Monk",
    "Spell Slinger": "Artificer",
}

# Fallback Good/Poor save classifications when SQLite `game_entities` isn't available.
_DEFAULT_GOOD_SAVES: dict[str, frozenset[str]] = {
    "Barbarian": frozenset({"fortitude"}),
    "Fighter": frozenset({"fortitude"}),
    "Paladin": frozenset({"fortitude"}),
    "Ranger": frozenset({"fortitude", "reflex"}),
    "Rogue": frozenset({"reflex"}),
    "Monk": frozenset({"fortitude", "reflex", "will"}),
    "Bard": frozenset({"reflex", "will"}),
    "Cleric": frozenset({"fortitude", "will"}),
    "Favored Soul": frozenset({"fortitude", "reflex", "will"}),
    "Druid": frozenset({"fortitude", "will"}),
    "Artificer": frozenset({"will"}),
    "Alchemist": frozenset({"fortitude", "reflex"}),
    "Warlock": frozenset({"will"}),
    "Wizard": frozenset({"will"}),
    "Sorcerer": frozenset({"will"}),
}


def xp_for_level(level: int) -> int:
    lvl = max(1, min(MAX_CHARACTER_LEVEL, int(level)))
    return EPIC_XP_TABLE[lvl - 1]


def level_for_xp(xp: int) -> int:
    val = max(0, int(xp))
    level = 1
    for i, threshold in enumerate(EPIC_XP_TABLE, start=1):
        if val >= threshold:
            level = i
        else:
            break
    return level


def stack_bonuses(bonuses: Iterable[tuple[str, int]]) -> int:
    """Apply DDO bonus-type stacking rules.

    `dodge` and `untyped` stack additively. All other bonus types keep only the
    highest positive bonus and most negative penalty per type.
    """
    total = 0
    best_pos: dict[str, int] = {}
    worst_neg: dict[str, int] = {}
    for btype, val in bonuses:
        iv = int(val)
        if iv == 0:
            continue
        bt = (btype or "untyped").strip().lower()
        if bt in STACKING_BONUS_TYPES:
            total += iv
        elif iv > 0:
            if iv > best_pos.get(bt, 0):
                best_pos[bt] = iv
        else:
            if iv < worst_neg.get(bt, 0):
                worst_neg[bt] = iv
    return total + sum(best_pos.values()) + sum(worst_neg.values())


def reaper_hp_bonus(reaper_points: int) -> int:
    """DDO Reaper Enhancement Tree HP bonus (4/point core + 8/point Grim Barricade cap 10)."""
    pts = max(0, int(reaper_points))
    return 4 * pts + 8 * min(pts, 10)


def class_has_evasion(class_name: str, level: int) -> bool:
    base = _ARCHETYPE_TO_BASE.get(class_name, class_name)
    if base in ("Rogue", "Monk") and level >= 2:
        return True
    if class_name == "Dark Hunter" and level >= 2:
        return True
    if base == "Ranger" and level >= 9:
        return True
    return False


def class_has_divine_grace(class_name: str, level: int) -> bool:
    base = _ARCHETYPE_TO_BASE.get(class_name, class_name)
    return base == "Paladin" and level >= 2


def divine_grace_bonus(class_name: str, level: int, cha_mod: int) -> int:
    """DDO Wiki Divine Grace cap: `min(2 + 3 * paladin_level, max(0, CHA mod))`."""
    if not class_has_divine_grace(class_name, level):
        return 0
    return min(2 + 3 * max(1, int(level)), max(0, int(cha_mod)))


def sneak_attack_dice(class_name: str, level: int) -> int:
    """Number of d6 sneak attack dice (Rogue / Dark Hunter scale every odd level)."""
    if class_name in ("Rogue", "Dark Hunter"):
        return max(1, (max(1, int(level)) + 1) // 2)
    return 1


# ---------------------------------------------------------------------------
# Quest Difficulty & Reaper 1-10 Scaling
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class QuestDifficulty:
    key: str
    label: str
    hp_mult: float
    dmg_mult: float
    ac_mod: int
    atk_mod: int
    save_mod: int
    xp_mult: float
    favor_mult: int
    reaper_skulls: int = 0
    self_heal_mult: float = 1.0
    reaper_xp_bonus: int = 0


def _build_difficulties() -> dict[str, QuestDifficulty]:
    diffs: dict[str, QuestDifficulty] = {
        "solo": QuestDifficulty("solo", "Solo", 0.65, 0.60, -2, -2, -2, 0.80, 1),
        "casual": QuestDifficulty("casual", "Casual", 0.75, 0.70, -1, -1, -1, 0.90, 1),
        "normal": QuestDifficulty("normal", "Normal", 1.00, 1.00, 0, 0, 0, 1.00, 1),
        "hard": QuestDifficulty("hard", "Hard", 1.35, 1.25, 2, 2, 2, 1.25, 2),
        "elite": QuestDifficulty("elite", "Elite", 1.75, 1.55, 4, 4, 4, 1.50, 3),
    }
    for skull in range(1, 11):
        key = f"reaper{skull}"
        diffs[key] = QuestDifficulty(
            key=key,
            label=f"Reaper {skull}",
            hp_mult=round(1.90 + 0.25 * (skull - 1), 2),
            dmg_mult=round(1.70 + 0.22 * (skull - 1), 2),
            ac_mod=5 + skull,
            atk_mod=5 + skull,
            save_mod=5 + skull,
            xp_mult=round(1.65 + 0.15 * skull, 2),
            favor_mult=3,
            reaper_skulls=skull,
            self_heal_mult=round(max(0.15, 0.60 - 0.04 * (skull - 1)), 2),
            reaper_xp_bonus=60 * skull,
        )
    return diffs


DIFFICULTIES: dict[str, QuestDifficulty] = _build_difficulties()


def parse_difficulty(raw: str) -> QuestDifficulty:
    q = (raw or "normal").strip().lower().replace(" ", "").replace("-", "").replace("_", "")
    if q in DIFFICULTIES:
        return DIFFICULTIES[q]
    m = re.match(r"^r(\d{1,2})$", q)
    if m:
        skull = max(1, min(10, int(m.group(1))))
        return DIFFICULTIES[f"reaper{skull}"]
    if q.startswith("reaper"):
        digits = re.sub(r"\D+", "", q)
        if digits:
            skull = max(1, min(10, int(digits)))
            return DIFFICULTIES[f"reaper{skull}"]
        return DIFFICULTIES["reaper1"]
    return DIFFICULTIES["normal"]


# ---------------------------------------------------------------------------
# Cached SQLite `game_entities` Loaders
# ---------------------------------------------------------------------------

_DB_CACHE: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}


def _load_category(category: str, db_path: Optional[Path] = None) -> dict[str, dict[str, Any]]:
    path = Path(db_path) if db_path is not None else default_db_path()
    key = (str(path.resolve()) if path.exists() else "", category)
    if key in _DB_CACHE:
        return _DB_CACHE[key]
    out: dict[str, dict[str, Any]] = {}
    if path.exists():
        try:
            conn = sqlite3.connect(str(path))
            try:
                for name, desc, attrs_json in conn.execute(
                    "SELECT name, description, attributes_json FROM game_entities WHERE category = ?",
                    (category,),
                ):
                    try:
                        attrs = json.loads(attrs_json or "{}")
                    except ValueError:
                        attrs = {}
                    attrs.setdefault("_desc", str(desc or ""))
                    out[str(name).lower()] = attrs
            finally:
                conn.close()
        except sqlite3.Error:
            pass
    _DB_CACHE[key] = out
    return out


def class_save_bonus(class_name: str, save: str, level: int, db_path: Optional[Path] = None) -> int:
    """Authentic DDO base saving throw for `class_name` at `level` (1..34)."""
    lvl = max(1, min(MAX_CHARACTER_LEVEL, int(level)))
    heroic = min(20, lvl)
    epic_bonus = max(0, (lvl - 20) // 2)
    skey = (save or "fortitude").strip().lower()
    col = {"fortitude": "Fortitude", "reflex": "Reflex", "will": "Will"}.get(skey, "Fortitude")
    base_cls = _ARCHETYPE_TO_BASE.get(class_name, class_name)

    classes = _load_category("class", db_path)
    attrs = classes.get(class_name.lower()) or classes.get(base_cls.lower())
    if attrs:
        stype = str(attrs.get(col, "")).strip()
        if not stype and attrs.get("BaseClass"):
            b_attrs = classes.get(str(attrs["BaseClass"]).lower()) or {}
            stype = str(b_attrs.get(col, "Type1")).strip()
        tbl = SAVE_TYPE2_GOOD if stype == "Type2" else SAVE_TYPE1_POOR
        return tbl[heroic] + epic_bonus

    is_good = skey in _DEFAULT_GOOD_SAVES.get(base_cls, frozenset())
    tbl = SAVE_TYPE2_GOOD if is_good else SAVE_TYPE1_POOR
    return tbl[heroic] + epic_bonus


def class_sp_for_level(
    class_name: str, level: int, casting_ability_mod: int = 0, db_path: Optional[Path] = None
) -> int:
    """Compute max SP from SQLite `SpellPointsPerLevel` + casting stat + Epic scaling."""
    lvl = max(1, min(MAX_CHARACTER_LEVEL, int(level)))
    heroic = min(20, lvl)
    base_cls = _ARCHETYPE_TO_BASE.get(class_name, class_name)
    classes = _load_category("class", db_path)
    attrs = classes.get(class_name.lower()) or classes.get(base_cls.lower()) or {}
    raw = attrs.get("SpellPointsPerLevel") or ""
    if not raw and attrs.get("BaseClass"):
        b_attrs = classes.get(str(attrs["BaseClass"]).lower()) or {}
        raw = b_attrs.get("SpellPointsPerLevel") or ""
    base_sp = 0
    if raw:
        parts = [float(p) for p in str(raw).split() if p.replace(".", "", 1).isdigit()]
        if parts:
            idx = min(heroic, len(parts) - 1)
            base_sp = int(parts[idx])
    if base_sp <= 0:
        return 0
    epic_extra = max(0, lvl - 20) * 45
    ability_bonus = max(0, int(casting_ability_mod)) * (9 + lvl * 2)
    return rules.max_spell_points(base_sp + epic_extra, ability_bonus=ability_bonus, level=lvl)


@dataclass(frozen=True)
class ItemRules:
    name: str
    slot: str
    weapon_type: str
    armor_bonus: int
    shield_bonus: int
    max_dex_bonus: Optional[int]
    dice_num: int
    dice_sides: int
    weapon_mult: float
    crit_range: int
    crit_mult: int
    enhancement: int
    dr_bypass: tuple[str, ...]
    min_level: int
    buffs: tuple[tuple[str, str, int], ...] = ()  # (stat, bonus_type, value)
    elemental_procs: tuple[tuple[str, int, int], ...] = ()  # (damage_type, dice_num, dice_sides)
    energy_resist: tuple[tuple[str, int], ...] = ()  # (element, amount)


_ELEMENTAL_PROC_PATTERNS: tuple[tuple[str, str, int], ...] = (
    (r"^fiery(?:\s+(\d+))?$", "fire", 6),
    (r"^flaming(?:\s+burst)?(?:\s+(\d+))?$", "fire", 6),
    (r"^icy(?:\s+burst)?(?:\s+(\d+))?$", "cold", 6),
    (r"^frost(?:\s+(\d+))?$", "cold", 6),
    (r"^chilling(?:\s+(\d+))?$", "cold", 6),
    (r"^shocking(?:\s+burst)?(?:\s+(\d+))?$", "electric", 6),
    (r"^electric(?:\s+(\d+))?$", "electric", 6),
    (r"^acid(?:\s+(\d+))?$", "acid", 6),
    (r"^corrosive(?:\s+(\d+))?$", "acid", 6),
    (r"^holy(?:\s+(\d+))?$", "good", 6),
    (r"^good(?:\s+(\d+))?$", "good", 6),
    (r"^undead\s*bane(?:\s+(\d+))?$", "bane", 10),
    (r"^bane(?:\s+(\d+))?$", "bane", 10),
    (r"^vampirism(?:\s+(\d+))?$", "vampirism", 3),
)

_ABILITY_MAP: dict[str, str] = {
    "strength": "str", "str": "str",
    "dexterity": "dex", "dex": "dex",
    "constitution": "con", "con": "con",
    "intelligence": "int", "int": "int",
    "wisdom": "wis", "wis": "wis",
    "charisma": "cha", "cha": "cha",
}

_SPELLPOWER_MAP: dict[str, str] = {
    "Potency": "spellpower",
    "SpellPower": "spellpower",
    "Combustion": "spellpower_fire",
    "Glaciation": "spellpower_cold",
    "Magnetism": "spellpower_electric",
    "Corrosion": "spellpower_acid",
    "Impulse": "spellpower_force",
    "Radiance": "spellpower_light",
    "Devotion": "spellpower_positive",
    "Nullification": "spellpower_negative",
}


def _parse_int_safe(raw: Any, default: int = 0) -> int:
    try:
        return int(float(raw))
    except (TypeError, ValueError):
        return default


def _parse_effect_entries(
    effects_raw: Any,
) -> tuple[list[tuple[str, str, int]], list[str]]:
    """Parse SQLite `Effect` entries (used by augments & enhancements) into `(stat, bonus_type, val)` + DR bypasses."""
    out: list[tuple[str, str, int]] = []
    bypasses: list[str] = []
    for eff in _as_list(effects_raw):
        if not isinstance(eff, dict):
            continue
        raw_types = _as_list(eff.get("Type"))
        bonus_kind = str(eff.get("Bonus") or eff.get("BonusType") or "enhancement").strip().lower()
        amt = _parse_int_safe(eff.get("Amount") if eff.get("Amount") is not None else eff.get("Value1"), 0)
        item_label = str(eff.get("Item") or eff.get("Description1") or "").strip()
        for t in raw_types:
            ts = str(t or "").strip()
            if ts == "AbilityBonus":
                ab = _ABILITY_MAP.get(item_label.lower())
                if ab:
                    out.append((ab, bonus_kind, amt))
                elif item_label.lower() == "all":
                    for a in ("str", "dex", "con", "int", "wis", "cha"):
                        out.append((a, bonus_kind, amt))
            elif ts in ("Hitpoints", "HitPoints", "FalseLife", "Vitality"):
                out.append(("hp", bonus_kind, amt))
            elif ts in ("SpellPoints", "WizardryNumber", "Power"):
                out.append(("sp", bonus_kind, amt))
            elif ts in ("PRR", "PhysicalSheltering"):
                out.append(("prr", bonus_kind, amt))
            elif ts in ("MRR", "MagicalSheltering"):
                out.append(("mrr", bonus_kind, amt))
            elif ts == "Sheltering":
                out.append(("prr", bonus_kind, amt))
                out.append(("mrr", bonus_kind, amt))
            elif ts in ("SaveBonus", "Resistance"):
                sl = item_label.lower()
                if sl in ("fortitude", "reflex", "will"):
                    out.append((sl, bonus_kind, amt))
                else:
                    out.append(("saves", bonus_kind, amt))
            elif ts == "SkillBonus":
                if item_label.lower() == "all":
                    out.append(("skills_all", bonus_kind, amt))
                elif item_label:
                    out.append((f"skill_{item_label.lower()}", bonus_kind, amt))
            elif ts == "Fortification":
                out.append(("fortification", bonus_kind, amt))
            elif ts in ("ACBonus", "ArmorBonus", "ArmorClass"):
                out.append(("ac", bonus_kind, amt))
            elif ts in ("DodgeBonus", "Dodge"):
                out.append(("ac", "dodge", amt))
                out.append(("dodge", "dodge", amt))
            elif ts in ("SpellPower", "Potency"):
                out.append(("spellpower", bonus_kind, amt))
            elif ts in _SPELLPOWER_MAP:
                out.append((_SPELLPOWER_MAP[ts], bonus_kind, amt))
            elif ts in ("SpellDC", "SpellFocusMastery", "SchoolFocusNumber"):
                out.append(("spell_dc", bonus_kind, amt))
            elif ts in ("Weapon_Attack", "Accuracy"):
                out.append(("attack", bonus_kind, amt))
            elif ts in ("Weapon_Damage", "Deadly"):
                out.append(("damage", bonus_kind, amt))
            elif ts == "Weapon_AttackAndDamage":
                out.append(("attack", bonus_kind, amt))
                out.append(("damage", bonus_kind, amt))
            elif ts == "DRBypass":
                val_str = str(eff.get("Value") or "").strip()
                if val_str:
                    bypasses.append(val_str)
    return out, bypasses


def _as_list(val: Any) -> list[Any]:
    if val is None:
        return []
    return val if isinstance(val, list) else [val]


def lookup_item_rules(name: str, db_path: Optional[Path] = None) -> Optional[ItemRules]:
    """Look up item combat/equipment rules from SQLite `game_entities` (`category='item'`)."""
    q = (name or "").strip().lower()
    if not q:
        return None
    items = _load_category("item", db_path)
    attrs = items.get(q)
    if attrs is None:
        for k, v in items.items():
            if q in k:
                attrs = v
                break
    if attrs is None:
        return None
    slot = str(attrs.get("EquipmentSlot") or "")
    weapon_type = str(attrs.get("Weapon") or "")
    base_dice = attrs.get("BaseDice") or {}
    if isinstance(base_dice, list):
        base_dice = base_dice[0] if base_dice else {}
    dice_num = int(base_dice.get("Number", 1) or 1)
    dice_sides = int(base_dice.get("Sides", 6) or 6)
    enh = 0
    armor_b = int(float(attrs.get("ArmorBonus", 0) or 0))
    shield_b = int(float(attrs.get("ShieldBonus", 0) or 0))
    max_dex_raw = attrs.get("MaximumDexBonus")
    max_dex = int(float(max_dex_raw)) if max_dex_raw is not None and str(max_dex_raw).lstrip("-").isdigit() else None
    buffs: list[tuple[str, str, int]] = []
    procs: list[tuple[str, int, int]] = []
    energy_res: list[tuple[str, int]] = []
    for b in _as_list(attrs.get("Buff")):
        if not isinstance(b, dict):
            continue
        btype_name = str(b.get("Type") or "").strip()
        bonus_kind = str(b.get("BonusType") or b.get("Bonus") or "enhancement").strip().lower()
        target_label = str(b.get("Item") or b.get("Description1") or "").strip()
        val = _parse_int_safe(b.get("Value1"), 0)
        if btype_name == "WeaponEnchantment":
            enh = max(enh, val)
        elif btype_name == "ArmorEnchantment":
            armor_b = armor_b + val if val > 0 else armor_b
        elif btype_name == "ShieldEnchantment":
            shield_b = shield_b + val if val > 0 else shield_b
        elif btype_name in ("ArmorBonus", "ArmorClass"):
            if bonus_kind == "natural":
                buffs.append(("natural", "natural", val))
            elif bonus_kind == "deflection":
                buffs.append(("deflection", "deflection", val))
            else:
                armor_b = max(armor_b, val)
        elif btype_name == "NaturalArmor":
            buffs.append(("natural", "natural", val))
        elif btype_name in ("Deflection", "Protection"):
            buffs.append(("deflection", "deflection", val))
        elif btype_name == "Dodge":
            buffs.append(("ac", "dodge", val))
            buffs.append(("dodge", "dodge", val))
        elif btype_name == "PhysicalSheltering":
            buffs.append(("prr", bonus_kind, val))
        elif btype_name == "MagicalSheltering":
            buffs.append(("mrr", bonus_kind, val))
        elif btype_name == "Sheltering":
            buffs.append(("prr", bonus_kind, val))
            buffs.append(("mrr", bonus_kind, val))
        elif btype_name == "Fortification":
            buffs.append(("fortification", bonus_kind, val))
        elif btype_name == "AbilityBonus":
            ab = _ABILITY_MAP.get(target_label.lower())
            if ab:
                buffs.append((ab, bonus_kind or "enhancement", val))
        elif btype_name in ("SaveBonus", "Resistance"):
            buffs.append(("saves", bonus_kind or "resistance", val))
        elif btype_name == "FortitudeSave":
            buffs.append(("fortitude", bonus_kind or "resistance", val))
        elif btype_name == "ReflexSave":
            buffs.append(("reflex", bonus_kind or "resistance", val))
        elif btype_name == "WillSave":
            buffs.append(("will", bonus_kind or "resistance", val))
        elif btype_name == "Accuracy":
            buffs.append(("attack", bonus_kind or "competence", val))
        elif btype_name == "Deadly":
            buffs.append(("damage", bonus_kind or "competence", val))
        elif btype_name == "Seeker":
            buffs.append(("crit_confirm", bonus_kind or "enhancement", val))
        elif btype_name in ("FalseLife", "Vitality"):
            buffs.append(("hp", bonus_kind or "enhancement", val))
        elif btype_name in ("WizardryNumber", "Power"):
            buffs.append(("sp", bonus_kind or "enhancement", val))
        elif btype_name in _SPELLPOWER_MAP:
            buffs.append((_SPELLPOWER_MAP[btype_name], bonus_kind or "equipment", val))
        elif btype_name in ("SpellFocusMastery", "SchoolFocusNumber"):
            buffs.append(("spell_dc", bonus_kind or "equipment", val))
        elif btype_name == "EnergyResistance":
            elem = target_label.lower()
            if elem and val > 0:
                energy_res.append((elem, val))
        else:
            bt_low = btype_name.lower()
            for pat, dtype, sides in _ELEMENTAL_PROC_PATTERNS:
                m = re.match(pat, bt_low)
                if m:
                    dice_n = int(m.group(1)) if m.group(1) else max(1, val or 1)
                    procs.append((dtype, dice_n, sides))
                    break

    return ItemRules(
        name=str(attrs.get("Name") or name),
        slot=slot,
        weapon_type=weapon_type,
        armor_bonus=armor_b,
        shield_bonus=shield_b,
        max_dex_bonus=max_dex,
        dice_num=dice_num,
        dice_sides=dice_sides,
        weapon_mult=float(attrs.get("WeaponDamage", 1.0) or 1.0),
        crit_range=int(attrs.get("CriticalThreatRange", 1) or 1),
        crit_mult=int(attrs.get("CriticalMultiplier", 2) or 2),
        enhancement=enh,
        dr_bypass=tuple(str(x) for x in _as_list(attrs.get("DRBypass"))),
        min_level=int(float(attrs.get("MinLevel", 1) or 1)),
        buffs=tuple(buffs),
        elemental_procs=tuple(procs),
        energy_resist=tuple(energy_res),
    )


# ---------------------------------------------------------------------------
# Augments, Patron Favor Tiers, Multiclassing & Past Lives
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class AugmentRules:
    name: str
    slot_type: str
    min_level: int
    bonuses: tuple[tuple[str, str, int], ...] = ()
    dr_bypass: tuple[str, ...] = ()
    description: str = ""


def lookup_augment_rules(query: str, db_path: Optional[Path] = None) -> Optional[AugmentRules]:
    """Look up an augment from SQLite `game_entities` (`category='augment'`, 2,206 rows)."""
    q = (query or "").strip().lower()
    if not q:
        return None
    augs = _load_category("augment", db_path)
    attrs = augs.get(q)
    if attrs is None:
        for k, v in augs.items():
            if q in k:
                attrs = v
                break
    if attrs is None:
        return None
    bonuses, bypasses = _parse_effect_entries(attrs.get("Effect"))
    return AugmentRules(
        name=str(attrs.get("Name") or query),
        slot_type=str(attrs.get("Type") or "Colorless"),
        min_level=_parse_int_safe(attrs.get("MinLevel"), 1),
        bonuses=tuple(bonuses),
        dr_bypass=tuple(bypasses),
        description=str(attrs.get("Description") or attrs.get("_desc") or ""),
    )


@dataclass(frozen=True)
class PatronInfo:
    name: str
    tiers: tuple[int, ...]
    reward_feat: str = ""


def load_patrons(db_path: Optional[Path] = None) -> dict[str, PatronInfo]:
    """Load all 22 DDO patrons & their favor thresholds from SQLite `game_entities`."""
    raw = _load_category("patron", db_path)
    out: dict[str, PatronInfo] = {}
    for attrs in raw.values():
        nm = str(attrs.get("Name") or "").strip()
        if not nm:
            continue
        t_str = str(attrs.get("FavorTiers") or "")
        tiers = tuple(int(p) for p in t_str.split() if p.isdigit())
        out[nm] = PatronInfo(name=nm, tiers=tiers, reward_feat=str(attrs.get("AssociatedFavorFeat") or ""))
    return out


_PATRON_TIER_BONUSES: dict[str, tuple[tuple[str, str, int], ...]] = {
    "The Coin Lords": (("skill_haggle", "favor", 2),),
    "House Kundarak": (("prr", "favor", 2),),
    "House Jorasco": (("hp", "favor", 10),),
    "House Phiarlan": (("reflex", "favor", 1), ("spellpower", "favor", 10)),
    "House Deneith": (("hp", "favor", 10), ("prr", "favor", 2)),
    "The Silver Flame": (("will", "favor", 1), ("mrr", "favor", 2)),
    "The Twelve": (("sp", "favor", 20), ("spellpower", "favor", 10)),
    "The Free Agents": (("saves", "favor", 1),),
    "Agents of Argonnessen": (("hp", "favor", 10), ("saves", "favor", 1)),
}

TOTAL_FAVOR_MILESTONES: tuple[int, ...] = (100, 400, 1000, 1750, 3200)


def patron_unlocked_tiers(
    patron_favor: dict[str, int], db_path: Optional[Path] = None
) -> list[tuple[str, int, int]]:
    """Return `(patron_name, tier_num, threshold)` for every unlocked patron tier."""
    patrons = load_patrons(db_path)
    unlocked: list[tuple[str, int, int]] = []
    for nm, val in (patron_favor or {}).items():
        info = patrons.get(nm)
        if info is None:
            for pk, pv in patrons.items():
                if pk.lower() == nm.lower():
                    info = pv
                    break
        if info is None:
            continue
        for idx, thresh in enumerate(info.tiers, 1):
            if int(val) >= thresh:
                unlocked.append((info.name, idx, thresh))
    return unlocked


def patron_favor_bonuses(
    patron_favor: dict[str, int], db_path: Optional[Path] = None
) -> dict[str, list[tuple[str, int]]]:
    """Aggregate passive stat bonuses unlocked by patron favor tiers and total favor milestones."""
    out: dict[str, list[tuple[str, int]]] = {}
    for pname, _tier, _thresh in patron_unlocked_tiers(patron_favor, db_path):
        for stat, btype, val in _PATRON_TIER_BONUSES.get(pname, (("hp", "favor", 5),)):
            out.setdefault(stat, []).append((btype, val))
    total = sum(int(v) for v in (patron_favor or {}).values())
    for ms in TOTAL_FAVOR_MILESTONES:
        if total >= ms:
            out.setdefault("hp", []).append(("untyped", 10))
            if ms >= 1000:
                out.setdefault("saves", []).append(("untyped", 1))
    return out


# ---------------------------------------------------------------------------
# Multiclassing & Reincarnation / Past Lives
# ---------------------------------------------------------------------------

_BASE_CLASSES: tuple[str, ...] = (
    "Alchemist", "Artificer", "Barbarian", "Bard", "Cleric", "Druid",
    "Favored Soul", "Fighter", "Monk", "Paladin", "Ranger", "Rogue",
    "Sorcerer", "Warlock", "Wizard",
)

VALID_CLASSES: dict[str, str] = {c.lower(): c for c in _BASE_CLASSES}
for _arch in _ARCHETYPE_TO_BASE:
    VALID_CLASSES[_arch.lower()] = _arch

_FULL_BAB_CLASSES: frozenset[str] = frozenset({"Barbarian", "Fighter", "Paladin", "Ranger"})
_HALF_BAB_CLASSES: frozenset[str] = frozenset({"Sorcerer", "Wizard"})

_CASTING_ABILITY: dict[str, str] = {
    "Wizard": "INT", "Artificer": "INT", "Alchemist": "INT",
    "Cleric": "WIS", "Druid": "WIS", "Favored Soul": "WIS", "Ranger": "WIS", "Monk": "WIS",
    "Sorcerer": "CHA", "Bard": "CHA", "Warlock": "CHA", "Paladin": "CHA",
}


def normalize_class_name(raw: str) -> Optional[str]:
    q = re.sub(r"\s+", " ", (raw or "").strip()).lower()
    if not q:
        return None
    if q in VALID_CLASSES:
        return VALID_CLASSES[q]
    for k, v in VALID_CLASSES.items():
        if q in k:
            return v
    return None


def multiclass_bab(class_levels: dict[str, int], total_level: int) -> int:
    """DDO / D&D 3.5e multiclass Base Attack Bonus across up to 3 heroic classes + Epic levels."""
    heroic_bab = 0
    for cls_name, lvl in (class_levels or {}).items():
        base = _ARCHETYPE_TO_BASE.get(cls_name, cls_name)
        lv = max(0, min(20, int(lvl)))
        if base in _FULL_BAB_CLASSES:
            heroic_bab += lv
        elif base in _HALF_BAB_CLASSES:
            heroic_bab += lv // 2
        else:
            heroic_bab += (lv * 3) // 4
    epic_bab = max(0, (max(1, int(total_level)) - 20 + 1) // 2)
    return heroic_bab + epic_bab


def multiclass_save_bonus(
    class_levels: dict[str, int], save: str, total_level: int, db_path: Optional[Path] = None
) -> int:
    """Single-class delegates directly to `class_save_bonus`; multiclass sums per-class saves."""
    active = [(c, int(l)) for c, l in (class_levels or {}).items() if int(l) > 0]
    if len(active) == 1:
        return class_save_bonus(active[0][0], save, total_level, db_path=db_path)
    if not active:
        return class_save_bonus("Fighter", save, total_level, db_path=db_path)
    total = sum(class_save_bonus(c, save, min(20, l), db_path=db_path) for c, l in active)
    epic_bonus = max(0, (max(1, int(total_level)) - 20) // 2)
    return total + epic_bonus


def multiclass_has_evasion(class_levels: dict[str, int]) -> bool:
    return any(class_has_evasion(c, int(l)) for c, l in (class_levels or {}).items())


def multiclass_divine_grace(class_levels: dict[str, int], cha_mod: int) -> int:
    return max((divine_grace_bonus(c, int(l), cha_mod) for c, l in (class_levels or {}).items()), default=0)


def multiclass_sneak_attack_dice(class_levels: dict[str, int]) -> int:
    dice = 0
    for c, l in (class_levels or {}).items():
        if c in ("Rogue", "Dark Hunter") and int(l) > 0:
            dice += sneak_attack_dice(c, int(l))
    return max(1, dice)


def multiclass_sp(
    class_levels: dict[str, int],
    abilities: dict[str, int],
    total_level: int,
    db_path: Optional[Path] = None,
) -> int:
    total = 0
    for c, l in (class_levels or {}).items():
        if int(l) <= 0:
            continue
        base = _ARCHETYPE_TO_BASE.get(c, c)
        ab_key = _CASTING_ABILITY.get(base, "INT")
        mod = (int(abilities.get(ab_key, 10)) - 10) // 2
        total += class_sp_for_level(c, min(20, int(l)), casting_ability_mod=mod, db_path=db_path)
    if total > 0 and total_level > 20:
        total += (total_level - 20) * 45
    return total


def format_class_split(class_levels: dict[str, int], fallback_class: str, total_level: int) -> str:
    active = [(c, int(l)) for c, l in (class_levels or {}).items() if int(l) > 0]
    if not active:
        return f"{fallback_class} {min(20, total_level)}" + (f" (+ Epic {total_level - 20})" if total_level > 20 else "")
    text = " / ".join(f"{c} {l}" for c, l in sorted(active, key=lambda x: -x[1]))
    if total_level > 20:
        text += f" (+ Epic {total_level - 20})"
    return text


PAST_LIFE_PERKS: dict[str, tuple[tuple[str, str, int], ...]] = {
    "barbarian": (("hp", "past_life", 10),),
    "fighter": (("attack", "past_life", 1),),
    "paladin": (("saves", "past_life", 1),),
    "rogue": (("fort_bypass", "past_life", 5),),
    "wizard": (("spell_dc", "past_life", 1),),
    "sorcerer": (("sp", "past_life", 20),),
    "cleric": (("will", "past_life", 1), ("spellpower_positive", "past_life", 10)),
    "ranger": (("damage", "past_life", 2),),
    "monk": (("damage", "past_life", 1),),
    "bard": (("saves", "past_life", 1),),
    "druid": (("hp", "past_life", 10),),
    "artificer": (("sp", "past_life", 15),),
    "alchemist": (("sp", "past_life", 15),),
    "warlock": (("mrr", "past_life", 3),),
    "favored soul": (("sp", "past_life", 20),),
    "epic_martial": (("prr", "past_life", 3),),
    "epic_arcane": (("sp", "past_life", 20), ("spellpower", "past_life", 10)),
    "epic_divine": (("hp", "past_life", 10), ("prr", "past_life", 3)),
    "epic_primal": (("hp", "past_life", 10),),
}


def compute_past_life_bonuses(past_lives: dict[str, int]) -> dict[str, list[tuple[str, int]]]:
    """Compute passive stat bonuses from Heroic & Epic Past Life stacks (max 3 stacks each)."""
    out: dict[str, list[tuple[str, int]]] = {}
    for key, stacks_raw in (past_lives or {}).items():
        stacks = max(0, min(3, int(stacks_raw)))
        if stacks <= 0:
            continue
        low = key.strip().lower()
        base = _ARCHETYPE_TO_BASE.get(key.strip(), "").lower()
        perks = PAST_LIFE_PERKS.get(low) or PAST_LIFE_PERKS.get(base) or (("hp", "past_life", 5),)
        for stat, _btype, val in perks:
            out.setdefault(stat, []).append(("untyped", val * stacks))
    return out


@dataclass(frozen=True)
class SpellRules:
    name: str
    school: str
    max_caster_level: int
    damage_type: str
    dice_num: int
    dice_sides: int
    flat_per_cl: int
    save_stat: str
    is_aoe: bool
    is_dot: bool
    is_heal: bool
    is_buff: bool
    is_cc: bool
    sr_applies: bool


_DOT_KEYWORDS = ("wall of fire", "acid rain", "niac's biting", "eladar's electric", "melf's acid arrow", "burning blood", "creeping doom")
_AOE_KEYWORDS = ("fireball", "burning hands", "acid blast", "cone of cold", "chain lightning", "lightning bolt",
                 "ice storm", "wall of fire", "blade barrier", "flame strike", "meteor swarm", "soundburst",
                 "web", "glitterdust", "color spray", "hypnotism", "fear", "mass ")
_HEAL_KEYWORDS = ("cure ", "heal", "reconstruct", "repair ", "panacea", "vigorous")
_BUFF_KEYWORDS = ("mage armor", "shield", "barkskin", "blur", "displacement", "haste", "heroism", "bless",
                  "aid", "divine favor", "bull's strength", "cat's grace", "bear's endurance", "fox's cunning",
                  "owl's wisdom", "eagle's splendor", "nightshield", "resist energy", "protection from",
                  "death ward", "freedom of movement", "stoneskin", "prayer", "greater heroism")
_CC_KEYWORDS = ("hold ", "command", "blindness", "ray of enfeeblement", "slow", "web", "soundburst", "hypnotism",
                "color spray", "glitterdust", "fear", "otto's", "symbol of", "flesh to stone", "dancing")


def lookup_spell_rules(name: str, db_path: Optional[Path] = None) -> Optional[SpellRules]:
    """Look up spell mechanics from SQLite `game_entities` (`category='spell'`)."""
    q = (name or "").strip().lower()
    if not q:
        return None
    spells = _load_category("spell", db_path)
    attrs = spells.get(q)
    if attrs is None:
        for k, v in spells.items():
            if q in k:
                attrs = v
                break
    if attrs is None:
        return None
    sname = str(attrs.get("Name") or name)
    low = sname.lower()
    desc = str(attrs.get("_desc") or "").lower()
    school = str(attrs.get("School") or "Universal")
    max_cl = int(float(attrs.get("MaxCasterLevel", 10) or 10))
    dmg_info = attrs.get("SpellDamage") or {}
    if isinstance(dmg_info, list):
        dmg_info = dmg_info[0] if dmg_info else {}
    dmg_type = str(dmg_info.get("Damage") or "").strip()
    sdice = dmg_info.get("SpellDice") or {}
    if isinstance(sdice, list):
        sdice = sdice[0] if sdice else {}
    bd = sdice.get("BonusDice") or sdice.get("Dice") or {}
    if isinstance(bd, list):
        bd = bd[0] if bd else {}
    dice_num = int(float(bd.get("Number", 0) or 0))
    dice_sides = int(float(bd.get("Sides", 0) or 0))
    flat_per_cl = int(float(bd.get("Bonus", 0) or 0))
    dc_info = attrs.get("SpellDC") or {}
    if isinstance(dc_info, list):
        dc_info = dc_info[0] if dc_info else {}
    save_stat = str(dc_info.get("DCVersus") or "").strip().lower()
    if not dmg_type:
        for dt in ("fire", "cold", "electric", "acid", "sonic", "force", "light", "negative", "positive", "poison"):
            if dt in low or dt in desc:
                dmg_type = dt.title()
                break
    is_dot = any(k in low for k in _DOT_KEYWORDS)
    is_aoe = any(k in low for k in _AOE_KEYWORDS) or "area of effect" in desc or "all enemies" in desc
    is_heal = any(k in low for k in _HEAL_KEYWORDS) and "harm" not in low
    is_buff = any(k in low for k in _BUFF_KEYWORDS)
    is_cc = any(k in low for k in _CC_KEYWORDS)
    sr_applies = "spell resistance: yes" in desc or (school.lower() in ("enchantment", "necromancy") and not is_buff and not is_heal)
    return SpellRules(
        name=sname,
        school=school,
        max_caster_level=max_cl,
        damage_type=dmg_type or "Force",
        dice_num=dice_num,
        dice_sides=dice_sides,
        flat_per_cl=flat_per_cl,
        save_stat=save_stat,
        is_aoe=is_aoe,
        is_dot=is_dot,
        is_heal=is_heal,
        is_buff=is_buff,
        is_cc=is_cc,
        sr_applies=sr_applies,
    )


@dataclass(frozen=True)
class QuestRules:
    name: str
    patron: str
    favor: int
    adventure_pack: str
    heroic_level: int


def lookup_quest_rules(name_or_slug: str, db_path: Optional[Path] = None) -> Optional[QuestRules]:
    """Look up patron, favor, and heroic level from SQLite `game_entities` (`category='quest'`)."""
    q = (name_or_slug or "").replace("_", " ").strip().lower()
    if not q:
        return None
    quests = _load_category("quest", db_path)
    attrs = quests.get(q)
    if attrs is None:
        # Handle apostrophes normalized to spaces (`heyton s rest` -> `heyton's rest`)
        norm_q = re.sub(r"[^a-z0-9]+", "", q)
        for k, v in quests.items():
            if re.sub(r"[^a-z0-9]+", "", k) == norm_q:
                attrs = v
                break
    if attrs is None:
        for k, v in quests.items():
            if q in k:
                attrs = v
                break
    if attrs is None:
        return None
    levels = attrs.get("Levels") or {}
    h_lvl = 1
    if isinstance(levels, dict):
        try:
            h_lvl = int(float(levels.get("Heroic", 1) or 1))
        except (TypeError, ValueError):
            h_lvl = 1
    elif isinstance(levels, (int, float, str)):
        try:
            h_lvl = int(float(levels))
        except (TypeError, ValueError):
            h_lvl = 1
    return QuestRules(
        name=str(attrs.get("Name") or name_or_slug),
        patron=str(attrs.get("Patron") or "The Coin Lords"),
        favor=max(1, int(float(attrs.get("Favor", 3) or 3))),
        adventure_pack=str(attrs.get("AdventurePack") or "Free to Play"),
        heroic_level=max(1, h_lvl),
    )


_FALLBACK_LOOT: tuple[dict[str, Any], ...] = (
    {"did": 0x7000B7F1, "name": "Ember Longsword", "price": 60, "slot": "weapon"},
    {"did": 0x7000B7E5, "name": "Ember Rapier", "price": 65, "slot": "weapon"},
    {"did": 0x7000B7F0, "name": "Ember Great Axe", "price": 75, "slot": "weapon"},
    {"did": 0x7000B7DE, "name": "Bracers of Assistance", "price": 80, "slot": "accessory"},
    {"did": 0x7000B7DB, "name": "Axe Bane", "price": 70, "slot": "shield"},
    {"did": 0x700033FA, "name": "Potion of Cure Light Wounds", "price": 25, "slot": "consumable"},
    {"did": 0x700033FB, "name": "Potion of Heroism", "price": 50, "slot": "consumable"},
)


def lookup_random_loot(
    level: int, count: int = 2, rng: Optional[random.Random] = None, db_path: Optional[Path] = None
) -> list[dict[str, Any]]:
    """Select `count` level-appropriate loot items from SQLite `game_entities` (with safe fallback)."""
    r = rng or random
    lvl = max(1, int(level))
    items = _load_category("item", db_path)
    candidates: list[dict[str, Any]] = []
    if items:
        lo = max(1, lvl - 2)
        hi = lvl + 2
        for attrs in items.values():
            try:
                ml = int(float(attrs.get("MinLevel", 1) or 1))
            except (TypeError, ValueError):
                continue
            if lo <= ml <= hi and attrs.get("Name"):
                nm = str(attrs["Name"])
                candidates.append({
                    "did": 0x7000B7DE,
                    "name": nm,
                    "price": max(20, ml * 35),
                    "min_level": ml,
                })
                if len(candidates) >= 120:
                    break
    if not candidates:
        candidates = [dict(x) for x in _FALLBACK_LOOT]
    chosen: list[dict[str, Any]] = []
    for _ in range(max(1, count)):
        pick = dict(r.choice(candidates))
        chosen.append(pick)
    return chosen


# ---------------------------------------------------------------------------
# D&D 3.5e / DDO Wiki Monster Traits
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class MonsterTraits:
    creature_type: str = "Humanoid"
    dr: int = 0
    dr_bypass: str = ""
    fortification: int = 0
    spell_resistance: int = 0
    immunities: tuple[str, ...] = ()
    vulnerabilities: tuple[str, ...] = ()
    is_caster: bool = False
    caster_spells: tuple[str, ...] = ()
    blood_frenzy: bool = False


def classify_monster_traits(name: str, level: int = 1) -> MonsterTraits:
    """Classify a monster's D&D 3.5e / DDO Wiki combat traits from its name and level."""
    low = (name or "").lower()
    lvl = max(1, int(level))
    if "skeleton" in low:
        return MonsterTraits(
            creature_type="Undead", dr=5, dr_bypass="Bludgeon", fortification=100,
            immunities=("cold", "poison", "disease", "critical"),
            vulnerabilities=("light", "positive"),
        )
    if "zombie" in low:
        return MonsterTraits(
            creature_type="Undead", dr=5, dr_bypass="Slash", fortification=100,
            immunities=("cold", "poison", "disease", "critical"),
            vulnerabilities=("fire", "light", "positive"),
        )
    if "wraith" in low or "spectre" in low or "ghost" in low or "wight" in low:
        return MonsterTraits(
            creature_type="Undead", dr=5, dr_bypass="Magic", fortification=100,
            immunities=("cold", "poison", "disease", "critical"),
            vulnerabilities=("light", "positive"),
            is_caster="necromancer" in low or "mage" in low,
        )
    if "golem" in low or "construct" in low or "warforged" in low:
        return MonsterTraits(
            creature_type="Construct", dr=10 if "golem" in low else 2, dr_bypass="Adamantine",
            fortification=100, spell_resistance=10 + lvl if "golem" in low else 0,
            immunities=("poison", "disease", "mind", "critical"),
            vulnerabilities=("electric",) if "iron" in low else (),
        )
    if "devil" in low or "demon" in low or "fiend" in low or "flenser" in low:
        return MonsterTraits(
            creature_type="Outsider", dr=5, dr_bypass="Good", fortification=25,
            spell_resistance=12 + lvl, immunities=("fire", "poison"),
            vulnerabilities=("cold",),
            is_caster=True, caster_spells=("Fireball", "Burning Hands"),
        )
    if "elemental" in low:
        if "fire" in low:
            return MonsterTraits("Elemental", 5, "Magic", 100, 0, ("fire", "poison"), ("cold",))
        if "ice" in low or "water" in low:
            return MonsterTraits("Elemental", 5, "Magic", 100, 0, ("cold", "poison"), ("fire",))
        return MonsterTraits("Elemental", 5, "Magic", 100, 0, ("poison",), ())
    if "mind flayer" in low or "beholder" in low:
        return MonsterTraits(
            creature_type="Aberration", dr=0, dr_bypass="", fortification=0,
            spell_resistance=14 + lvl, is_caster=True,
            caster_spells=("Mind Blast", "Lightning Bolt", "Hold Person"),
        )
    if "sahuagin" in low:
        is_caster = any(w in low for w in ("priestess", "shaman", "adept", "mage", "caster"))
        return MonsterTraits(
            creature_type="Humanoid", dr=0, dr_bypass="", fortification=0,
            is_caster=is_caster,
            caster_spells=("Inflict Light Wounds", "Acid Splash") if is_caster else (),
            blood_frenzy=True,
        )
    if any(w in low for w in ("spider", "beetle", "scorpion", "rat", "vermin")):
        return MonsterTraits(creature_type="Vermin", immunities=("mind",))
    if any(w in low for w in ("shaman", "acolyte", "wizard", "sorcerer", "cleric", "priest", "mage", "cultist", "witch", "warlock")):
        return MonsterTraits(
            creature_type="Humanoid", is_caster=True,
            caster_spells=("Burning Hands", "Ray of Frost", "Magic Missile"),
        )
    return MonsterTraits(creature_type="Humanoid")

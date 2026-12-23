"""Skill checks on objects (Disable Device on a trap's control panel, Open Lock, ...), from the game data.

An interactive object's template names the action used on it (`Usage@Usable.m_didAction`). When
that action is a skill action (`Skill_Total_Name`, e.g. the control panel's 0x7000019D
"Disabling device...", 2 s, key ability INT, not usable untrained), using the object plays the
progress bar and then rolls the check: d20 + ranks + key ability modifier against the object's DC
(`Spell_SaveDC`, 18 on the Grotto's control panel and blade traps). A natural 1 or a result 5 or
more below the DC (`m_nCriticalFailure` -5) is a critical failure.

Skill ranks aren't tracked per character yet: trained classes get level + 3 (the heroic maximum).
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Any, Optional

ABILITY_KEYS = {1: "STR", 2: "CON", 3: "DEX", 4: "INT", 5: "WIS", 6: "CHA"}  # ability enum 0x23000009

# Classes with each skill as a class skill (trained). Keyed by the skill's `Skill_Total_Name`.
TRAINED: dict[str, tuple[str, ...]] = {
    "Skill_DisableDevice": ("Rogue", "Artificer", "Dark Hunter"),
    "Skill_OpenLock": ("Rogue", "Artificer", "Dark Hunter"),
    "Skill_Search": ("Rogue", "Artificer", "Ranger", "Dark Hunter", "Wizard", "Alchemist"),
    "Skill_Spot": ("Rogue", "Ranger", "Dark Hunter", "Monk", "Druid", "Artificer", "Cleric"),
    "Skill_Hide": ("Rogue", "Ranger", "Dark Hunter", "Monk", "Bard", "Druid"),
    "Skill_MoveSilently": ("Rogue", "Ranger", "Dark Hunter", "Monk", "Bard", "Druid"),
    "Skill_Tumble": ("Rogue", "Monk", "Bard", "Barbarian", "Acrobat"),
    "Skill_Haggle": ("Rogue", "Bard", "Artificer", "Sorcerer", "Warlock"),
    "Skill_Balance": ("Rogue", "Monk", "Bard", "Barbarian"),
    "Skill_Concentration": ("Wizard", "Sorcerer", "Cleric", "Favored Soul", "Druid", "Bard", "Monk", "Paladin", "Alchemist", "Warlock", "Artificer"),
    "Skill_Jump": ("Fighter", "Barbarian", "Ranger", "Rogue", "Monk", "Paladin", "Dark Hunter"),
    "Skill_Swim": ("Fighter", "Barbarian", "Ranger", "Rogue", "Monk", "Druid", "Dark Hunter"),
    "Skill_UseMagicDevice": ("Rogue", "Bard", "Artificer", "Warlock"),
}

# Full DDO skill catalog: internal name -> (display label, key ability, usable untrained).
ALL_SKILLS: dict[str, tuple[str, str, bool]] = {
    "Skill_DisableDevice": ("Disable Device", "INT", False),
    "Skill_OpenLock": ("Open Lock", "DEX", False),
    "Skill_Search": ("Search", "INT", True),
    "Skill_Spot": ("Spot", "WIS", True),
    "Skill_Hide": ("Hide", "DEX", True),
    "Skill_MoveSilently": ("Move Silently", "DEX", True),
    "Skill_Tumble": ("Tumble", "DEX", False),
    "Skill_Haggle": ("Haggle", "CHA", True),
    "Skill_Balance": ("Balance", "DEX", True),
    "Skill_Concentration": ("Concentration", "CON", True),
    "Skill_Jump": ("Jump", "STR", True),
    "Skill_Swim": ("Swim", "STR", True),
    "Skill_UseMagicDevice": ("Use Magic Device", "CHA", False),
}


@dataclass(frozen=True)
class SkillUse:
    action: int
    skill: str  # e.g. Skill_DisableDevice
    ability: str
    untrained_ok: bool
    dc: int
    critical_failure: int
    hold: float


def _props(did: int) -> dict[str, Any]:
    from .templates import template_properties

    return (template_properties(did) or {}) if did >> 24 == 0x70 else {}


def _did(v: Any) -> int:
    try:
        return int(v, 16) if isinstance(v, str) else int(v or 0)
    except (TypeError, ValueError):
        return 0


def skill_use_for(object_did: int) -> Optional[SkillUse]:
    obj = _props(object_did)
    action = _did(obj.get("Usage@Usable.m_didAction"))
    act = _props(action) if action else {}
    skill = act.get("Skill_Total_Name")
    if not isinstance(skill, str):
        return None
    return SkillUse(
        action=action,
        skill=skill,
        ability=ABILITY_KEYS.get(int(act.get("Skill_KeyAbility") or 0), "INT"),
        untrained_ok=bool(act.get("Skill_CanUseUntrained")),
        dc=int(obj.get("Spell_SaveDC") or 15),
        critical_failure=int(act.get("Skill@Skill.m_nCriticalFailure") or -5),
        hold=float(act.get("Action@Action.m_fHoldDuration") or 0.0),
    )


def skill_bonus(skill: str, class_name: str, level: int, ability_score: int) -> Optional[int]:
    """Ranks + ability modifier, or None when the class isn't trained and the skill needs training."""
    trained = class_name in TRAINED.get(skill, ())
    ranks = (level + 3) if trained else 0
    return ranks + (ability_score - 10) // 2 if trained else None


def roll_check(use: SkillUse, bonus: Optional[int], rng: Optional[random.Random] = None) -> tuple[str, int]:
    """('success' | 'failure' | 'critical' | 'untrained', total)."""
    if bonus is None and not use.untrained_ok:
        return "untrained", 0
    r = rng or random
    d20 = r.randint(1, 20)
    total = d20 + (bonus or 0)
    if d20 == 1 or total <= use.dc + use.critical_failure:
        return "critical", total
    return ("success" if total >= use.dc else "failure"), total


SKILL_LABELS = {k: v[0] for k, v in ALL_SKILLS.items()}


def normalize_skill_key(name: str) -> Optional[str]:
    low = (name or "").strip().lower().replace("_", " ").replace("-", " ")
    for key, (label, _ab, _untrained) in ALL_SKILLS.items():
        if low in (key.lower(), label.lower(), key.lower().replace("skill_", "")):
            return key
    for key, (label, _ab, _untrained) in ALL_SKILLS.items():
        if low and low in label.lower():
            return key
    return None


def compute_skill_bonus(
    skill: str,
    class_name: str,
    level: int,
    ability_score: int,
    *,
    custom_ranks: Optional[dict[str, int]] = None,
    bonus: int = 0,
) -> Optional[int]:
    """Compute total skill modifier using custom trained ranks or class-skill heroic cap."""
    meta = ALL_SKILLS.get(skill)
    untrained_ok = meta[2] if meta else True
    trained = class_name in TRAINED.get(skill, ())
    ranks = (
        int(custom_ranks[skill])
        if custom_ranks is not None and skill in custom_ranks
        else ((level + 3) if trained else 0)
    )
    if ranks <= 0 and not untrained_ok:
        return None
    ab_mod = (int(ability_score) - 10) // 2
    return ranks + ab_mod + int(bonus)


def tumble_fall_damage(
    fall_height_m: float, tumble_bonus: int, rng: Optional[random.Random] = None
) -> tuple[int, int]:
    """D&D 3.5e / DDO falling damage reduced by Tumble.

    Returns `(damage, dice_rolled)`. Falls <= 6m deal no damage.
    Each 3m beyond 6m deals 1d6; Tumble reduces dice by `max(0, tumble_bonus) // 5`.
    """
    if fall_height_m <= 6.0:
        return 0, 0
    r = rng or random
    raw_dice = max(1, int((fall_height_m - 3.0) // 3.0))
    dice_after_tumble = max(0, raw_dice - max(0, int(tumble_bonus)) // 5)
    if dice_after_tumble == 0:
        return 0, 0
    dmg = sum(r.randint(1, 6) for _ in range(dice_after_tumble))
    return dmg, dice_after_tumble


def haggle_buy_price(base_price: int, haggle_bonus: int) -> int:
    """Apply DDO Haggle discount curve to vendor buy price."""
    if base_price <= 1:
        return max(0, int(base_price))
    h = max(0, int(haggle_bonus))
    factor = 400.0 / (400.0 + h)
    return max(1, int(round(base_price * factor)))


def haggle_sell_price(base_value: int, haggle_bonus: int) -> int:
    """Apply DDO Haggle sell-value curve (`(100 + haggle) / 400`, capped at 75% of base value)."""
    if base_value <= 0:
        return 0
    h = max(0, int(haggle_bonus))
    factor = min(0.75, (100.0 + h) / 400.0)
    return max(1, int(round(base_value * factor)))

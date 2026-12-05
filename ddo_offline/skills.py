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


SKILL_LABELS = {"Skill_DisableDevice": "Disable Device", "Skill_OpenLock": "Open Lock", "Skill_Search": "Search"}

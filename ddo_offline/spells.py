"""Spells from the game's own data (client_gamelogic.dat).

A spell is a master template (`Action@Action.m_siName`, `m_bIsHarmful`, `Spell_MaxCasterLevel`,
`Effect_OnSpellEffects`) plus one entry per class (`Spell_Master`, `Spell_Class`, `Spell_Level`).
Each effect carries a `DamageEquation`: base dice + `Equation_BaseBonus`, plus `Equation_LevelBonus`
for every `Equation_LevelInterval` caster levels. Healing spells use the same equation on a
non-harmful spell (Cure Light Wounds: 1d6 + 2, +1 per caster level, caster level capped at 5).
Spell point cost comes from the class's spell cost table (`ClassDesc_SpellCostTable` -> a
`SpellSlotTable_List`, one cost per spell level).

Effects also hold target rules (which effect hits monsters and which hits players); the first
effect with a damage equation is used here.
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Optional


@dataclass(frozen=True)
class SpellInfo:
    did: int
    name: str
    level: int
    harmful: bool
    sp_cost: int
    dice: str
    base_bonus: int
    level_bonus: int
    level_interval: int
    max_caster_level: int
    missiles: tuple[int, ...] = ()  # missiles by caster level (Spell_MaxMissiles_Equation), if any

    def roll(self, caster_level: int, rng: Optional[random.Random] = None) -> int:
        r = rng or random
        cl = max(1, min(caster_level, self.max_caster_level or caster_level))
        count = self.missiles[min(cl, len(self.missiles)) - 1] if self.missiles else 1
        total = 0
        for _ in range(max(1, count)):
            total += roll_dice(self.dice, r) + self.base_bonus
            if self.level_interval > 0:
                total += self.level_bonus * (cl // self.level_interval)
        return max(0, total)


def roll_dice(expr: str, rng: random.Random) -> int:
    """'1d2+3' / '2d6' / '5' -> a roll."""
    total = 0
    for sign, term in re.findall(r"([+-]?)\s*(\d+d\d+|\d+)", str(expr or "")):
        if "d" in term:
            n, s = (int(x) for x in term.split("d"))
            v = sum(rng.randint(1, max(1, s)) for _ in range(min(n, 100)))
        else:
            v = int(term)
        total += -v if sign == "-" else v
    return total


def _props(did: int) -> Optional[dict[str, Any]]:
    from .templates import template_properties

    return template_properties(did) if did >> 24 == 0x70 else None


def _did(value: Any) -> int:
    try:
        return int(value, 16) if isinstance(value, str) else int(value or 0)
    except (TypeError, ValueError):
        return 0


def _name(props: dict) -> str:
    from .enhancements import _name_of

    return _name_of(props)


@lru_cache(maxsize=64)
def spell_costs(class_did: int) -> tuple[int, ...]:
    cls = _props(class_did) or {}
    table = _props(_did(cls.get("ClassDesc_SpellCostTable"))) or {}
    rows = table.get("SpellSlotTable_List") or []
    if rows and isinstance(rows[0], list):
        return tuple(int(x) for x in rows[0])
    return ()


@lru_cache(maxsize=2048)
def spell_info(ability_did: int, class_did: int = 0) -> Optional[SpellInfo]:
    """The spell a cast request names (a class entry or the master spell), if it is one."""
    props = _props(ability_did)
    if not props:
        return None
    level = int(props.get("Spell_Level") or 0)
    master_did = _did(props.get("Spell_Master")) or ability_did
    master = _props(master_did) if master_did != ability_did else props
    if not master or not any(k.startswith("Spell_") for k in master):
        return None
    if not level:
        for entry_did in master.get("Spell_Array") or []:
            entry = _props(_did(entry_did)) or {}
            if not class_did or _did(entry.get("Spell_Class")) == class_did:
                level = int(entry.get("Spell_Level") or 0)
                if level:
                    break
    eq: dict = {}
    for eff in master.get("Effect_OnSpellEffects") or []:
        ep = _props(_did(eff.get("Effect") if isinstance(eff, dict) else eff)) or {}
        if isinstance(ep.get("DamageEquation"), dict):
            eq = ep["DamageEquation"]
            break
    missiles: tuple[int, ...] = ()
    meq = master.get("Spell_MaxMissiles_Equation")
    if isinstance(meq, dict):
        prog = _props(_did(meq.get("Equation_Progression"))) or {}
        try:
            missiles = tuple(int(e.get("Progression_Level_Value")) for e in prog.get("Progression_Array") or [])
        except (TypeError, ValueError):
            missiles = ()
    costs = spell_costs(class_did) if class_did else ()
    sp_cost = costs[level - 1] if costs and 1 <= level <= len(costs) else 5 * max(1, level)
    return SpellInfo(
        did=ability_did,
        name=_name(master) or f"spell 0x{ability_did:08X}",
        level=level,
        harmful=bool(master.get("Action@Action.m_bIsHarmful")),
        sp_cost=sp_cost,
        dice=str(eq.get("Equation_BaseValue") or ""),
        base_bonus=int(eq.get("Equation_BaseBonus") or 0),
        level_bonus=int(eq.get("Equation_LevelBonus") or 0),
        level_interval=int(eq.get("Equation_LevelInterval") or 0),
        max_caster_level=int(master.get("Spell_MaxCasterLevel") or 0),
        missiles=missiles,
    )

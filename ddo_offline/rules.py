"""Character and combat rules as the DDO client computes them.

Read from the client's compiled script library (see docs/GAMELOGIC.md, "Pseudo-code"); the
function offsets in the comments are into WLIB 0x56000000 of build 8200.0054.6064.4007. Only the
arithmetic is reproduced here; the inputs (bonuses from feats, items and effects) come from
whatever the server tracks.

Weapon numbers come from each weapon's own template (0x79 record): `Combat_CriticalHitRange`
(how many d20 faces threaten), `Combat_CriticalHitMod` (multiplier), `DamageValue` (dice) and
`Combat_WeaponType`.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Optional


def ddo_round(x: float) -> int:
    """The client's math.round (native 0x530018): half away from zero, then truncate."""
    return int(x + 0.5) if x > 0 else int(x - 0.5)


# ------------------------------------------------------------------ armour class (@58dfc)

def armour_bonus(innate: int, armour: int = 0, second_item: int = 0, enhancement: int = 0,
                 innate_adjustment: float = 0.0, item_adjustment: float = 0.0,
                 wearing: bool = True) -> int:
    """Armour part of AC (@5f170): innate armour and worn armour don't stack, the higher counts.

    The adjustments are `Effect_*_Armor_Bonus_Adjustment` (0.1 = +10%). `wearing` is the check at
    @b6a10; when it fails only the innate bonus applies.
    """
    inn = ddo_round(innate * (1.0 + innate_adjustment))
    if not wearing:
        return inn
    worn = ddo_round((armour + second_item + enhancement) * (1.0 + item_adjustment))
    return max(worn, inn)


def shield_bonus(innate: int, item: int = 0, adjustment: float = 0.0, wearing: bool = True) -> int:
    """Shield part of AC (@5f250): max(item, innate shield) times `Effect_Shield_Bonus_Adjustment`."""
    best = max(item, innate) if wearing else innate
    return ddo_round(best * (1.0 + adjustment))


def capped_dex_bonus(dex_mod: int, armour_max_dex: Optional[int] = None,
                     wearing: bool = True) -> int:
    """Dexterity to AC (@5f380): capped by the armour's max Dex bonus while armour is worn."""
    if dex_mod > 0 and wearing and armour_max_dex is not None:
        return min(dex_mod, armour_max_dex)
    return dex_mod


def armour_class(armour: int = 0, shield: int = 0, natural: int = 0, deflection: int = 0,
                 dodge: int = 0, misc: int = 0, dex: int = 0, blocking: int = 0,
                 insight: int = 0, ki: int = 0, wisdom_or_other: int = 0, conditions: int = 0,
                 other: int = 0, adjustment: float = 0.0) -> int:
    """Total AC (@58dfc): 10 + every bonus, times (1 + `Effect_Armor_Class_Adjustment`).

    `blocking` (Combat_BlockingArmorBonus + item) only counts while blocking. Conditions
    (blinded, stunned, cowering ...) add their `Condition_ArmorClassBonus`, usually negative.
    """
    total = (10 + blocking + armour + shield + natural + deflection + dodge + misc + insight
             + ki + dex + wisdom_or_other + other + conditions)
    return ddo_round(total * (1.0 + adjustment))


# ------------------------------------------------------------------ blocking (@5efc0)

def blocking_damage_reduction(bab: int, style: str, base: int = 0, item: int = 0,
                              feat_bonus: int = 0, other: int = 0, reduced: bool = False) -> int:
    """Damage reduction while blocking.

    style "shield": BAB/2 + 2 (half when `reduced`); "two_weapon": BAB/3 + 2 (a quarter when
    `reduced`); anything else: BAB/5 + 1. `base` is Combat_BlockingDamageReduction, `item` the
    weapons' blocking DR, `feat_bonus` the style's feat bonus. `reduced` is a check on the
    attack (method 0x31 on it) whose meaning isn't known yet.
    """
    scale = 1.0
    if style == "shield":
        part = bab // 2 + 2
        scale = 0.5 if reduced else 1.0
    elif style == "two_weapon":
        part = bab // 3 + 2
        scale = 0.25 if reduced else 1.0
    else:
        part = bab // 5 + 1
        feat_bonus = 0
    return int((base + item + part + feat_bonus + other) * scale)


def resistance_multiplier(rating: float) -> float:
    """Share of damage that gets through a physical or magical resistance rating (PRR / MRR).

    Positive ratings follow 100 / (100 + rating): 100 PRR halves physical damage. A negative rating
    increases damage linearly: -20 takes 1.2x."""
    rating = float(rating)
    if not math.isfinite(rating):
        raise ValueError("resistance rating must be finite")
    return (100.0 - rating) / 100.0 if rating < 0 else 100.0 / (100.0 + rating)


def mitigate(amount: int, rating: float) -> int:
    """`amount` after a PRR/MRR rating; a hit that does damage always does at least 1."""
    amount = int(amount)
    if amount <= 0 or not rating:
        return max(0, amount)
    return max(1, math.floor(amount * resistance_multiplier(rating)))


# ------------------------------------------------------------------ hit points / spell points

def max_hit_points(base: int, base_bonus: int = 0, feat: int = 0, effect: int = 0,
                   con_bonus: int = 0, reaper: int = 0, fate: int = 0, level: int = 1,
                   scalar: float = 1.0, effect_scalar: float = 1.0, use_effect_scalar: bool = False,
                   extra_scalar: float = 1.0) -> int:
    """Maximum HP (@12c574).

    Sum of base, base bonus, feats, effects, Constitution and reaper bonus, plus fate-point HP
    from level 20; then the scalars; never below 1 or below the character level.
    """
    total = base + base_bonus + feat + effect + con_bonus + (fate if level >= 20 else 0) + reaper
    total = int(total * scalar)
    if use_effect_scalar:
        total = int(total * effect_scalar)
    total = max(1, int(total * extra_scalar))
    return max(level, total)


def max_spell_points(base: int, feat: int = 0, other: int = 0, ability_bonus: int = 0,
                     reaper: int = 0, fate: int = 0, level: int = 1, scalar: float = 1.0,
                     effect_scalar: float = 1.0, use_effect_scalar: bool = False) -> int:
    """Maximum SP (@12d368): base + feats + other + ability + fate (level 20+) + reaper, scaled."""
    total = base + feat + other + ability_bonus + (fate if level >= 20 else 0) + reaper
    total = int(total * scalar)
    if use_effect_scalar:
        total = int(total * effect_scalar)
    return total


# ------------------------------------------------------------------ attacks

ATTACK_MELEE, ATTACK_MISSILE, ATTACK_LAUNCHED, ATTACK_THROWN = 64, 16, 256, 4


def attack_bonus_for_kind(flags: int, melee: int = 0, missile: int = 0, launched: int = 0,
                          thrown: int = 0) -> int:
    """Kind-specific attack bonus (@55e98): melee, or missile plus launched / thrown."""
    if flags & ATTACK_MELEE:
        return melee
    if flags & ATTACK_MISSILE:
        if flags & ATTACK_LAUNCHED:
            return missile + launched
        if flags & ATTACK_THROWN:
            return missile + thrown
        return missile
    return 0


def critical_threat_range(base_range: int, range_bonus: int = 0, weapon_width: int = 1,
                          improved_critical: int = 0) -> int:
    """Number of d20 faces that threaten (@595e0).

    When a range bonus (Keen) or Improved Critical applies (value above 1), the weapon's base
    threat width is added once more: a 3-face weapon (18-20) becomes 6 faces (15-20).
    """
    if range_bonus > 1 or improved_critical > 1:
        return base_range + weapon_width
    return base_range


def threat_minimum(threat_range: int) -> int:
    """Lowest d20 roll that threatens a critical for a range of `threat_range` faces."""
    return max(2, 21 - max(1, threat_range))


# Combat_WeaponType values that attack at range (bows, crossbows, thrown weapons).
RANGED_WEAPON_TYPES = frozenset({3, 4, 8, 9, 12, 16, 17, 18, 19, 24, 39, 43, 51, 55})
THROWN_WEAPON_TYPES = frozenset({9, 12, 39, 43, 51, 55})


@dataclass
class WeaponStats:
    weapon_type: int
    threat_range: int      # d20 faces that threaten (Combat_CriticalHitRange)
    crit_multiplier: int   # Combat_CriticalHitMod
    dice: str              # DamageValue, e.g. "1d8"
    ranged: bool
    thrown: bool

    @property
    def threat_min(self) -> int:
        return threat_minimum(self.threat_range)

    @property
    def damage_max(self) -> int:
        return dice_max(self.dice)


_DICE = re.compile(r"^\s*(\d+)\s*[dD]\s*(\d+)\s*(?:([+-])\s*(\d+))?\s*$")


def dice_max(expr: str) -> int:
    m = _DICE.match(str(expr or ""))
    if not m:
        return 0
    n, sides = int(m.group(1)), int(m.group(2))
    bonus = int(m.group(4) or 0) * (-1 if m.group(3) == "-" else 1)
    return n * sides + bonus


def roll_dice(expr: str, rng) -> int:
    m = _DICE.match(str(expr or ""))
    if not m:
        return 0
    n, sides = int(m.group(1)), int(m.group(2))
    bonus = int(m.group(4) or 0) * (-1 if m.group(3) == "-" else 1)
    return sum(rng.randint(1, sides) for _ in range(n)) + bonus


def weapon_stats(props: dict[str, Any]) -> Optional[WeaponStats]:
    """Weapon numbers from a weapon template's properties, or None if it isn't a weapon."""
    if "Combat_WeaponType" not in props or "DamageValue" not in props:
        return None
    wtype = int(props.get("Combat_WeaponType") or 0)
    return WeaponStats(
        weapon_type=wtype,
        threat_range=int(props.get("Combat_CriticalHitRange") or 1),
        crit_multiplier=int(props.get("Combat_CriticalHitMod") or 2),
        dice=str(props.get("DamageValue") or ""),
        ranged=wtype in RANGED_WEAPON_TYPES,
        thrown=wtype in THROWN_WEAPON_TYPES,
    )


# ------------------------------------------------------------------ saving throws (@104bfc)

ABILITIES = {1: "STR", 2: "CON", 3: "DEX", 4: "INT", 5: "WIS", 6: "CHA"}  # enum 0x23000009


def ability_modifier(score: int) -> int:
    """@161cc: score / 2 - 5 (integer division toward zero, as the VM's `div`)."""
    return int(score / 2) - 5


def save_ability(save: str, scores: dict[str, int], swaps: tuple[str, ...] = ()) -> str:
    """Which ability a save uses: the default, or a swap feat's ability when that one is higher.

    Fortitude uses CON (a feat swaps in INT); Reflex uses DEX (feats swap in INT, and the Faith
    Strength domain tier 2 STR); Will uses WIS (feats swap in CHA or INT). `swaps` lists the
    abilities the character's feats allow for this save, in the client's checking order.
    """
    default = {"fortitude": "CON", "reflex": "DEX", "will": "WIS"}[save]
    best = default
    for ability in swaps:
        if scores.get(ability, 0) > scores.get(best, 0):
            best = ability
    return best


def saving_throw(base: int, ability_mod: int, feat: int = 0, effect: int = 0,
                 negative_levels: int = 0) -> int:
    """Save total as the character sheet adds it up: base + ability + feat + effect - negative levels."""
    return base + ability_mod + feat + effect - negative_levels

"""How monsters notice you, move, keep their distance and roll their attacks.

`world_combat.LiveZoneCombatState` owns the monsters; this module holds the parts of their
behaviour that don't need the session: pure functions over positions, rolls and template
properties, so they can be tested on their own.

* **Noticing.** A hostile monster that can see you within `AGGRO_RADIUS` (half that while you
  sneak) joins the fight on its own, and nearby friends of a monster that just joined come with it
  (`ASSIST_RADIUS`). Line of sight uses the dungeon's own walls when they are loaded.
* **Steering.** A monster tries the straight line to its goal first, then headings turned
  35/70/105 degrees to either side, keeping to the side that worked last time so it follows a wall
  instead of dithering. Candidates that would stand on top of another monster score worse, so a
  pack spreads around you instead of stacking on one spot.
* **Roles.** A template with a spell list (`AI_SpellSelection_SpellList`) is a caster, one with a
  missile (`AI_Combat_NPC_m_PrimaryMissileDID`) is ranged, anything else fights in melee. Ranged
  monsters and casters keep between `RANGED_MIN` and `RANGED_MAX` metres from you.
* **Attacks.** Every entry of `Combat_InnateAttack_Array` with a `DamageValue` is an attack the
  monster may pick. Damage lands at the swing's hit frame (`HIT_FRAME_SEC` after it starts), so
  stepping out of reach in time makes it miss; missiles land after their flight time.
* **Hit chance.** The classic d20 roll against AC, or (a server setting) the percentage formula
  of the current game, `(attack + 10.5) / (2 * AC)`, kept between 5% and 95%.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional

AGGRO_RADIUS = 10.0          # metres at which an idle hostile monster notices you
STEALTH_AGGRO_RADIUS = 5.0   # ...while you are sneaking
AGGRO_MAX_DZ = 4.0           # a monster a floor above or below doesn't notice you
ASSIST_RADIUS = 6.0          # friends this close to a monster that joins the fight join too
RANGED_MIN = 8.0             # ranged monsters back away when you are closer than this
RANGED_PREFERRED = 9.0
RANGED_MAX = 10.0            # ...and close in when you are farther than this
RANGED_ATTACK_RANGE = 25.0   # farthest a ranged monster or caster attacks from
STEER_ANGLES = (35.0, 70.0, 105.0)
SEPARATION_RADIUS = 1.3      # monsters closer than this to each other are crowding
SEPARATION_HARD = 0.6        # ...and closer than this are on top of each other
HIT_FRAME_SEC = 0.5          # a melee swing's damage lands this long after it starts
HIT_FRAME_SLACK = 1.0        # extra metres of reach allowed when the blow lands
PROJECTILE_SPEED = 30.0      # metres per second (arrows, bolts, magic missiles)
MONSTER_SPELL_COOLDOWN = 6.0
HEAL_BELOW = 0.75            # casters heal friends under this fraction of their hit points
HEAL_RANGE = 20.0

ENERGY_KINDS = ("fire", "cold", "acid", "electric", "sonic")
_ENERGY_WORDS = {
    "fire": ("fire", "flame", "burning", "scorch", "inferno", "incinerat"),
    "cold": ("cold", "frost", "ice ", "icy", "freez", "chill"),
    "acid": ("acid", "corrosive"),
    "electric": ("lightning", "shock", "electric", "spark"),
    "sonic": ("sonic", "sound", "shout", "thunder"),
}
_ENERGY_PROPERTY = {
    "fire": "Fire_DamageResistance",
    "cold": "Cold_DamageResistance",
    "acid": "Acid_DamageResistance",
    "electric": "Electric_DamageResistance",
    "sonic": "Sonic_DamageResistance",
}


# ------------------------------------------------------------------ hit chance & resistances


def modern_hit_chance(attack_bonus: int, armor_class: int) -> float:
    """Chance to hit with the current game's formula, rounded to 5% steps and kept in 5%..95%."""
    ac = max(1, int(armor_class))
    raw = (int(attack_bonus) + 10.5) / (2.0 * ac)
    stepped = math.floor(raw * 20.0 + 0.5) / 20.0
    return min(0.95, max(0.05, stepped))


def attack_roll(attack_bonus: int, armor_class: int, rng, modern: bool = False) -> tuple[bool, int, str]:
    """(hit, d20, text for the combat log). `modern` uses `modern_hit_chance` instead of d20 vs AC.

    The d20 is rolled either way so a natural 20 can still threaten a critical hit."""
    d20 = rng.randint(1, 20)
    if not modern:
        total = d20 + attack_bonus
        hit = d20 == 20 or (d20 != 1 and total >= armor_class)
        return hit, d20, f"Roll {d20}+{attack_bonus}={total} vs AC {armor_class}"
    chance = modern_hit_chance(attack_bonus, armor_class)
    pct = rng.randint(1, 100)
    hit = pct <= round(chance * 100)
    return hit, d20, f"{round(chance * 100)}% to hit vs AC {armor_class}, rolled {pct}"


def spell_resistance_check(caster_level: int, spell_resistance: int, rng) -> tuple[bool, int]:
    """(resisted, d20): d20 + caster level must reach the target's spell resistance."""
    if spell_resistance <= 0:
        return False, 0
    roll = rng.randint(1, 20)
    return roll + max(1, int(caster_level)) < spell_resistance, roll


def energy_of(spell_name: str) -> Optional[str]:
    """The energy a spell deals, guessed from its name ("Burning Hands" -> fire); None if physical
    or unknown."""
    low = f" {(spell_name or '').lower()} "
    for kind, words in _ENERGY_WORDS.items():
        if any(w in low for w in words):
            return kind
    return None


# ------------------------------------------------------------------ steering


def separation_penalty(x: float, y: float, others: Iterable[tuple[float, float]]) -> float:
    """How much standing at (x, y) crowds the other monsters (0 when nobody is close)."""
    penalty = 0.0
    for ox, oy in others:
        d = math.hypot(x - ox, y - oy)
        if d < SEPARATION_HARD:
            penalty += 100.0 + (SEPARATION_HARD - d)
        elif d < SEPARATION_RADIUS:
            penalty += (SEPARATION_RADIUS - d) / (SEPARATION_RADIUS - SEPARATION_HARD)
    return penalty


def steer(
    x: float,
    y: float,
    tx: float,
    ty: float,
    travel: float,
    blocked: Callable[[float, float, float, float], bool],
    others: Iterable[tuple[float, float]] = (),
    side: int = 1,
) -> Optional[tuple[float, float, int]]:
    """Where to go next on the way from (x, y) to (tx, ty), at most `travel` metres away.

    Returns (new x, new y, side turned to: -1, 0 or 1), or None when every heading is blocked.
    `blocked(x0, y0, x1, y1)` says whether a straight move goes through a wall."""
    dx, dy = tx - x, ty - y
    dist = math.hypot(dx, dy)
    if dist < 1e-6 or travel <= 0.0:
        return x, y, 0
    travel = min(travel, dist)
    ux, uy = dx / dist, dy / dist
    others = list(others)
    side = 1 if side >= 0 else -1
    best: Optional[tuple[float, float, float, int]] = None
    candidates = [(0.0, 0)]
    for angle in STEER_ANGLES:
        candidates.append((angle * side, side))
        candidates.append((-angle * side, -side))
    for angle, turn in candidates:
        rad = math.radians(angle)
        cx = ux * math.cos(rad) - uy * math.sin(rad)
        cy = ux * math.sin(rad) + uy * math.cos(rad)
        nx, ny = x + cx * travel, y + cy * travel
        if blocked(x, y, nx, ny):
            continue
        # Prefer straight, then gentle turns; crowding costs about as much as a 70 degree turn.
        score = abs(angle) / 70.0 + separation_penalty(nx, ny, others)
        if best is None or score < best[0]:
            best = (score, nx, ny, turn)
        if angle == 0.0 and score < 0.05:
            break  # the straight line is clear and uncrowded
    if best is None:
        return None
    return best[1], best[2], best[3]


def keepaway_goal(x: float, y: float, px: float, py: float) -> Optional[tuple[float, float]]:
    """Where a ranged monster at (x, y) wants to stand with the player at (px, py): a point at the
    preferred distance when it is too close or too far, None when it is already in its band."""
    dx, dy = x - px, y - py
    dist = math.hypot(dx, dy)
    if RANGED_MIN <= dist <= RANGED_MAX:
        return None
    if dist < 1e-6:
        dx, dy, dist = 1.0, 0.0, 1.0
    return px + dx / dist * RANGED_PREFERRED, py + dy / dist * RANGED_PREFERRED


# ------------------------------------------------------------------ template kit


@dataclass(frozen=True)
class MonsterKit:
    """What a monster template says it can do, beyond its hit points and armour."""

    role: str = "melee"  # melee | ranged | caster
    attacks: tuple[str, ...] = ()  # damage dice of each innate attack
    spells: tuple[int, ...] = ()  # spell DIDs from its AI spell list
    missile_did: int = 0
    spell_resistance: int = 0
    energy_resist: dict[str, int] = field(default_factory=dict)
    prr: int = 0  # physical resistance rating
    mrr: int = 0  # magical resistance rating


def _did_values(value: Any) -> list[int]:
    """Every 0x70 template DID inside a property value (ints, hex strings, lists, dicts)."""
    out: list[int] = []
    if isinstance(value, bool) or value is None:
        return out
    if isinstance(value, int):
        if (value >> 24) == 0x70:
            out.append(value)
    elif isinstance(value, str):
        try:
            v = int(value, 16) if value.lower().startswith("0x") or len(value) == 8 else int(value)
        except ValueError:
            return out
        if (v >> 24) == 0x70:
            out.append(v)
    elif isinstance(value, dict):
        for item in value.values():
            out.extend(_did_values(item))
    elif isinstance(value, (list, tuple)):
        for item in value:
            out.extend(_did_values(item))
    return out


def _int(value: Any) -> int:
    try:
        if isinstance(value, str):
            return int(value, 0)
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _rating(props: dict[str, Any], word: str) -> int:
    for key, value in props.items():
        if word in key:
            return max(0, _int(value))
    return 0


def kit_from_template(props: dict[str, Any]) -> MonsterKit:
    """Read a creature template's attacks, spells, missile and resistances."""
    attacks = tuple(
        str(a["DamageValue"])
        for a in (props.get("Combat_InnateAttack_Array") or [])
        if isinstance(a, dict) and a.get("DamageValue")
    )
    seen: set[int] = set()
    spells = tuple(d for d in _did_values(props.get("AI_SpellSelection_SpellList")) if not (d in seen or seen.add(d)))
    missile = _int(props.get("AI_Combat_NPC_m_PrimaryMissileDID"))
    role = "caster" if spells else ("ranged" if missile else "melee")
    resist = {kind: _int(props.get(name)) for kind, name in _ENERGY_PROPERTY.items() if _int(props.get(name)) > 0}
    return MonsterKit(
        role=role,
        attacks=attacks,
        spells=spells,
        missile_did=missile,
        spell_resistance=max(0, _int(props.get("Spell_Resistance"))),
        energy_resist=resist,
        prr=_rating(props, "PhysicalResistanceRating"),
        mrr=_rating(props, "MagicalResistanceRating"),
    )

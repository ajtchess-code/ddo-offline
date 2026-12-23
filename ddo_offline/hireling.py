"""Hireling Companion AI for DDO Offline.

Provides an authentic roster of iconic DDO Cleric, Favored Soul, and Barbarian
hirelings that can be summoned via `!hire [name|level]` and act autonomously
inside `LiveZoneCombatState.tick()` — healing injured players (without Reaper
self-heal penalties) and fighting engaged enemies alongside you.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Any, Optional


@dataclass(frozen=True)
class HirelingSpec:
    name: str
    class_name: str
    role: str  # "healer" | "melee"
    level: int
    max_hp: int
    max_sp: int
    attack_bonus: int
    damage_max: int
    heal_amount: int


HIRE_ROSTER: tuple[HirelingSpec, ...] = (
    HirelingSpec("Byron Scoutsword", "Barbarian", "melee", 1, 45, 0, 5, 12, 0),
    HirelingSpec("Elieri Thistledown", "Cleric", "healer", 3, 55, 180, 4, 8, 28),
    HirelingSpec("Frenzy", "Barbarian", "melee", 5, 95, 0, 10, 20, 0),
    HirelingSpec("Tempys Lorben", "Cleric", "healer", 8, 120, 420, 9, 14, 65),
    HirelingSpec("Wyoh", "Cleric", "healer", 12, 180, 720, 14, 18, 120),
    HirelingSpec("Albus", "Favored Soul", "healer", 16, 260, 1100, 18, 24, 210),
    HirelingSpec("Bym", "Cleric", "healer", 20, 340, 1600, 22, 30, 320),
)


@dataclass
class ActiveHireling:
    name: str
    class_name: str
    role: str
    level: int
    hp: int
    max_hp: int
    sp: int
    max_sp: int
    attack_bonus: int
    damage_max: int
    heal_amount: int
    stance: str = "active"  # "active" | "defensive" | "passive"
    next_action_ts: float = 0.0


def summon_hireling(query_or_level: str = "") -> ActiveHireling:
    """Select the best-matching hireling by name, role (`healer`/`melee`), or target level."""
    q = (query_or_level or "").strip().lower()
    spec: Optional[HirelingSpec] = None
    if q.isdigit():
        lvl = int(q)
        spec = min(HIRE_ROSTER, key=lambda h: abs(h.level - lvl))
    elif q in ("healer", "cleric", "heal"):
        spec = HIRE_ROSTER[1]
    elif q in ("melee", "tank", "barbarian", "fighter"):
        spec = HIRE_ROSTER[0]
    elif q:
        for h in HIRE_ROSTER:
            if q in h.name.lower() or q in h.class_name.lower():
                spec = h
                break
    if spec is None:
        spec = HIRE_ROSTER[1]  # Default: Elieri Thistledown (iconic free Gold Seal Cleric)
    return ActiveHireling(
        name=spec.name,
        class_name=spec.class_name,
        role=spec.role,
        level=spec.level,
        hp=spec.max_hp,
        max_hp=spec.max_hp,
        sp=spec.max_sp,
        max_sp=spec.max_sp,
        attack_bonus=spec.attack_bonus,
        damage_max=spec.damage_max,
        heal_amount=spec.heal_amount,
    )


def tick_hireling(
    combat_st: Any,
    hireling: ActiveHireling,
    now: float,
    rng: random.Random,
) -> list[bytes]:
    """Run one autonomous companion tick: heal injured player or strike engaged foes."""
    from .world_combat import (
        PROP_HIT_POINTS,
        PROP_HIT_POINTS_SHARED,
        build_entity_prop_sub_object,
        build_self_prop_sub_object,
        build_server_chat_sub_object,
        encode_signed_int32_wire,
    )

    if hireling.stance == "passive" or now < hireling.next_action_ts:
        return []
    subs: list[bytes] = []

    # Priority 1: Healer casts Cure/Heal on player below 65% HP (no Reaper self-heal penalty!)
    if (
        hireling.role == "healer"
        and hireling.sp >= 10
        and combat_st.hp > 0
        and combat_st.hp < int(combat_st.max_hp * 0.65)
    ):
        hireling.next_action_ts = now + 3.0
        hireling.sp = max(0, hireling.sp - 10)
        healed = min(combat_st.max_hp - combat_st.hp, hireling.heal_amount + rng.randint(1, 8))
        combat_st.hp += healed
        subs.append(build_self_prop_sub_object(combat_st.next_sub_seq(), PROP_HIT_POINTS, encode_signed_int32_wire(combat_st.hp)))
        subs.append(
            build_server_chat_sub_object(
                combat_st.next_chat_seq(),
                combat_st.next_msg_seq(),
                f"[Hireling] {hireling.name} heals you for +{healed} HP! (HP {combat_st.hp}/{combat_st.max_hp}, SP {hireling.sp}/{hireling.max_sp})",
            )
        )
        return subs

    # Priority 2: Assist against any engaged living monster when stance is active
    if hireling.stance == "active":
        target = next((m for m in combat_st.monsters.values() if m.alive and m.engaged), None)
        if target is not None:
            hireling.next_action_ts = now + 2.2
            roll = rng.randint(1, 20)
            if roll == 20 or (roll != 1 and roll + hireling.attack_bonus >= target.ac):
                dmg = max(1, rng.randint(1, max(1, hireling.damage_max)))
                target.hp = max(0, target.hp - dmg)
                subs.append(
                    build_entity_prop_sub_object(
                        combat_st.next_entity_seq(target.iid),
                        target.iid,
                        PROP_HIT_POINTS_SHARED,
                        encode_signed_int32_wire(target.hp),
                    )
                )
                subs.append(
                    build_server_chat_sub_object(
                        combat_st.next_chat_seq(),
                        combat_st.next_msg_seq(),
                        f"[Hireling] {hireling.name} strikes {target.name} for {dmg} damage! (HP {target.hp}/{target.max_hp})",
                    )
                )
                if target.hp <= 0:
                    subs.extend(combat_st._finish_monster_kill(target))
            else:
                subs.append(
                    build_server_chat_sub_object(
                        combat_st.next_chat_seq(),
                        combat_st.next_msg_seq(),
                        f"[Hireling] {hireling.name} swings at {target.name} and misses.",
                    )
                )
    return subs

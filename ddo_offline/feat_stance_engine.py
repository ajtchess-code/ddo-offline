"""Real Mechanics Engine for DDO's 370 Feats & 30 Combat Stances.

Loads `category='feat'` (370 rows) and `category='stance'` (30 rows) from
`data/ddo_offline.db` (`game_entities`), enforces BAB/ability/level/feat prerequisites,
computes typed passive bonuses (including TotalLevel-scaled `Toughness` and `Mental Toughness`),
and supplies combat modifiers (`Improved Critical`, `Overwhelming Critical`, TWF, THF,
`Insightful Reflexes`, `Force of Personality`).
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from .config import default_db_path
from .live_rules import _ABILITY_MAP, _as_list, _parse_effect_entries, _parse_int_safe


@dataclass(frozen=True)
class FeatSpec:
    name: str
    description: str
    groups: tuple[str, ...] = ()
    req_bab: int = 0
    req_abilities: tuple[tuple[str, int], ...] = ()
    req_feats: tuple[str, ...] = ()
    req_level: int = 0
    effects: tuple[tuple[str, str, int], ...] = ()
    level_hp_scaling: bool = False
    level_sp_scaling: bool = False
    crit_range_mult: int = 1
    twf_offhand_bonus: int = 0
    thf_glancing_mult: float = 0.0
    max_times: int = 1


@dataclass(frozen=True)
class StanceSpec:
    name: str
    description: str
    group: str = "Combat"
    auto_controlled: bool = False
    effects: tuple[tuple[str, str, int], ...] = ()


# Curated active DDO combat stances with exact authentic stat trade-offs.
CURATED_STANCES: dict[str, StanceSpec] = {
    "combat expertise": StanceSpec(
        name="Combat Expertise",
        description="-5 Attack Bonus, +4 AC & +5 PRR",
        group="Combat",
        effects=(("attack", "stance", -5), ("ac", "dodge", 4), ("prr", "stance", 5)),
    ),
    "rage": StanceSpec(
        name="Barbarian Rage",
        description="+4 STR, +4 CON, +2 Will Save, -2 AC",
        group="Combat",
        effects=(("str", "rage", 4), ("con", "rage", 4), ("will", "morale", 2), ("ac", "untyped", -2)),
    ),
    "defensive stance": StanceSpec(
        name="Defensive Stance",
        description="+6 PRR, +6 MRR, +25 HP, +3 All Saves",
        group="Combat",
        effects=(("prr", "stance", 6), ("mrr", "stance", 6), ("hp", "stance", 25), ("saves", "stance", 3)),
    ),
    "archer's focus": StanceSpec(
        name="Archer's Focus",
        description="+4 Ranged Damage & +2 Attack",
        group="Combat",
        effects=(("damage", "stance", 4), ("attack", "stance", 2)),
    ),
    "resilience": StanceSpec(
        name="Resilience",
        description="+4 All Saving Throws",
        group="Combat",
        effects=(("saves", "stance", 4),),
    ),
    "power attack": StanceSpec(
        name="Power Attack",
        description="-5 Attack, +5 Damage (+10 with 2H)",
        group="Combat",
        effects=(("attack", "stance", -5), ("damage", "stance", 5)),
    ),
    "precision": StanceSpec(
        name="Precision",
        description="+2 Attack & +25% Fortification Bypass",
        group="Combat",
        effects=(("attack", "stance", 2), ("fort_bypass", "stance", 25)),
    ),
}

_FEATS_CACHE: dict[str, dict[str, FeatSpec]] = {}
_STANCES_CACHE: dict[str, dict[str, StanceSpec]] = {}


def _extra_feat_effects(name: str) -> tuple[list[tuple[str, str, int]], int, int, float, bool, bool]:
    """Return `(extra_effects, crit_range_mult, twf_bonus, thf_mult, hp_scale, sp_scale)` for iconic feats."""
    low = (name or "").lower()
    effs: list[tuple[str, str, int]] = []
    crit_mult = 1
    twf_bonus = 0
    thf_mult = 0.0
    hp_scale = False
    sp_scale = False
    if low == "toughness":
        hp_scale = True
    elif low == "mental toughness":
        sp_scale = True
    elif low == "epic toughness":
        effs.append(("hp", "feat", 50))
    elif low == "dodge":
        effs.append(("ac", "dodge", 3))
        effs.append(("dodge", "dodge", 3))
    elif low == "mobility":
        effs.append(("ac", "dodge", 2))
    elif low.startswith("improved critical"):
        crit_mult = 2
    elif low.startswith("weapon focus"):
        effs.append(("attack", "feat", 1))
    elif low.startswith("greater weapon focus"):
        effs.append(("attack", "feat", 1))
    elif low.startswith("weapon specialization"):
        effs.append(("damage", "feat", 2))
    elif low.startswith("greater weapon specialization"):
        effs.append(("damage", "feat", 2))
    elif low.startswith("spell focus"):
        effs.append(("spell_dc", "feat", 1))
    elif low.startswith("greater spell focus"):
        effs.append(("spell_dc", "feat", 1))
    elif low == "greater two weapon fighting":
        twf_bonus = 3
    elif low == "improved two weapon fighting":
        twf_bonus = 2
    elif low == "two weapon fighting":
        twf_bonus = 1
    elif low == "greater two handed fighting":
        thf_mult = 0.60
        effs.append(("damage", "feat", 4))
    elif low == "improved two handed fighting":
        thf_mult = 0.50
        effs.append(("damage", "feat", 2))
    elif low == "two handed fighting":
        thf_mult = 0.40
        effs.append(("damage", "feat", 1))
    elif low == "iron will":
        effs.append(("will", "feat", 2))
    elif low == "great fortitude":
        effs.append(("fortitude", "feat", 2))
    elif low == "lightning reflexes":
        effs.append(("reflex", "feat", 2))
    return effs, crit_mult, twf_bonus, thf_mult, hp_scale, sp_scale


def load_feats(db_path: Optional[Path] = None) -> dict[str, FeatSpec]:
    """Load all 370 feats from SQLite `game_entities` (`category='feat'`)."""
    path = Path(db_path) if db_path is not None else default_db_path()
    key = str(path.resolve()) if path.exists() else ""
    if key in _FEATS_CACHE:
        return _FEATS_CACHE[key]
    out: dict[str, FeatSpec] = {}
    if path.exists():
        try:
            conn = sqlite3.connect(str(path))
            try:
                for raw_name, desc, attrs_json in conn.execute(
                    "SELECT name, description, attributes_json FROM game_entities WHERE category = 'feat'"
                ):
                    nm = str(raw_name or "").strip()
                    if not nm or nm.lower() == "no selection":
                        continue
                    try:
                        attrs: dict[str, Any] = json.loads(attrs_json or "{}")
                    except ValueError:
                        attrs = {}
                    groups = tuple(str(g) for g in _as_list(attrs.get("Group")) if g)
                    req_bab = 0
                    req_lvl = 0
                    req_abs: list[tuple[str, int]] = []
                    req_feats: list[str] = []
                    r_block = attrs.get("Requirements") or {}
                    if isinstance(r_block, dict):
                        for r in _as_list(r_block.get("Requirement")):
                            if not isinstance(r, dict):
                                continue
                            rt = str(r.get("Type") or "")
                            if rt == "BAB":
                                req_bab = max(req_bab, _parse_int_safe(r.get("Value"), 0))
                            elif rt in ("Level", "MinLevel"):
                                req_lvl = max(req_lvl, _parse_int_safe(r.get("Value"), 0))
                            elif rt == "Ability":
                                ab = _ABILITY_MAP.get(str(r.get("Item") or "").strip().lower())
                                if ab:
                                    req_abs.append((ab, _parse_int_safe(r.get("Value"), 0)))
                            elif rt == "Feat" and r.get("Item"):
                                req_feats.append(str(r["Item"]).strip())
                    parsed_effs, _byp = _parse_effect_entries(attrs.get("Effect"))
                    # Skip TotalLevel raw string Amount so Toughness uses our clean level scaling.
                    if nm.lower() == "toughness":
                        parsed_effs = []
                    extra, crit_m, twf_b, thf_m, hp_sc, sp_sc = _extra_feat_effects(nm)
                    merged = parsed_effs if parsed_effs else extra
                    out[nm.lower()] = FeatSpec(
                        name=nm,
                        description=str(attrs.get("Description") or desc or "").strip(),
                        groups=groups,
                        req_bab=req_bab,
                        req_abilities=tuple(req_abs),
                        req_feats=tuple(req_feats),
                        req_level=req_lvl,
                        effects=tuple(merged),
                        level_hp_scaling=hp_sc,
                        level_sp_scaling=sp_sc,
                        crit_range_mult=crit_m,
                        twf_offhand_bonus=twf_b,
                        thf_glancing_mult=thf_m,
                        max_times=max(1, _parse_int_safe(attrs.get("MaxTimesAcquire"), 1)),
                    )
            finally:
                conn.close()
        except sqlite3.Error:
            pass
    _FEATS_CACHE[key] = out
    return out


def find_feat(query: str, db_path: Optional[Path] = None) -> Optional[FeatSpec]:
    q = (query or "").strip().lower()
    if not q:
        return None
    feats = load_feats(db_path)
    if q in feats:
        return feats[q]
    for k, v in feats.items():
        if q in k:
            return v
    return None


def validate_feat_prereqs(
    feat: FeatSpec,
    *,
    level: int,
    bab: int,
    abilities: dict[str, int],
    owned_feats: list[str],
) -> tuple[bool, str]:
    owned_low = {f.lower() for f in (owned_feats or [])}
    if feat.max_times <= 1 and feat.name.lower() in owned_low:
        return False, f"Already trained {feat.name}."
    if feat.req_level and level < feat.req_level:
        return False, f"{feat.name} requires Level {feat.req_level} (you are {level})."
    if feat.req_bab and bab < feat.req_bab:
        return False, f"{feat.name} requires BAB {feat.req_bab} (you have {bab})."
    for ab, need in feat.req_abilities:
        have = int(abilities.get(ab.upper(), 10))
        if have < need:
            return False, f"{feat.name} requires {ab.upper()} {need} (you have {have})."
    for rf in feat.req_feats:
        if rf.lower() not in owned_low:
            return False, f"{feat.name} requires prerequisite feat '{rf}'."
    return True, "OK"


def compute_feat_bonuses(
    trained_feats: list[str], level: int, db_path: Optional[Path] = None
) -> dict[str, list[tuple[str, int]]]:
    if not trained_feats:
        return {}
    lvl = max(1, int(level))
    out: dict[str, list[tuple[str, int]]] = {}
    for raw in trained_feats:
        spec = find_feat(raw, db_path)
        if spec is None:
            continue
        if spec.level_hp_scaling:
            out.setdefault("hp", []).append(("untyped", 3 + max(0, lvl - 1)))
        if spec.level_sp_scaling:
            out.setdefault("sp", []).append(("untyped", 10 + 5 * max(0, lvl - 1)))
        for stat, btype, val in spec.effects:
            if val:
                out.setdefault(stat, []).append((btype, val))
    return out


def feat_combat_modifiers(trained_feats: list[str]) -> dict[str, Any]:
    """Compute combat rules flags from trained feats."""
    lows = {(f or "").strip().lower() for f in (trained_feats or [])}
    crit_double = any(f.startswith("improved critical") for f in lows)
    overwhelming = "overwhelming critical" in lows
    twf_tier = 3 if "greater two weapon fighting" in lows else (2 if "improved two weapon fighting" in lows else (1 if "two weapon fighting" in lows else 0))
    thf_mult = 0.60 if "greater two handed fighting" in lows else (0.50 if "improved two handed fighting" in lows else (0.40 if "two handed fighting" in lows else 0.0))
    return {
        "crit_double": crit_double,
        "overwhelming_crit": overwhelming,
        "twf_tier": twf_tier,
        "thf_glancing_mult": thf_mult,
        "insightful_reflexes": "insightful reflexes" in lows,
        "force_of_personality": "force of personality" in lows,
    }


def load_stances(db_path: Optional[Path] = None) -> dict[str, StanceSpec]:
    """Load all 30 stances from SQLite `game_entities` merged with curated active combat stances."""
    path = Path(db_path) if db_path is not None else default_db_path()
    key = str(path.resolve()) if path.exists() else ""
    if key in _STANCES_CACHE:
        return _STANCES_CACHE[key]
    out: dict[str, StanceSpec] = dict(CURATED_STANCES)
    if path.exists():
        try:
            conn = sqlite3.connect(str(path))
            try:
                for raw_name, desc, attrs_json in conn.execute(
                    "SELECT name, description, attributes_json FROM game_entities WHERE category = 'stance'"
                ):
                    nm = str(raw_name or "").strip()
                    if not nm or nm.lower() in out:
                        continue
                    try:
                        attrs: dict[str, Any] = json.loads(attrs_json or "{}")
                    except ValueError:
                        attrs = {}
                    effs, _byp = _parse_effect_entries(attrs.get("Effect"))
                    out[nm.lower()] = StanceSpec(
                        name=nm,
                        description=str(attrs.get("Description") or desc or "").strip(),
                        group=str(attrs.get("Group") or "Auto"),
                        auto_controlled="AutoControlled" in attrs,
                        effects=tuple(effs),
                    )
            finally:
                conn.close()
        except sqlite3.Error:
            pass
    _STANCES_CACHE[key] = out
    return out


def find_stance(query: str, db_path: Optional[Path] = None) -> Optional[StanceSpec]:
    q = (query or "").strip().lower()
    if not q:
        return None
    stances = load_stances(db_path)
    if q in stances:
        return stances[q]
    for k, v in stances.items():
        if q in k:
            return v
    return None


def compute_stance_bonuses(
    active_stances: set[str], db_path: Optional[Path] = None
) -> dict[str, list[tuple[str, int]]]:
    if not active_stances:
        return {}
    out: dict[str, list[tuple[str, int]]] = {}
    for nm in active_stances:
        spec = find_stance(nm, db_path)
        if spec is None:
            continue
        for stat, btype, val in spec.effects:
            if val:
                out.setdefault(stat, []).append((btype, val))
    return out

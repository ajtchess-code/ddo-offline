"""Full Class Spellbooks & Shrine Swapping Engine for DDO Offline.

Loads authentic per-class spell lists, casting statistics, and Level 1-20 spell-slot
tables directly from SQLite `game_entities` (`category='class'` and `category='spell'`).
Supports D&D 3.5e / DDO casting-stat minimums (10 + spell level), auto-granted spells
(negative `Level` values such as Cleric Cure spells or Artificer Repair spells),
Rest Shrine / tavern preparation swapping, and scroll scribing for Wizards, Artificers,
and Alchemists.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "ddo_offline.db"

_STAT_KEY_MAP: dict[str, str] = {
    "intelligence": "INT",
    "int": "INT",
    "wisdom": "WIS",
    "wis": "WIS",
    "charisma": "CHA",
    "cha": "CHA",
}

_PREPARED_CASTERS: frozenset[str] = frozenset({
    "wizard",
    "cleric",
    "druid",
    "paladin",
    "ranger",
    "artificer",
    "alchemist",
    "blight caster",
    "dark apostate",
    "dark hunter",
    "sacred fist",
})

_SCRIBING_CASTERS: frozenset[str] = frozenset({
    "wizard",
    "artificer",
    "alchemist",
})


@dataclass(frozen=True)
class ClassSpellEntry:
    name: str
    spell_level: int
    sp_cost: int
    max_caster_level: int
    auto_granted: bool = False
    school: str = ""
    description: str = ""


@dataclass(frozen=True)
class ClassSpellbookSchema:
    class_name: str
    casting_stat: str  # "INT", "WIS", or "CHA"
    slots_by_level: tuple[tuple[int, ...], ...]  # index 0 = class level 1, values = slots for spell levels 1..N
    spells: tuple[ClassSpellEntry, ...]


def _resolve_db_path(db_path: Optional[Path]) -> Path:
    return Path(db_path) if db_path is not None else DEFAULT_DB_PATH


def _parse_int(value: Any, default: int = 0) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


def is_prepared_caster(class_name: str) -> bool:
    """True for classes that prepare/swap spells at Rest Shrines or taverns."""
    low = (class_name or "").strip().lower()
    if low in _PREPARED_CASTERS:
        return True
    try:
        from .live_rules import _ARCHETYPE_BASE

        base = _ARCHETYPE_BASE.get(class_name, "")
        return base.lower() in _PREPARED_CASTERS
    except Exception:
        return False


def is_scribing_caster(class_name: str) -> bool:
    """True for classes that scribe scrolls into their spellbook (Wizard/Artificer/Alchemist)."""
    low = (class_name or "").strip().lower()
    if low in _SCRIBING_CASTERS:
        return True
    try:
        from .live_rules import _ARCHETYPE_BASE

        base = _ARCHETYPE_BASE.get(class_name, "")
        return base.lower() in _SCRIBING_CASTERS
    except Exception:
        return False


@lru_cache(maxsize=4)
def _load_spell_details(db_str: str) -> dict[str, dict[str, Any]]:
    path = Path(db_str)
    if not path.exists():
        return {}
    out: dict[str, dict[str, Any]] = {}
    con = sqlite3.connect(str(path))
    try:
        rows = con.execute(
            "SELECT name, description, attributes_json FROM game_entities WHERE category='spell'"
        ).fetchall()
    finally:
        con.close()
    for name, desc, raw in rows:
        try:
            attrs = json.loads(raw) if raw else {}
        except Exception:
            attrs = {}
        out[str(name).lower()] = {
            "school": str(attrs.get("School") or ""),
            "description": str(attrs.get("Description") or desc or ""),
            "max_caster_level": _parse_int(attrs.get("MaxCasterLevel"), 0),
        }
    return out


@lru_cache(maxsize=4)
def _load_all_class_spellbooks(db_str: str) -> dict[str, ClassSpellbookSchema]:
    path = Path(db_str)
    if not path.exists():
        return {}
    spell_details = _load_spell_details(db_str)
    out: dict[str, ClassSpellbookSchema] = {}
    con = sqlite3.connect(str(path))
    try:
        rows = con.execute(
            "SELECT name, attributes_json FROM game_entities WHERE category='class'"
        ).fetchall()
    finally:
        con.close()

    for name, raw in rows:
        try:
            data = json.loads(raw) if raw else {}
        except Exception:
            continue
        raw_spells = data.get("ClassSpell") or []
        if not raw_spells:
            continue
        raw_stat = str(data.get("CastingStat") or "").strip().lower()
        casting_stat = _STAT_KEY_MAP.get(raw_stat, "INT")

        slots_list: list[tuple[int, ...]] = []
        for lvl in range(1, 21):
            row_str = str(data.get(f"Level{lvl}") or "").strip()
            vals = tuple(_parse_int(tok, 0) for tok in row_str.split() if tok.strip()) if row_str else ()
            slots_list.append(vals)

        entries: list[ClassSpellEntry] = []
        seen: set[str] = set()
        for sp in raw_spells:
            if not isinstance(sp, dict):
                continue
            sp_name = str(sp.get("Name") or "").strip()
            if not sp_name or sp_name.lower() in seen:
                continue
            raw_lvl = _parse_int(sp.get("Level"), 1)
            auto_granted = raw_lvl < 0
            sp_lvl = abs(raw_lvl) if raw_lvl != 0 else 1
            meta = spell_details.get(sp_name.lower(), {})
            sp_cost = _parse_int(sp.get("Cost"), max(4, sp_lvl * 5))
            mcl = _parse_int(sp.get("MaxCasterLevel"), meta.get("max_caster_level", 20))
            entries.append(
                ClassSpellEntry(
                    name=sp_name,
                    spell_level=sp_lvl,
                    sp_cost=max(0, sp_cost),
                    max_caster_level=max(1, mcl),
                    auto_granted=auto_granted,
                    school=str(meta.get("school") or ""),
                    description=str(meta.get("description") or ""),
                )
            )
            seen.add(sp_name.lower())

        entries.sort(key=lambda e: (e.spell_level, not e.auto_granted, e.name.lower()))
        out[str(name).lower()] = ClassSpellbookSchema(
            class_name=str(name),
            casting_stat=casting_stat,
            slots_by_level=tuple(slots_list),
            spells=tuple(entries),
        )
    return out


def load_class_spellbook(class_name: str, db_path: Optional[Path] = None) -> Optional[ClassSpellbookSchema]:
    """Load the SQLite spellbook schema for `class_name` (with archetype fallback)."""
    db_str = str(_resolve_db_path(db_path))
    all_books = _load_all_class_spellbooks(db_str)
    low = (class_name or "").strip().lower()
    if low in all_books:
        return all_books[low]
    try:
        from .live_rules import _ARCHETYPE_BASE

        base = _ARCHETYPE_BASE.get(class_name, "")
        if base and base.lower() in all_books:
            return all_books[base.lower()]
    except Exception:
        pass
    return None


def spell_slots_for_class_level(
    class_name: str,
    class_level: int,
    casting_stat_score: int = 10,
    db_path: Optional[Path] = None,
) -> dict[int, int]:
    """Return `{spell_level: slot_count}` for `1..9`, gated by `casting_stat_score >= 10 + spell_level`."""
    schema = load_class_spellbook(class_name, db_path=db_path)
    if schema is None:
        return {}
    clvl = max(1, min(20, int(class_level)))
    row = schema.slots_by_level[clvl - 1] if clvl - 1 < len(schema.slots_by_level) else ()
    slots: dict[int, int] = {}
    for idx, count in enumerate(row):
        sp_lvl = idx + 1
        if count > 0 and casting_stat_score >= 10 + sp_lvl:
            slots[sp_lvl] = int(count)
    return slots


def _max_unlocked_spell_level(schema: ClassSpellbookSchema, class_level: int) -> int:
    clvl = max(1, min(20, int(class_level)))
    row = schema.slots_by_level[clvl - 1] if clvl - 1 < len(schema.slots_by_level) else ()
    max_lvl = 0
    for idx, count in enumerate(row):
        if count > 0:
            max_lvl = idx + 1
    return max_lvl


def default_known_spells(
    class_name: str,
    class_level: int,
    db_path: Optional[Path] = None,
) -> list[str]:
    """Return auto-granted + starter known spells up to the class's unlocked spell levels.

    Scribing casters (Wizard/Artificer/Alchemist) begin with auto-granted spells plus up
    to 4 starter spells per unlocked spell level. Divine/nature casters (Cleric/Druid/
    Paladin/Ranger) know their entire class list up to their unlocked spell levels.
    """
    schema = load_class_spellbook(class_name, db_path=db_path)
    if schema is None:
        return []
    max_lvl = max(1, _max_unlocked_spell_level(schema, class_level))
    if not is_scribing_caster(schema.class_name):
        return [s.name for s in schema.spells if s.spell_level <= max_lvl]

    known: list[str] = []
    per_level_count: dict[int, int] = {}
    for s in schema.spells:
        if s.spell_level > max_lvl:
            continue
        if s.auto_granted:
            known.append(s.name)
            continue
        cnt = per_level_count.get(s.spell_level, 0)
        if cnt < 4:
            known.append(s.name)
            per_level_count[s.spell_level] = cnt + 1
    return known


def find_class_spell(
    class_name: str,
    query: str,
    db_path: Optional[Path] = None,
) -> Optional[ClassSpellEntry]:
    """Find a spell on `class_name`'s list by exact, case-insensitive, or substring match."""
    schema = load_class_spellbook(class_name, db_path=db_path)
    if schema is None:
        return None
    q = (query or "").strip()
    if not q:
        return None
    ql = q.lower()
    nq = _norm(q)
    for sp in schema.spells:
        if sp.name.lower() == ql:
            return sp
    for sp in schema.spells:
        if _norm(sp.name) == nq:
            return sp
    for sp in schema.spells:
        if ql in sp.name.lower() or (nq and nq in _norm(sp.name)):
            return sp
    return None


def spellbook_summary(
    class_levels: dict[str, int],
    abilities: dict[str, int],
    known_spells: dict[str, list[str]],
    prepared_spells: dict[str, list[str]],
    db_path: Optional[Path] = None,
) -> dict[str, Any]:
    """Build a JSON-serializable spellbook summary across all casting classes."""
    classes_out: dict[str, Any] = {}
    for cls_name, clvl in sorted((class_levels or {}).items()):
        schema = load_class_spellbook(cls_name, db_path=db_path)
        if schema is None:
            continue
        stat_score = int((abilities or {}).get(schema.casting_stat, 10))
        slots = spell_slots_for_class_level(cls_name, clvl, stat_score, db_path=db_path)
        by_name = {s.name.lower(): s for s in schema.spells}
        max_lvl = max(slots.keys()) if slots else 0

        known = list(known_spells.get(schema.class_name) or known_spells.get(cls_name) or [])
        if not known:
            known = default_known_spells(schema.class_name, clvl, db_path=db_path)
        prep = list(prepared_spells.get(schema.class_name) or prepared_spells.get(cls_name) or [])

        prep_by_level: dict[str, list[str]] = {}
        for nm in prep:
            entry = by_name.get(nm.lower())
            lvl_key = str(entry.spell_level if entry is not None else 1)
            prep_by_level.setdefault(lvl_key, []).append(entry.name if entry is not None else nm)

        auto_granted = [s.name for s in schema.spells if s.auto_granted and s.spell_level <= max_lvl]
        stat_mod = (stat_score - 10) // 2
        classes_out[schema.class_name] = {
            "class_level": int(clvl),
            "casting_stat": schema.casting_stat,
            "casting_stat_score": stat_score,
            "base_spell_dc": 10 + stat_mod,
            "prepared_caster": is_prepared_caster(schema.class_name),
            "scribing_caster": is_scribing_caster(schema.class_name),
            "slots": {str(k): int(v) for k, v in sorted(slots.items())},
            "prepared_by_level": prep_by_level,
            "prepared_spells": prep,
            "auto_granted": auto_granted,
            "known_count": len(known),
            "total_class_spells": len(schema.spells),
        }
    return {"classes": classes_out, "has_caster": bool(classes_out)}

"""Enhancement, Epic Destiny, and Reaper Tree Engine for DDO Offline.

Loads all 116 `enhancement_tree` definitions (class trees, racial trees, universal trees,
and all 13 Epic Destiny trees) directly from `data/ddo_offline.db` (`game_entities`), enforces
AP/DP/level/MinSpent/prerequisite rules, and computes real typed passive bonuses for
HP, SP, PRR, MRR, AC, Dodge, Saves, Ability Scores, Attack/Damage, Spell Power, and DCs.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from .config import default_db_path
from .live_rules import _as_list, _parse_effect_entries, _parse_int_safe

_TIER_MIN_SPENT: dict[int, int] = {0: 0, 1: 1, 2: 5, 3: 10, 4: 20, 5: 30}
_SKIP_TREES: frozenset[str] = frozenset({"enter name here", "tree name", ""})


@dataclass(frozen=True)
class EnhancementNode:
    tree: str
    kind: str  # "class" | "racial" | "universal" | "epic_destiny"
    name: str
    internal_name: str
    tier: int
    col: int
    cost_per_rank: int
    max_ranks: int
    min_spent: int
    req_level: int
    req_enhancement: str
    effects: tuple[tuple[str, str, int], ...]
    description: str


def _parse_desc_fallback(desc: str) -> list[tuple[str, str, int]]:
    """Extract simple numeric bonuses from an enhancement's description when `Effect` is omitted."""
    if not desc:
        return []
    out: list[tuple[str, str, int]] = []
    for m in re.finditer(r"\+(\d+)\s*%?\s*(HP|Hit Points?|SP|Spell Points?|PRR|MRR|AC|Dodge|Spell Power|Will|Reflex|Fortitude|Strength|Dexterity|Constitution|Intelligence|Wisdom|Charisma|to hit|damage|Saves?|DCs?)", desc, re.I):
        val = int(m.group(1))
        tok = m.group(2).lower()
        if "hit point" in tok or tok == "hp":
            out.append(("hp", "enhancement", val))
        elif "spell point" in tok or tok == "sp":
            out.append(("sp", "enhancement", val))
        elif tok == "prr":
            out.append(("prr", "enhancement", val))
        elif tok == "mrr":
            out.append(("mrr", "enhancement", val))
        elif tok == "ac":
            out.append(("ac", "enhancement", val))
        elif tok == "dodge":
            out.append(("ac", "dodge", val))
            out.append(("dodge", "dodge", val))
        elif "spell power" in tok:
            out.append(("spellpower", "enhancement", val))
        elif tok == "will":
            out.append(("will", "enhancement", val))
        elif tok == "reflex":
            out.append(("reflex", "enhancement", val))
        elif tok == "fortitude":
            out.append(("fortitude", "enhancement", val))
        elif tok.startswith("save"):
            out.append(("saves", "enhancement", val))
        elif tok.startswith("dc"):
            out.append(("spell_dc", "enhancement", val))
        elif tok == "to hit":
            out.append(("attack", "enhancement", val))
        elif tok == "damage":
            out.append(("damage", "enhancement", val))
        elif tok in ("strength", "dexterity", "constitution", "intelligence", "wisdom", "charisma"):
            out.append((tok[:3], "enhancement", val))
    return out


_TREES_CACHE: dict[str, tuple[dict[str, list[EnhancementNode]], dict[str, str], dict[str, str]]] = {}


def _load_tree_bundle(
    db_path: Optional[Path] = None,
) -> tuple[dict[str, list[EnhancementNode]], dict[str, str], dict[str, str]]:
    """Return `(trees_by_name, tree_kinds, tree_requirements)` cached per DB path."""
    path = Path(db_path) if db_path is not None else default_db_path()
    cache_key = str(path.resolve()) if path.exists() else ""
    if cache_key in _TREES_CACHE:
        return _TREES_CACHE[cache_key]

    trees: dict[str, list[EnhancementNode]] = {}
    kinds: dict[str, str] = {}
    reqs: dict[str, str] = {}

    if path.exists():
        try:
            conn = sqlite3.connect(str(path))
            try:
                for raw_name, attrs_json in conn.execute(
                    "SELECT name, attributes_json FROM game_entities WHERE category = 'enhancement_tree'"
                ):
                    tname = str(raw_name or "").strip()
                    if tname.lower() in _SKIP_TREES:
                        continue
                    try:
                        attrs: dict[str, Any] = json.loads(attrs_json or "{}")
                    except ValueError:
                        continue
                    if "IsEpicDestiny" in attrs:
                        kind = "epic_destiny"
                    elif "IsRacialTree" in attrs:
                        kind = "racial"
                    elif "IsUniversalTree" in attrs:
                        kind = "universal"
                    else:
                        kind = "class"
                    req_item = ""
                    t_req = attrs.get("Requirements") or {}
                    if isinstance(t_req, dict):
                        for r in _as_list(t_req.get("Requirement")):
                            if isinstance(r, dict) and r.get("Item"):
                                req_item = str(r["Item"]).strip()
                                break
                    nodes: list[EnhancementNode] = []
                    for item in _as_list(attrs.get("EnhancementTreeItem")):
                        if not isinstance(item, dict):
                            continue
                        nm = str(item.get("Name") or item.get("InternalName") or "").strip()
                        iname = str(item.get("InternalName") or nm).strip()
                        if not nm and not iname:
                            continue
                        desc = str(item.get("Description") or "").strip()
                        tier = max(0, _parse_int_safe(item.get("YPosition"), 0))
                        col = max(0, _parse_int_safe(item.get("XPosition"), 0))
                        cost = max(1, _parse_int_safe(item.get("CostPerRank"), 1))
                        ranks = max(1, _parse_int_safe(item.get("Ranks"), 1))
                        min_spent = max(0, _parse_int_safe(item.get("MinSpent"), 0))
                        req_lvl = 0
                        req_enh = ""
                        r_block = item.get("Requirements") or {}
                        if isinstance(r_block, dict):
                            for r in _as_list(r_block.get("Requirement")):
                                if not isinstance(r, dict):
                                    continue
                                rtype = str(r.get("Type") or "")
                                if rtype == "Level":
                                    req_lvl = max(req_lvl, _parse_int_safe(r.get("Value"), 0))
                                elif rtype == "Enhancement" and r.get("Item"):
                                    req_enh = str(r["Item"]).strip()
                        effs, _byp = _parse_effect_entries(item.get("Effect"))
                        if not effs:
                            effs = _parse_desc_fallback(desc)
                        nodes.append(
                            EnhancementNode(
                                tree=tname,
                                kind=kind,
                                name=nm,
                                internal_name=iname,
                                tier=tier,
                                col=col,
                                cost_per_rank=cost,
                                max_ranks=ranks,
                                min_spent=min_spent,
                                req_level=req_lvl,
                                req_enhancement=req_enh,
                                effects=tuple(effs),
                                description=desc,
                            )
                        )
                    if nodes:
                        trees[tname] = nodes
                        kinds[tname] = kind
                        reqs[tname] = req_item
            finally:
                conn.close()
        except sqlite3.Error:
            pass

    _TREES_CACHE[cache_key] = (trees, kinds, reqs)
    return _TREES_CACHE[cache_key]


def load_enhancement_trees(db_path: Optional[Path] = None) -> dict[str, list[EnhancementNode]]:
    """Return `{tree_name: [EnhancementNode, ...]}` from SQLite `game_entities`."""
    trees, _kinds, _reqs = _load_tree_bundle(db_path)
    return trees


def epic_destiny_points(level: int) -> int:
    """Epic Destiny Points unlocked from Level 20–34 (4 per level starting at Lv20)."""
    lv = int(level)
    if lv < 20:
        return 0
    return 4 * (min(34, lv) - 19)


def list_epic_destinies(db_path: Optional[Path] = None) -> list[str]:
    _trees, kinds, _reqs = _load_tree_bundle(db_path)
    return sorted(t for t, k in kinds.items() if k == "epic_destiny")


def list_trees_for_class(
    class_name: str, race_name: str = "", *, include_destinies: bool = False, db_path: Optional[Path] = None
) -> list[str]:
    trees, kinds, reqs = _load_tree_bundle(db_path)
    cls_low = (class_name or "").strip().lower()
    race_low = (race_name or "").strip().lower()
    out: list[str] = []
    for tname in sorted(trees):
        kind = kinds[tname]
        req = reqs[tname].lower()
        if kind == "epic_destiny":
            if include_destinies:
                out.append(tname)
        elif kind == "universal":
            out.append(tname)
        elif kind == "racial" and race_low and (race_low in req or race_low in tname.lower()):
            out.append(tname)
        elif kind == "class" and cls_low and (cls_low == req or cls_low in req):
            out.append(tname)
    return out


def find_enhancement_node(
    tree_query: str, node_query: str, db_path: Optional[Path] = None
) -> Optional[EnhancementNode]:
    trees = load_enhancement_trees(db_path)
    tq = (tree_query or "").strip().lower()
    nq = (node_query or "").strip().lower()
    if not nq:
        return None
    cand_trees: list[str] = []
    if tq:
        for t in trees:
            if t.lower() == tq:
                cand_trees = [t]
                break
        if not cand_trees:
            cand_trees = [t for t in trees if tq in t.lower()]
    else:
        cand_trees = list(trees.keys())

    # Exact match first, then substring
    for t in cand_trees:
        for nd in trees[t]:
            if nd.name.lower() == nq or nd.internal_name.lower() == nq:
                return nd
    for t in cand_trees:
        for nd in trees[t]:
            if nq in nd.name.lower() or nq in nd.internal_name.lower():
                return nd
    return None


def _node_key(tree: str, internal_name: str) -> str:
    return f"{tree}::{internal_name}"


def enhancement_tree_spent(
    tree_name: str, owned_ranks: dict[str, int], db_path: Optional[Path] = None
) -> int:
    trees = load_enhancement_trees(db_path)
    nodes = trees.get(tree_name, [])
    cost_by_id = {n.internal_name: n.cost_per_rank for n in nodes}
    total = 0
    prefix = f"{tree_name}::"
    for k, r in (owned_ranks or {}).items():
        if k.startswith(prefix):
            iname = k[len(prefix):]
            total += int(r) * cost_by_id.get(iname, 1)
    return total


def validate_enhancement_purchase(
    node: EnhancementNode,
    *,
    level: int,
    tree_spent: int,
    owned_ranks: dict[str, int],
    ap_available: int,
) -> tuple[bool, str]:
    key = _node_key(node.tree, node.internal_name)
    cur_rank = int(owned_ranks.get(key, 0))
    if cur_rank >= node.max_ranks:
        return False, f"{node.name} is already maxed ({cur_rank}/{node.max_ranks})."
    if node.cost_per_rank > ap_available:
        return False, f"Need {node.cost_per_rank} AP/DP (have {ap_available})."
    if node.req_level and level < node.req_level:
        return False, f"Requires Level {node.req_level} (you are Level {level})."
    min_req = max(node.min_spent, _TIER_MIN_SPENT.get(node.tier, 0))
    if tree_spent < min_req:
        return False, f"Requires {min_req} points spent in {node.tree} (currently {tree_spent})."
    if node.req_enhancement:
        req_key = _node_key(node.tree, node.req_enhancement)
        if int(owned_ranks.get(req_key, 0)) < 1:
            return False, f"Requires prerequisite enhancement '{node.req_enhancement}' in {node.tree}."
    return True, "OK"


def compute_enhancement_bonuses(
    trained_nodes: dict[str, int], db_path: Optional[Path] = None
) -> dict[str, list[tuple[str, int]]]:
    """Aggregate `(bonus_type, value)` lists across all trained Enhancement & Epic Destiny nodes."""
    if not trained_nodes:
        return {}
    trees = load_enhancement_trees(db_path)
    out: dict[str, list[tuple[str, int]]] = {}
    for key, rank_raw in trained_nodes.items():
        rank = int(rank_raw)
        if rank <= 0 or "::" not in key:
            continue
        tname, iname = key.split("::", 1)
        nodes = trees.get(tname)
        if not nodes:
            continue
        match = next((n for n in nodes if n.internal_name == iname), None)
        if match is None:
            continue
        for stat, btype, val in match.effects:
            if val:
                out.setdefault(stat, []).append((btype, val * rank))
    return out


# ---------------------------------------------------------------------------
# Reaper Enhancement Trees (Grim Barricade, Dire Thaumaturge, Dread Adversary)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ReaperNode:
    tree: str
    key: str
    name: str
    tier: int
    min_tree_spent: int
    cost: int
    max_ranks: int
    effects: tuple[tuple[str, str, int], ...]
    description: str


REAPER_NODES: tuple[ReaperNode, ...] = (
    # Grim Barricade (Defense)
    ReaperNode("grim_barricade", "reapers_defense", "Reaper's Defense", 1, 0, 1, 3, (("prr", "reaper", 3), ("mrr", "reaper", 3)), "+3 PRR & +3 MRR per rank"),
    ReaperNode("grim_barricade", "reapers_resilience", "Reaper's Resilience", 1, 0, 1, 3, (("hp", "reaper", 20),), "+20 HP per rank"),
    ReaperNode("grim_barricade", "reapers_saves", "Reaper's Saves", 1, 0, 1, 3, (("saves", "reaper", 1),), "+1 All Saves per rank"),
    ReaperNode("grim_barricade", "reapers_constitution", "Reaper's Constitution", 2, 5, 1, 2, (("con", "reaper", 1),), "+1 CON per rank (min 5 in tree)"),
    ReaperNode("grim_barricade", "reapers_bulwark", "Reaper's Bulwark", 3, 10, 1, 3, (("ac", "reaper", 2), ("dodge", "dodge", 1)), "+2 AC & +1% Dodge per rank (min 10 in tree)"),
    # Dire Thaumaturge (Casting)
    ReaperNode("dire_thaumaturge", "reapers_arcanum", "Reaper's Arcanum", 1, 0, 1, 3, (("spellpower", "reaper", 15), ("sp", "reaper", 30)), "+15 Spell Power & +30 SP per rank"),
    ReaperNode("dire_thaumaturge", "reapers_casting", "Reaper's Casting", 2, 5, 1, 3, (("spell_dc", "reaper", 1),), "+1 Spell DCs per rank (min 5 in tree)"),
    ReaperNode("dire_thaumaturge", "reapers_intelligence", "Reaper's Intelligence", 2, 5, 1, 2, (("int", "reaper", 1),), "+1 INT per rank (min 5 in tree)"),
    ReaperNode("dire_thaumaturge", "reapers_wisdom", "Reaper's Wisdom", 2, 5, 1, 2, (("wis", "reaper", 1),), "+1 WIS per rank (min 5 in tree)"),
    ReaperNode("dire_thaumaturge", "reapers_charisma", "Reaper's Charisma", 2, 5, 1, 2, (("cha", "reaper", 1),), "+1 CHA per rank (min 5 in tree)"),
    # Dread Adversary (Offense)
    ReaperNode("dread_adversary", "reapers_strike", "Reaper's Strike", 1, 0, 1, 3, (("attack", "reaper", 1), ("damage", "reaper", 2)), "+1 Attack & +2 Damage per rank"),
    ReaperNode("dread_adversary", "reapers_precision", "Reaper's Precision", 2, 5, 1, 3, (("fort_bypass", "reaper", 5),), "+5% Fortification Bypass per rank (min 5 in tree)"),
    ReaperNode("dread_adversary", "reapers_strength", "Reaper's Strength", 2, 5, 1, 2, (("str", "reaper", 1),), "+1 STR per rank (min 5 in tree)"),
    ReaperNode("dread_adversary", "reapers_dexterity", "Reaper's Dexterity", 2, 5, 1, 2, (("dex", "reaper", 1),), "+1 DEX per rank (min 5 in tree)"),
    ReaperNode("dread_adversary", "reapers_deadly", "Reaper's Deadly", 3, 10, 1, 3, (("damage", "reaper", 3),), "+3 Damage per rank (min 10 in tree)"),
)

REAPER_TREES: dict[str, list[ReaperNode]] = {}
for _rn in REAPER_NODES:
    REAPER_TREES.setdefault(_rn.tree, []).append(_rn)

_REAPER_BY_ID: dict[str, ReaperNode] = {f"{n.tree}::{n.key}": n for n in REAPER_NODES}


def find_reaper_node(query: str) -> Optional[ReaperNode]:
    q = re.sub(r"[^a-z0-9]+", "", (query or "").lower())
    if not q:
        return None
    for n in REAPER_NODES:
        if re.sub(r"[^a-z0-9]+", "", n.key) == q or re.sub(r"[^a-z0-9]+", "", n.name.lower()) == q:
            return n
    for n in REAPER_NODES:
        if q in re.sub(r"[^a-z0-9]+", "", n.key) or q in re.sub(r"[^a-z0-9]+", "", n.name.lower()):
            return n
    return None


def reaper_points_spent(spent_nodes: dict[str, int], tree: Optional[str] = None) -> int:
    total = 0
    for k, r in (spent_nodes or {}).items():
        node = _REAPER_BY_ID.get(k)
        if node is None:
            continue
        if tree is None or node.tree == tree:
            total += int(r) * node.cost
    return total


def validate_reaper_purchase(
    node: ReaperNode,
    *,
    reaper_points_total: int,
    spent_nodes: dict[str, int],
) -> tuple[bool, str]:
    nid = f"{node.tree}::{node.key}"
    cur_rank = int(spent_nodes.get(nid, 0))
    if cur_rank >= node.max_ranks:
        return False, f"{node.name} is already maxed ({cur_rank}/{node.max_ranks})."
    total_spent = reaper_points_spent(spent_nodes)
    avail = max(0, int(reaper_points_total) - total_spent)
    if node.cost > avail:
        return False, f"Need {node.cost} Reaper Point(s) (have {avail}/{reaper_points_total})."
    tree_spent = reaper_points_spent(spent_nodes, tree=node.tree)
    if tree_spent < node.min_tree_spent:
        return False, f"Requires {node.min_tree_spent} points spent in {node.tree} (currently {tree_spent})."
    return True, "OK"


def compute_reaper_bonuses(spent_nodes: dict[str, int]) -> dict[str, list[tuple[str, int]]]:
    out: dict[str, list[tuple[str, int]]] = {}
    for k, rank_raw in (spent_nodes or {}).items():
        rank = int(rank_raw)
        if rank <= 0:
            continue
        node = _REAPER_BY_ID.get(k)
        if node is None:
            continue
        for stat, btype, val in node.effects:
            out.setdefault(stat, []).append((btype, val * rank))
    return out

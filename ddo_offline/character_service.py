"""1-to-1 DDO Character Creation, Progression & Sheet Service backed by SQLite rules data.

Uses real Race, Class, Feat, Spell, and Item definitions imported from Maetrim/DDOBuilderV2
along with DDO's exact Saving Throw tables verified from client_gamelogic.dat (0x79000010).
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any, Optional

from .rules_db import OfflineRulesDB

ABILITIES = ("Strength", "Dexterity", "Constitution", "Intelligence", "Wisdom", "Charisma")

# DDO Saving Throw tables (index 0..20 = class level 0..20)
# Type1 (Poor) verified byte-for-byte from client_gamelogic.dat DID 0x79000010!
SAVE_TYPE1_POOR = [0, 0, 0, 1, 1, 1, 2, 2, 2, 3, 3, 3, 4, 4, 4, 5, 5, 5, 6, 6, 6]
SAVE_TYPE2_GOOD = [0, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12]

# Authentic DDO Heroic XP thresholds (levels 1..20, first-life)
HEROIC_XP_TABLE = [
    0,       # L1
    1000,    # L2
    4000,    # L3
    9000,    # L4
    16000,   # L5
    25000,   # L6
    36000,   # L7
    49000,   # L8
    64000,   # L9
    81000,   # L10
    100000,  # L11
    121000,  # L12
    144000,  # L13
    169000,  # L14
    196000,  # L15
    225000,  # L16
    256000,  # L17
    289000,  # L18
    324000,  # L19
    361000,  # L20
]

DEFAULT_STARTING_ZONE = {"zone_id": 1001, "name": "Korthos Island — The Grotto"}


def ability_mod(score: int) -> int:
    return (score - 10) // 2


def point_buy_cost(base_scores: dict[str, int]) -> int:
    """Calculate authentic DDO ability point-buy cost (base 8..18 before racial mods)."""
    total = 0
    for ab in ABILITIES:
        s = int(base_scores.get(ab, 8))
        if s < 8 or s > 18:
            raise ValueError(f"{ab} base score must be between 8 and 18 (got {s})")
        for step in range(9, s + 1):
            if step <= 14:
                total += 1
            elif step <= 16:
                total += 2
            else:
                total += 3
    return total


def _parse_int_list(raw: Any, default_len: int = 21) -> list[float]:
    if not raw:
        return [0.0] * default_len
    if isinstance(raw, (int, float)):
        return [float(raw)] * default_len
    parts = str(raw).split()
    out: list[float] = []
    for p in parts:
        try:
            out.append(float(p))
        except ValueError:
            out.append(0.0)
    while len(out) < default_len:
        out.append(out[-1] if out else 0.0)
    return out


def _as_list(val: Any) -> list[Any]:
    if val is None:
        return []
    return val if isinstance(val, list) else [val]


@dataclass
class CharacterSheet:
    id: int
    account_name: str
    name: str
    race: str
    primary_class: str
    level: int
    xp: int
    platinum: int
    zone_id: int
    zone_name: str
    abilities: dict[str, int]
    ability_mods: dict[str, int]
    max_hp: int
    current_hp: int
    max_sp: int
    current_sp: int
    bab: int
    ac: int
    fortitude: int
    reflex: int
    will: int
    casting_stat: Optional[str]
    feats: list[str] = field(default_factory=list)
    spells: list[dict[str, Any]] = field(default_factory=list)
    equipped_weapon: Optional[dict[str, Any]] = None
    inventory: list[str] = field(default_factory=list)
    completed_quests: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        next_xp = HEROIC_XP_TABLE[self.level] if self.level < 20 else HEROIC_XP_TABLE[-1]
        return {
            "id": self.id,
            "account_name": self.account_name,
            "name": self.name,
            "race": self.race,
            "primary_class": self.primary_class,
            "level": self.level,
            "xp": self.xp,
            "next_level_xp": next_xp,
            "platinum": self.platinum,
            "zone_id": self.zone_id,
            "zone_name": self.zone_name,
            "abilities": self.abilities,
            "ability_mods": self.ability_mods,
            "max_hp": self.max_hp,
            "current_hp": self.current_hp,
            "max_sp": self.max_sp,
            "current_sp": self.current_sp,
            "bab": self.bab,
            "ac": self.ac,
            "fortitude": self.fortitude,
            "reflex": self.reflex,
            "will": self.will,
            "casting_stat": self.casting_stat,
            "feats": self.feats,
            "spells": self.spells,
            "equipped_weapon": self.equipped_weapon,
            "inventory": self.inventory,
            "completed_quests": self.completed_quests,
        }


class CharacterService:
    """High-level DDO Character lifecycle & stat computation service."""

    def __init__(self, db: OfflineRulesDB) -> None:
        self.db = db

    def _get_entity_attrs(self, category: str, name: str) -> dict[str, Any]:
        row = self.db.conn.execute(
            "SELECT attributes_json FROM game_entities WHERE category = ? AND name = ?",
            (category, name),
        ).fetchone()
        if not row:
            return {}
        try:
            return json.loads(row["attributes_json"])
        except Exception:
            return {}

    def list_races(self) -> list[dict[str, Any]]:
        rows = self.db.conn.execute(
            "SELECT name, description, attributes_json FROM game_entities WHERE category = 'race' ORDER BY name"
        ).fetchall()
        out = []
        for r in rows:
            attrs = json.loads(r["attributes_json"] or "{}")
            mods = {ab: int(attrs[ab]) for ab in ABILITIES if ab in attrs and str(attrs[ab]).lstrip("+-").isdigit()}
            out.append(
                {
                    "name": r["name"],
                    "description": r["description"] or "",
                    "starting_world": attrs.get("StartingWorld", "Eberron"),
                    "ability_mods": mods,
                }
            )
        return out

    def list_classes(self) -> list[dict[str, Any]]:
        rows = self.db.conn.execute(
            "SELECT name, description, attributes_json FROM game_entities WHERE category = 'class' ORDER BY name"
        ).fetchall()
        out = []
        for r in rows:
            attrs = json.loads(r["attributes_json"] or "{}")
            out.append(
                {
                    "name": r["name"],
                    "description": r["description"] or "",
                    "hit_die": int(attrs.get("HitPoints", 8) or 8),
                    "skill_points": int(attrs.get("SkillPoints", 2) or 2),
                    "casting_stat": attrs.get("CastingStat"),
                    "base_class": attrs.get("BaseClass"),
                }
            )
        return out

    def create_character(
        self,
        name: str,
        race: str = "Human",
        primary_class: str = "Fighter",
        account_name: str = "DDO_OFFLINE_SUB",
        base_abilities: Optional[dict[str, int]] = None,
        build_points_budget: int = 32,
    ) -> CharacterSheet:
        clean_name = name.strip()
        if not clean_name or len(clean_name) < 2 or len(clean_name) > 24:
            raise ValueError("Character name must be 2 to 24 characters.")

        scores = {ab: 10 for ab in ABILITIES}
        if base_abilities:
            for ab in ABILITIES:
                if ab in base_abilities:
                    scores[ab] = int(base_abilities[ab])
        cost = point_buy_cost(scores)
        if cost > build_points_budget:
            raise ValueError(
                f"Point buy cost {cost} exceeds {build_points_budget}-point budget."
            )

        # Pick a thematic starter weapon from our imported DB if available
        starter_weapon = "Ember Longsword"
        cls_lower = primary_class.lower()
        if any(k in cls_lower for k in ("wizard", "sorcerer", "warlock")):
            starter_weapon = "Ember Quarterstaff"
        elif any(k in cls_lower for k in ("ranger", "artificer", "rogue")):
            starter_weapon = "+1 Ember Repeating Light Crossbow"

        build = {
            "base_abilities": scores,
            "xp": 0,
            "platinum": 25,
            "zone_name": DEFAULT_STARTING_ZONE["name"],
            "equipped_weapon": starter_weapon,
            "inventory": [starter_weapon, "Potion of Cure Light Wounds"],
            "completed_quests": [],
            "current_hp": None,
            "current_sp": None,
        }
        char_id = self.db.create_character(
            account_name=account_name,
            name=clean_name,
            race=race,
            primary_class=primary_class,
            level=1,
            build=build,
        )
        self.db.conn.execute(
            "UPDATE characters SET zone_id = ? WHERE id = ?",
            (DEFAULT_STARTING_ZONE["zone_id"], char_id),
        )
        self.db.commit()
        sheet = self.get_character_sheet(char_id)
        assert sheet is not None
        return sheet

    def delete_character(self, char_id: int) -> bool:
        cur = self.db.conn.execute("DELETE FROM characters WHERE id = ?", (char_id,))
        self.db.commit()
        return cur.rowcount > 0

    def list_character_sheets(self, account_name: Optional[str] = None) -> list[CharacterSheet]:
        rows = self.db.list_characters(account_name=account_name)
        sheets: list[CharacterSheet] = []
        for r in rows:
            s = self.get_character_sheet(int(r["id"]))
            if s is not None:
                sheets.append(s)
        return sheets

    def _resolve_weapon(self, weapon_name: Optional[str]) -> Optional[dict[str, Any]]:
        if not weapon_name:
            return None
        attrs = self._get_entity_attrs("item", weapon_name)
        if not attrs:
            # Try substring fallback in DB
            row = self.db.conn.execute(
                "SELECT name, attributes_json FROM game_entities WHERE category='item' AND name LIKE ? LIMIT 1",
                (f"%{weapon_name}%",),
            ).fetchone()
            if row:
                weapon_name = row["name"]
                attrs = json.loads(row["attributes_json"] or "{}")
        if not attrs:
            return {
                "name": weapon_name,
                "weapon_type": "Longsword",
                "attack_mod": "Strength",
                "w_mult": 1.0,
                "dice_num": 1,
                "dice_sides": 8,
                "enhancement": 1,
                "crit_range": 2,
                "crit_mult": 2,
                "dr_bypass": ["Slash", "Magic"],
            }
        base_dice = attrs.get("BaseDice") or {}
        if isinstance(base_dice, list):
            base_dice = base_dice[0] if base_dice else {}
        enh = 0
        for b in _as_list(attrs.get("Buff")):
            if isinstance(b, dict) and b.get("Type") == "WeaponEnchantment":
                try:
                    enh = max(enh, int(float(b.get("Value1", 0))))
                except ValueError:
                    pass
        return {
            "name": attrs.get("Name", weapon_name),
            "weapon_type": attrs.get("Weapon", "Weapon"),
            "min_level": int(float(attrs.get("MinLevel", 1) or 1)),
            "attack_mod": attrs.get("AttackModifier", "Strength"),
            "w_mult": float(attrs.get("WeaponDamage", 1.0) or 1.0),
            "dice_num": int(base_dice.get("Number", 1) or 1),
            "dice_sides": int(base_dice.get("Sides", 8) or 8),
            "enhancement": enh,
            "crit_range": int(attrs.get("CriticalThreatRange", 1) or 1),
            "crit_mult": int(attrs.get("CriticalMultiplier", 2) or 2),
            "dr_bypass": _as_list(attrs.get("DRBypass")),
        }

    def get_character_sheet(self, char_id: int) -> Optional[CharacterSheet]:
        row = self.db.conn.execute("SELECT * FROM characters WHERE id = ?", (char_id,)).fetchone()
        if not row:
            return None
        build = json.loads(row["build_json"] or "{}")
        level = max(1, min(20, int(row["level"])))

        race_attrs = self._get_entity_attrs("race", row["race"])
        cls_attrs = self._get_entity_attrs("class", row["primary_class"])
        # If this is an archetype (e.g. Dark Hunter -> Ranger), inherit missing tables from BaseClass
        if cls_attrs.get("BaseClass"):
            base_cls = self._get_entity_attrs("class", cls_attrs["BaseClass"])
            for k, v in base_cls.items():
                cls_attrs.setdefault(k, v)

        base_abs = build.get("base_abilities") or {ab: 10 for ab in ABILITIES}
        abilities: dict[str, int] = {}
        for ab in ABILITIES:
            val = int(base_abs.get(ab, 10))
            if ab in race_attrs and str(race_attrs[ab]).lstrip("+-").isdigit():
                val += int(race_attrs[ab])
            # Heroic level-up ability points (+1 every 4 levels to highest base stat)
            abilities[ab] = val
        top_ab = max(ABILITIES, key=lambda a: abilities[a])
        abilities[top_ab] += level // 4
        mods = {ab: ability_mod(abilities[ab]) for ab in ABILITIES}

        hit_die = int(float(cls_attrs.get("HitPoints", 8) or 8))
        # DDO HP: 20 (Heroic Durability) + level * (hit_die + ConMod)
        max_hp = max(10, 20 + level * (hit_die + mods["Constitution"]))

        sp_table = _parse_int_list(cls_attrs.get("SpellPointsPerLevel"))
        base_sp = int(sp_table[level]) if level < len(sp_table) else 0
        casting_stat = cls_attrs.get("CastingStat")
        max_sp = 0
        if base_sp > 0:
            cmod = mods.get(casting_stat or "Intelligence", 0)
            max_sp = max(base_sp, base_sp + max(0, cmod) * (9 + level * 2))

        bab_table = _parse_int_list(cls_attrs.get("BAB"))
        bab = int(math.floor(bab_table[level])) if level < len(bab_table) else level

        def _save(key: str, ab_name: str) -> int:
            stype = str(cls_attrs.get(key, "Type1"))
            tbl = SAVE_TYPE2_GOOD if stype == "Type2" else SAVE_TYPE1_POOR
            return tbl[level] + mods[ab_name]

        fort = _save("Fortitude", "Constitution")
        refl = _save("Reflex", "Dexterity")
        will = _save("Will", "Wisdom")
        ac = 10 + mods["Dexterity"] + (2 if hit_die >= 10 else 0)

        # Collect racial + automatic class feats up to current level
        feats: list[str] = []
        for f in _as_list(race_attrs.get("GrantedFeat")):
            if isinstance(f, str) and f not in feats:
                feats.append(f)
        for af in _as_list(cls_attrs.get("AutomaticFeats")):
            if isinstance(af, dict) and int(af.get("Level", 99) or 99) <= level:
                for fn in _as_list(af.get("Feats")):
                    if isinstance(fn, str) and fn not in feats:
                        feats.append(fn)

        # Collect unlocked class spells up to max castable spell tier (approx (level+1)//2)
        max_spell_tier = min(9, (level + 1) // 2) if base_sp > 0 else 0
        spells: list[dict[str, Any]] = []
        if max_spell_tier > 0:
            for cs in _as_list(cls_attrs.get("ClassSpell")):
                if isinstance(cs, dict):
                    slvl = int(cs.get("Level", 99) or 99)
                    if slvl <= max_spell_tier:
                        spells.append(
                            {
                                "name": cs.get("Name", ""),
                                "level": slvl,
                                "cost": int(cs.get("Cost", 5) or 5),
                                "max_cl": int(cs.get("MaxCasterLevel", level) or level),
                            }
                        )

        cur_hp = build.get("current_hp")
        cur_sp = build.get("current_sp")
        weapon = self._resolve_weapon(build.get("equipped_weapon"))

        return CharacterSheet(
            id=int(row["id"]),
            account_name=row["account_name"],
            name=row["name"],
            race=row["race"],
            primary_class=row["primary_class"],
            level=level,
            xp=int(build.get("xp", 0)),
            platinum=int(build.get("platinum", 25)),
            zone_id=int(row["zone_id"]),
            zone_name=str(build.get("zone_name", DEFAULT_STARTING_ZONE["name"])),
            abilities=abilities,
            ability_mods=mods,
            max_hp=max_hp,
            current_hp=max_hp if cur_hp is None else min(max_hp, max(0, int(cur_hp))),
            max_sp=max_sp,
            current_sp=max_sp if cur_sp is None else min(max_sp, max(0, int(cur_sp))),
            bab=bab,
            ac=ac,
            fortitude=fort,
            reflex=refl,
            will=will,
            casting_stat=casting_stat,
            feats=feats,
            spells=spells[:40],
            equipped_weapon=weapon,
            inventory=list(build.get("inventory", [])),
            completed_quests=list(build.get("completed_quests", [])),
        )

    def _update_build(self, char_id: int, updater) -> Optional[CharacterSheet]:
        row = self.db.conn.execute("SELECT level, build_json FROM characters WHERE id = ?", (char_id,)).fetchone()
        if not row:
            return None
        level = int(row["level"])
        build = json.loads(row["build_json"] or "{}")
        new_level = updater(level, build)
        self.db.conn.execute(
            "UPDATE characters SET level = ?, build_json = ? WHERE id = ?",
            (new_level, json.dumps(build, ensure_ascii=False), char_id),
        )
        self.db.commit()
        return self.get_character_sheet(char_id)

    def award_xp(self, char_id: int, xp_gain: int, platinum_gain: int = 0, quest_name: Optional[str] = None) -> Optional[CharacterSheet]:
        def _upd(level: int, build: dict[str, Any]) -> int:
            xp = int(build.get("xp", 0)) + max(0, xp_gain)
            build["xp"] = xp
            build["platinum"] = int(build.get("platinum", 0)) + max(0, platinum_gain)
            if quest_name:
                done = list(build.get("completed_quests", []))
                if quest_name not in done:
                    done.append(quest_name)
                build["completed_quests"] = done
            new_lvl = level
            while new_lvl < 20 and xp >= HEROIC_XP_TABLE[new_lvl]:
                new_lvl += 1
            if new_lvl > level:
                build["current_hp"] = None
                build["current_sp"] = None
            return new_lvl

        return self._update_build(char_id, _upd)

    def level_up(self, char_id: int) -> Optional[CharacterSheet]:
        def _upd(level: int, build: dict[str, Any]) -> int:
            if level >= 20:
                return 20
            new_lvl = level + 1
            build["xp"] = max(int(build.get("xp", 0)), HEROIC_XP_TABLE[new_lvl - 1])
            build["current_hp"] = None
            build["current_sp"] = None
            return new_lvl

        return self._update_build(char_id, _upd)

    def equip_item(self, char_id: int, item_name: str) -> Optional[CharacterSheet]:
        def _upd(level: int, build: dict[str, Any]) -> int:
            inv = list(build.get("inventory", []))
            if item_name not in inv:
                inv.append(item_name)
            build["inventory"] = inv
            build["equipped_weapon"] = item_name
            return level

        return self._update_build(char_id, _upd)

    def rest_at_shrine(self, char_id: int) -> Optional[CharacterSheet]:
        def _upd(level: int, build: dict[str, Any]) -> int:
            build["current_hp"] = None
            build["current_sp"] = None
            return level

        return self._update_build(char_id, _upd)

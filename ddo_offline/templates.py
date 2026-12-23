"""Object templates from the player's own client_gamelogic.dat.

Every object the server creates (monster, NPC, chest, door, item, spell effect) names a template:
the entity id 0x70XXXXXX in spawn records, whose properties sit in record 0x79XXXXXX of
client_gamelogic.dat (a PropertyCollection, decoded by weenie_reader.py with the property
definitions in 0x34000000). DDO 2026 has 206,593 templates; 99.9% decode completely.

This module reads them on demand and turns monster templates into combat stats.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from .monster_ai import MonsterKit, kit_from_template

PROPERTIES_RECORD = 0x79000000
WEENIE_TYPE_MONSTER = 65615  # WeenieType of creatures (kobolds, sahuagin, minotaurs ...)

_DICE = re.compile(r"^\s*(\d*)\s*[dD]\s*(\d+)\s*([+-]\s*\d+)?\s*$")


def template_record(entity_did: int) -> int:
    return PROPERTIES_RECORD | (entity_did & 0x00FFFFFF)


def dice_average(expr: Any) -> Optional[float]:
    """Average of "1D10+20", "2d6", "0.5" or "50"; None when it isn't a dice expression."""
    if expr is None:
        return None
    text = str(expr).strip()
    try:
        return float(text)
    except ValueError:
        pass
    m = _DICE.match(text)
    if not m:
        return None
    n = int(m.group(1) or 1)
    sides = int(m.group(2))
    bonus = int(m.group(3).replace(" ", "")) if m.group(3) else 0
    return n * (sides + 1) / 2 + bonus


def dice_max(expr: Any) -> Optional[int]:
    m = _DICE.match(str(expr or ""))
    if not m:
        return None
    n = int(m.group(1) or 1)
    bonus = int(m.group(3).replace(" ", "")) if m.group(3) else 0
    return n * int(m.group(2)) + bonus


def _mod(score: Any) -> int:
    try:
        return (int(score) - 10) // 2
    except (TypeError, ValueError):
        return 0


@dataclass
class MonsterStats:
    name: str
    hostile: bool
    challenge: float
    level: int
    max_hp: int
    ac: int
    attack_bonus: int
    damage: str
    damage_max: int
    fort: int
    reflex: int
    will: int
    xp: int
    # Bonus added to each innate attack's dice roll.
    damage_bonus: int = 0
    # Attacks, spells, missile and resistances the template declares (monster_ai.kit_from_template).
    kit: Optional["MonsterKit"] = None
    # 65615 for creatures, 79 for NPCs (story NPCs such as Jeets can still say NPC_AttackPlayers).
    weenie_type: int = 0


def monster_stats(props: dict[str, Any], fallback_name: str = "") -> Optional[MonsterStats]:
    """Combat stats from a creature template's properties (None if it isn't a creature)."""
    if "NPC_AttackPlayers" not in props and props.get("WeenieType") != WEENIE_TYPE_MONSTER:
        return None  # not a creature (crate, door, item ...): the caller keeps its own handling
    hp = dice_average(props.get("HitDice"))
    if hp is None:
        return None
    name = props.get("Name")
    if isinstance(name, dict):
        name = name.get("text")
    name = str(name or fallback_name or "").split("[")[0].strip()
    stre, dex, con = props.get("Strength_Base"), props.get("Dexterity_Base"), props.get("Constitution_Base")
    cr = float(props.get("Character_ChallengeRating") or 0.0)
    level = int(props.get("Character_TotalLevel") or max(1, round(cr)))
    attacks = props.get("Combat_InnateAttack_Array") or []
    first = next((a for a in attacks if isinstance(a, dict) and a.get("DamageValue")), {})
    damage = str(first.get("DamageValue") or "1d4")
    hostile = bool(props.get("NPC_AttackPlayers", props.get("WeenieType") == WEENIE_TYPE_MONSTER))
    # Hit points, challenge, level and saves come straight from the template. The template's armour
    # and attack values are adjustments to the live server's own level-based formulas, which aren't
    # decoded yet, so AC and attack bonus are estimated from level with those adjustments damped.
    innate_ac = int(props.get("Combat_InnateArmorBonus") or 0)
    innate_bab = int(props.get("Combat_BaseAttackBonus") or 0)
    return MonsterStats(
        name=name,
        hostile=hostile,
        challenge=cr,
        level=level,
        max_hp=max(1, round(hp)),
        ac=max(8, 12 + level + innate_ac // 2 + _mod(dex)),
        attack_bonus=max(0, 2 + level + innate_bab // 2 + _mod(stre)),
        damage=damage,
        damage_max=max(3, (dice_max(damage) or 4) + level + max(0, _mod(stre))),
        fort=int(props.get("Character_Base_FortitudeSaveBonus") or 0) + _mod(con),
        reflex=int(props.get("Character_Base_ReflexSaveBonus") or 0) + _mod(dex),
        will=int(props.get("Character_Base_WillSaveBonus") or 0),
        xp=int(max(25, 100 * max(cr, 0.25) * max(1, level) ** 0.5)),
        # Half of damage_max's level + Strength allowance, so an average hit stays about where the
        # old uniform 1..damage_max roll put it.
        damage_bonus=(level + max(0, _mod(stre))) // 2,
        kit=kit_from_template(props),
        weenie_type=int(props.get("WeenieType") or 0),
    )


class TemplateReader:
    """Reads and caches templates from client_gamelogic.dat."""

    def __init__(self, ddo_install_dir: Path) -> None:
        self.path = Path(ddo_install_dir) / "client_gamelogic.dat"
        self._archive = None
        self._defs: Optional[dict] = None
        self._cache: dict[int, Optional[dict[str, Any]]] = {}

    def _open(self) -> bool:
        if self._archive is None:
            if not self.path.is_file():
                return False
            from .dat_reader import TurbineDatArchive
            from .property_schema import MASTER_PROPERTY_LIST_DID, parse_property_definitions_bytes

            arch = TurbineDatArchive(self.path)
            arch.__enter__()
            entry = arch.find_entry(MASTER_PROPERTY_LIST_DID)
            self._defs = parse_property_definitions_bytes(arch.read_entry_data(entry)) if entry else {}
            self._archive = arch
        return True

    def properties(self, entity_did: int) -> Optional[dict[str, Any]]:
        did = template_record(entity_did)
        if did not in self._cache:
            props = None
            try:
                if self._open():
                    from .weenie_reader import parse_weenie_properties

                    entry = self._archive.find_entry(did)  # type: ignore[union-attr]
                    if entry is not None:
                        raw = self._archive.read_entry_data(entry)  # type: ignore[union-attr]
                        props = parse_weenie_properties(raw, self._defs or {}).get("properties") or None
            except Exception:
                props = None
            self._cache[did] = props
        return self._cache[did]

    def header(self, entity_did: int):
        """Full decoded 0x70 template header (links, WLIB payload, containers, property overrides)."""
        from .gamelogic_records import parse_template_header_full

        if (entity_did >> 24) != 0x70:
            return None
        if not hasattr(self, "_hdr_cache"):
            self._hdr_cache: dict[int, Any] = {}
        if entity_did not in self._hdr_cache:
            hdr = None
            try:
                self._open()
                if self._archive is not None:
                    entry = self._archive.find_entry(entity_did)  # type: ignore[union-attr]
                    if entry is not None:
                        raw = self._archive.read_entry_data(entry, decompress=True)  # type: ignore[union-attr]
                        hdr = parse_template_header_full(raw)
            except Exception:
                hdr = None
            self._hdr_cache[entity_did] = hdr
        return self._hdr_cache[entity_did]

    def definitions(self) -> dict:
        """Property definitions (0x34000000), empty without the client files."""
        try:
            self._open()
        except Exception:
            pass
        return self._defs or {}

    def close(self) -> None:
        if self._archive is not None:
            try:
                self._archive.__exit__(None, None, None)
            except Exception:
                pass
            self._archive = None


_READER: Optional[TemplateReader] = None


def configure(ddo_install_dir: Optional[Path]) -> None:
    """Point template lookups at the player's DDO folder (call once at server start)."""
    global _READER
    if _READER is not None:
        _READER.close()
    _READER = TemplateReader(Path(ddo_install_dir)) if ddo_install_dir else None


def template_properties(entity_did: int) -> Optional[dict[str, Any]]:
    if _READER is None or (entity_did >> 24) != 0x70:
        return None
    return _READER.properties(entity_did)


_STRINGS = None


def resolve_string(value: Any) -> str:
    """Text of a StringInfo property ({table_did, token_id[, text]}) from the player's
    client_local_English.dat; '' without client files."""
    global _STRINGS
    if not isinstance(value, dict):
        return value if isinstance(value, str) else ""
    if value.get("text"):
        return str(value["text"])
    if _READER is None:
        return ""
    try:
        if _STRINGS is None:
            from .starter_weapons import _LocalStrings

            _STRINGS = _LocalStrings(_READER.path.parent / "client_local_English.dat").__enter__()
        return _STRINGS.resolve(int(str(value.get("table_did")), 16), int(str(value.get("token_id")), 16)) or ""
    except (TypeError, ValueError, OSError):
        return ""


def monster_for(entity_did: int, fallback_name: str = "") -> Optional[MonsterStats]:
    props = template_properties(entity_did)
    return monster_stats(props, fallback_name) if props else None


def property_definitions() -> dict:
    """The client's property definitions, when configured with a DDO folder."""
    return _READER.definitions() if _READER is not None else {}


def template_header_full(entity_did: int):
    """Full 0x70 template header (links, containers, overrides) when configured with a DDO folder."""
    if _READER is None or (entity_did >> 24) != 0x70:
        return None
    return _READER.header(entity_did)


def template_containers(entity_did: int) -> tuple:
    """Inventory/equipment container specs declared by a 0x70 template (empty if unavailable)."""
    hdr = template_header_full(entity_did)
    return hdr.containers if hdr is not None else ()

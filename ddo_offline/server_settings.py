"""Per-account server settings and character edits for the launcher's PANEL.

Every account (the client's `-a` subscription name: `DDO_OFFLINE_SUB` for the local player, the
Co-Op account name for a guest) has its own settings, so in a Co-Op session each player keeps their
own experience rate, DDO Points and unlocks even when another player in the same world uses others.

Settings live in the save database (`account_settings`), next to `offline_roster`, so they travel
with the saves and are never touched by updates.
"""

from __future__ import annotations

import json
import sqlite3
import struct
from pathlib import Path
from typing import Any, Optional

from .config import default_db_path

# Billing@Player.AccountType (0x100041A5). 1 = VIP is what the server always sent; the free value is
# what live sends to a free-to-play account. Premium accounts use the same value as free on live: they
# are free accounts that own some content, so the Premium switch only marks the account for the panel.
ACCOUNT_TYPE_FREE = 0
ACCOUNT_TYPE_VIP = 1

DEFAULT_SETTINGS: dict[str, Any] = {
    "xp_rate": 1.0,               # multiplier for monster, quest and store experience
    "gold_rate": 1.0,             # multiplier for monster gold
    "ddo_points": 0,              # balance shown in the Offline DDO Store
    "store_charges_points": False,  # False: store items cost 0 DP (the original behaviour)
    "vip": True,
    "premium": False,
    "disabled_entitlements": [],  # Account_BillingRoles enum values (0x230001A6) switched off
    "monster_aggro": True,        # hostile monsters notice you when you come close (False: only when attacked)
    "modern_hit_chance": False,   # True: the current game's percentage hit chance instead of d20 vs AC
}

XP_RATE_MIN = 0.0
XP_RATE_MAX = 100.0
MAX_POINTS = 10_000_000

# Past lives the panel can record, by kind. Each stacks to 3, like live.
HEROIC_PAST_LIFE_CLASSES = (
    "Alchemist", "Artificer", "Barbarian", "Bard", "Cleric", "Druid", "Favored Soul", "Fighter",
    "Monk", "Paladin", "Ranger", "Rogue", "Sorcerer", "Warlock", "Wizard",
)
RACIAL_PAST_LIVES = (
    "Aasimar", "Dragonborn", "Drow", "Dwarf", "Eladrin", "Elf", "Gnome", "Half-Elf", "Half-Orc",
    "Halfling", "Human", "Shifter", "Tabaxi", "Tiefling", "Warforged",
)
ICONIC_PAST_LIVES = (
    "Bladeforged", "Deep Gnome", "Morninglord", "Purple Dragon Knight", "Shadar-kai",
    "Aasimar Scourge", "Razorclaw Shifter", "Tiefling Scoundrel", "Tabaxi Trailblazer",
    "Eladrin Chaosmancer", "Dhampir Dark Bargainer",
)
EPIC_PAST_LIVES = (
    "Arcane: Doubleshot", "Arcane: Energy Criticals", "Arcane: Enchant Weapon", "Arcane: Spell Penetration",
    "Divine: Brace", "Divine: Fortification", "Divine: Power over Life and Death", "Divine: Skill Mastery",
    "Martial: Doublestrike", "Martial: Fortification", "Martial: Skill Mastery", "Martial: Block Energy",
    "Primal: Doublestrike", "Primal: Energy Absorption", "Primal: Enchanted Armor", "Primal: Colors of the Queen",
)
PAST_LIFE_KINDS = {
    "heroic": HEROIC_PAST_LIFE_CLASSES,
    "racial": RACIAL_PAST_LIVES,
    "iconic": ICONIC_PAST_LIVES,
    "epic": EPIC_PAST_LIVES,
}
PAST_LIFE_MAX_STACKS = 3
MAX_LEVEL = 34


def _connect(db_path: Optional[Path], create: bool = True) -> sqlite3.Connection:
    path = Path(db_path) if db_path else default_db_path()
    if not create and not path.exists():
        # Reading settings must never create a save database (the server checks whether one exists).
        raise FileNotFoundError(str(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.execute(
        "CREATE TABLE IF NOT EXISTS account_settings (account TEXT PRIMARY KEY COLLATE NOCASE, settings_json TEXT NOT NULL)"
    )
    return conn


def _clean(raw: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
    """Merge `raw` over `base`, keeping only known keys with sane values."""
    out = dict(base)
    if "xp_rate" in raw:
        out["xp_rate"] = min(XP_RATE_MAX, max(XP_RATE_MIN, float(raw["xp_rate"])))
    if "gold_rate" in raw:
        out["gold_rate"] = min(XP_RATE_MAX, max(XP_RATE_MIN, float(raw["gold_rate"])))
    if "ddo_points" in raw:
        out["ddo_points"] = min(MAX_POINTS, max(0, int(raw["ddo_points"])))
    for key in ("store_charges_points", "vip", "premium", "monster_aggro", "modern_hit_chance"):
        if key in raw:
            out[key] = bool(raw[key])
    if "disabled_entitlements" in raw:
        vals = sorted({int(v) for v in raw["disabled_entitlements"] if 0 < int(v) < 100_000})
        out["disabled_entitlements"] = vals
    return out


def get_settings(account: str, db_path: Optional[Path] = None) -> dict[str, Any]:
    """Settings for `account` (defaults for an account that never changed anything)."""
    try:
        conn = _connect(db_path, create=False)
    except (OSError, sqlite3.Error):
        return dict(DEFAULT_SETTINGS)
    try:
        row = conn.execute("SELECT settings_json FROM account_settings WHERE account = ?", (account or "",)).fetchone()
    finally:
        conn.close()
    if not row:
        return dict(DEFAULT_SETTINGS)
    try:
        return _clean(json.loads(row[0]), DEFAULT_SETTINGS)
    except (ValueError, TypeError):
        return dict(DEFAULT_SETTINGS)


def save_settings(account: str, changes: dict[str, Any], db_path: Optional[Path] = None) -> dict[str, Any]:
    """Apply `changes` to `account`'s settings and return the result. Raises ValueError on bad values."""
    try:
        merged = _clean(changes, get_settings(account, db_path))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid setting: {exc}") from exc
    conn = _connect(db_path)
    try:
        conn.execute(
            "INSERT INTO account_settings(account, settings_json) VALUES(?, ?) "
            "ON CONFLICT(account) DO UPDATE SET settings_json = excluded.settings_json",
            (account, json.dumps(merged)),
        )
        conn.commit()
    finally:
        conn.close()
    return merged


def scaled_xp(account: str, xp: int, db_path: Optional[Path] = None) -> int:
    """Experience after `account`'s XP rate (a positive award never rounds down to nothing)."""
    if xp <= 0:
        return xp
    rate = float(get_settings(account, db_path).get("xp_rate", 1.0))
    if rate <= 0:
        return 0
    return max(1, int(round(xp * rate)))


def scaled_gold(account: str, gold: int, db_path: Optional[Path] = None) -> int:
    if gold <= 0:
        return gold
    rate = float(get_settings(account, db_path).get("gold_rate", 1.0))
    return max(0, int(round(gold * rate)))


def account_type(account: str, db_path: Optional[Path] = None) -> int:
    return ACCOUNT_TYPE_VIP if get_settings(account, db_path).get("vip", True) else ACCOUNT_TYPE_FREE


def spend_points(account: str, cost: int, db_path: Optional[Path] = None) -> tuple[bool, int]:
    """Charge `cost` DDO Points if the account has store charging on. Returns (ok, balance)."""
    s = get_settings(account, db_path)
    balance = int(s.get("ddo_points", 0))
    if not s.get("store_charges_points") or cost <= 0:
        return True, balance
    if balance < cost:
        return False, balance
    s = save_settings(account, {"ddo_points": balance - cost}, db_path)
    return True, int(s["ddo_points"])


# --- Account_BillingRoles (entitlements) -------------------------------------------------------

def decode_billing_roles_wire(wire: bytes) -> list[int]:
    """Enum values set in an `Account_BillingRoles` wire bitfield (packed max_bit + LE bitmask)."""
    from .wire_properties import read_packed_uint

    max_bit, pos = read_packed_uint(wire, 0)
    bits = wire[pos:pos + (max_bit + 7) // 8]
    return [i + 1 for i in range(max_bit) if i // 8 < len(bits) and bits[i // 8] & (1 << (i % 8))]


def encode_billing_roles_wire(values: list[int]) -> bytes:
    from .wire_properties import encode_packed_uint

    vals = sorted({v for v in values if v > 0})
    if not vals:
        return encode_packed_uint(0)
    max_bit = vals[-1]
    buf = bytearray((max_bit + 7) // 8)
    for v in vals:
        buf[(v - 1) // 8] |= 1 << ((v - 1) % 8)
    return encode_packed_uint(max_bit) + bytes(buf)


def apply_entitlement_settings(wire: bytes, account: str, db_path: Optional[Path] = None) -> bytes:
    """`wire` with the account's switched-off entitlements (and VIP, when VIP is off) removed."""
    s = get_settings(account, db_path)
    disabled = set(int(v) for v in s.get("disabled_entitlements", []))
    if not disabled:
        return wire
    try:
        values = decode_billing_roles_wire(wire)
    except (IndexError, ValueError, struct.error):
        return wire
    return encode_billing_roles_wire([v for v in values if v not in disabled])


def entitlement_catalog(db_path: Optional[Path] = None) -> list[dict[str, Any]]:
    """Every entitlement the client knows (from the imported `ddo_enums`), grouped for the panel."""
    from .ddo_login_flow import _BILLING_SKIP_SUBSTRINGS

    try:
        conn = _connect(db_path, create=False)
    except (OSError, sqlite3.Error):
        return []
    try:
        rows = conn.execute(
            "SELECT value_id, name FROM ddo_enums WHERE enum_did = ? AND value_id > 0 ORDER BY value_id",
            (0x230001A6,),
        ).fetchall()
    except sqlite3.Error:
        rows = []
    finally:
        conn.close()
    out = []
    for vid, name in rows:
        low = str(name).lower()
        if any(bad in low for bad in _BILLING_SKIP_SUBSTRINGS):
            continue
        out.append({"id": int(vid), "name": str(name), "group": _entitlement_group(low)})
    return out


def _entitlement_group(low: str) -> str:
    for key, group in (
        ("vip", "VIP"), ("expansion", "Expansions"), ("adventurepack", "Adventure Packs"), ("pack", "Adventure Packs"),
        ("race", "Races"), ("iconic", "Races"), ("class", "Classes"), ("archetype", "Classes"),
        ("bank", "Storage"), ("shared", "Storage"), ("slot", "Storage"), ("buildpoint", "Builds"), ("32", "Builds"),
    ):
        if key in low.replace("_", "").replace(" ", ""):
            return group
    return "Other"


# --- Characters ----------------------------------------------------------------------------------

def list_characters(account: str, db_path: Optional[Path] = None) -> list[dict[str, Any]]:
    try:
        conn = _connect(db_path, create=False)
    except (OSError, sqlite3.Error):
        return []
    try:
        rows = conn.execute(
            "SELECT char_iid_hex, name, class_name, level, stats_json FROM offline_roster "
            "WHERE subscription = ? ORDER BY created_at",
            (account,),
        ).fetchall()
    except sqlite3.Error:
        rows = []
    finally:
        conn.close()
    return [_character_dict(r) for r in rows]


def _character_dict(row: tuple) -> dict[str, Any]:
    iid, name, cls, level, stats_json = row
    try:
        stats = json.loads(stats_json or "{}")
    except ValueError:
        stats = {}
    return {
        "iid": iid,
        "name": name,
        "class_name": cls,
        "level": int(level or 1),
        "xp": int(stats.get("xp", 0) or 0),
        "gold": int(stats.get("gold", 0) or 0),
        "past_lives": _clean_past_lives(stats.get("past_lives") or {}),
        "notes": str(stats.get("panel_notes", ""))[:2000],
    }


def _clean_past_lives(raw: Any) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    if not isinstance(raw, dict):
        return out
    for kind, names in PAST_LIFE_KINDS.items():
        given = raw.get(kind) or {}
        if not isinstance(given, dict):
            continue
        kept = {n: min(PAST_LIFE_MAX_STACKS, max(0, int(given[n]))) for n in names if n in given}
        kept = {n: c for n, c in kept.items() if c > 0}
        if kept:
            out[kind] = kept
    return out


def update_character(account: str, iid_hex: str, changes: dict[str, Any], db_path: Optional[Path] = None) -> dict[str, Any]:
    """Edit one of `account`'s characters directly (level, XP, gold, past lives, notes).

    Unlike in-game progress (which only ever goes up), the panel can also lower values.
    """
    iid_hex = (iid_hex or "").lower()
    if len(iid_hex) != 16 or any(c not in "0123456789abcdef" for c in iid_hex):
        raise ValueError("Unknown character.")
    conn = _connect(db_path)
    try:
        row = conn.execute(
            "SELECT char_iid_hex, name, class_name, level, stats_json FROM offline_roster WHERE char_iid_hex = ? AND subscription = ?",
            (iid_hex, account),
        ).fetchone()
        if not row:
            raise ValueError("Unknown character.")
        stats = json.loads(row[4] or "{}")
        level = int(row[3] or 1)
        try:
            if "level" in changes:
                level = min(MAX_LEVEL, max(1, int(changes["level"])))
            if "xp" in changes:
                stats["xp"] = max(0, int(changes["xp"]))
            if "gold" in changes:
                stats["gold"] = max(0, int(changes["gold"]))
        except (TypeError, ValueError) as exc:
            raise ValueError("Level, XP and gold must be whole numbers.") from exc
        if "past_lives" in changes:
            stats["past_lives"] = _clean_past_lives(changes["past_lives"])
        if "notes" in changes:
            stats["panel_notes"] = str(changes["notes"])[:2000]
        conn.execute(
            "UPDATE offline_roster SET level = ?, stats_json = ? WHERE char_iid_hex = ?",
            (level, json.dumps(stats), iid_hex),
        )
        conn.commit()
        row = conn.execute(
            "SELECT char_iid_hex, name, class_name, level, stats_json FROM offline_roster WHERE char_iid_hex = ?",
            (iid_hex,),
        ).fetchone()
    finally:
        conn.close()
    return _character_dict(row)

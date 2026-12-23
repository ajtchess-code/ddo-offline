"""Live-verified DDO 2026 Login, Character Select, Character Creation, and Chat packet builders.

All opcodes, fragment header widths, multi-fragment chunking (`01 12`), and property
encodings in this module were verified bit-for-bit against DDO 2026 (`netver:9071`):
  - `0x810E`: Account property update (`0x0919` IP, `0x06F6` BillingRoles, `0x06F3` BillingName,
              `0x100041A5`, `0x07F9` NumCharactersAllowedForType, `0x069A` ClientLanguage, `0x7F6A` CharIID)
  - `0x2B`  : Auth token (`00 08 ... <4B token> 2c 00 00 25 01 00 00 00 00`)
  - `0x2C`  : World / server display name
  - `0x14`  : World ready flag (channel 3)
  - `0x17`  : Session ready ping/pong (channel 3 — client echoes `17 01 00`)
  - `0x8107`: Multi-fragment World Config blob (channel 9, 12 fragments x 436B)
  - `0x37`  : Subscription / encrypted account name
  - `0x36`  : Character Select Account PropertyCollection (8 DDO 2026 properties -> enters CharSelect!)
  - `0x21`  : C->S Create Character request
  - `0x34`  : S->C Multi-fragment Character Roster entry (appears on 3D Character Select!)
  - `0x23`  : C->S Enter World request with 8-byte Character IID
  - Chat `0x8125` (init), `0x813E` (C->S keepalive ping) -> `0x8134` (S->C keepalive pong)
"""

from __future__ import annotations

import json
import sqlite3
import struct
from pathlib import Path
from typing import Optional

from .turbine_protocol import (
    TurbineSession,
    _encode_turbine_utf16,
    build_data_object,
    turbine_data_checksum,
)
from .wire_properties import (
    CreatedCharacterSpec,
    build_character_roster_34_payload,
    encode_packed_uint,
)

DEFAULT_DATA_DIR = Path(__file__).resolve().parent.parent / "data"
from .config import default_db_path  # noqa: E402

DEFAULT_DB_PATH = default_db_path()

_BILLING_ROLES_CACHE: dict[str, bytes] = {}
_BILLING_SKIP_SUBSTRINGS = (
    "claimed",
    "redeemed",
    "guest",
    "permadeath",
    "permdeath",
    "_demo_",
    "demoupgrade",
    "sorry",
    "ban_",
    "_ban",
    "suspend",
    "deny",
)


# Complete verified 86-byte `Account_BillingRoles` (0x06F6) wire bitfield unlocking all 511
# DDO 2026 races, classes, archetypes, iconics, 32-pt builds, VIP perks, banks & adventure packs
# so fresh player installs get full unlocks immediately even before importing `ddo_enums`.
DEFAULT_ALL_UNLOCKED_BILLING_ROLES_WIRE = bytes.fromhex(
    "82a000007ffffffffffff7ffffffffffffffffffffffffff1f00f8fffffffffefffffffffffffffe"
    "ffffc33f2778e07ffcff07fefc2700ff0ac4ffffffff071c7ef80380bffbf8e0adbfff87fdc1dffb03007fee7cf0"
)


def _account_type(account: str, db_path: Optional[Path] = None) -> int:
    """Billing@Player.AccountType for `account`: VIP unless the PANEL switched VIP off."""
    from .server_settings import account_type

    try:
        return account_type(account, db_path or DEFAULT_DB_PATH)
    except Exception:
        return 1


def _account_billing_roles(account: str, wire: bytes, db_path: Optional[Path] = None) -> bytes:
    """All unlocks, minus the entitlements (expansions, packs, races ...) the PANEL switched off."""
    from .server_settings import apply_entitlement_settings

    try:
        return apply_entitlement_settings(wire, account, db_path or DEFAULT_DB_PATH)
    except Exception:
        return wire


def _db_for(data_dir: Path) -> Path:
    """The save DB for `data_dir` (the configured default DB when `data_dir` is the bundled data folder)."""
    return DEFAULT_DB_PATH if Path(data_dir).resolve() == DEFAULT_DATA_DIR.resolve() else Path(data_dir) / "ddo_offline.db"


def build_all_unlocked_billing_roles(db_path: Path = DEFAULT_DB_PATH) -> bytes:
    """Build the Turbine wire bitfield for `Account_BillingRoles` (`0x06F6`) unlocking
    all DDO 2026 races, classes, archetypes, iconics, 32-pt build, VIP, banks & packs.

    Wire format (verified exact against live DDO 2026 `#00026` & `#00049`):
      `encode_packed_uint(max_bit) + little_endian_bitmask[(max_bit + 7) // 8]`
      where 1-indexed enum value `vid` from `0x230001a6` sets bit `(vid - 1)`.
    """
    key = str(db_path.resolve()) if db_path.exists() else "__fallback__"
    if key in _BILLING_ROLES_CACHE:
        return _BILLING_ROLES_CACHE[key]

    enabled_bits: list[int] = []
    if db_path.exists():
        try:
            conn = sqlite3.connect(str(db_path))
            try:
                rows = conn.execute(
                    "SELECT value_id, name FROM ddo_enums WHERE enum_did = ? ORDER BY value_id",
                    (0x230001A6,),
                ).fetchall()
                for vid, name in rows:
                    if vid <= 0:
                        continue
                    low = str(name).lower()
                    if any(bad in low for bad in _BILLING_SKIP_SUBSTRINGS):
                        continue
                    enabled_bits.append(int(vid))
            finally:
                conn.close()
        except sqlite3.Error:
            pass

    if not enabled_bits:
        _BILLING_ROLES_CACHE[key] = DEFAULT_ALL_UNLOCKED_BILLING_ROLES_WIRE
        return DEFAULT_ALL_UNLOCKED_BILLING_ROLES_WIRE

    max_bit = max(enabled_bits)
    buf = bytearray((max_bit + 7) // 8)
    for vid in enabled_bits:
        buf[(vid - 1) // 8] |= 1 << ((vid - 1) % 8)

    wire = encode_packed_uint(max_bit) + bytes(buf)
    _BILLING_ROLES_CACHE[key] = wire
    return wire


def _ensure_roster_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS offline_roster (
            char_iid_hex TEXT PRIMARY KEY,
            subscription TEXT NOT NULL,
            name TEXT NOT NULL,
            surname TEXT NOT NULL DEFAULT '',
            species_enum INTEGER NOT NULL,
            gender_enum INTEGER NOT NULL,
            entity_did INTEGER NOT NULL,
            class_did INTEGER NOT NULL,
            class_name TEXT NOT NULL,
            level INTEGER NOT NULL DEFAULT 1,
            stats_json TEXT NOT NULL DEFAULT '{}',
            roster_34_blob BLOB NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )


def _ensure_character_state_tables(conn: sqlite3.Connection) -> None:
    _ensure_roster_table(conn)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS character_inventory (
            char_iid_hex TEXT NOT NULL,
            item_iid_hex TEXT NOT NULL,
            item_did INTEGER NOT NULL,
            name TEXT NOT NULL DEFAULT '',
            slot_id INTEGER NOT NULL DEFAULT 0,
            price INTEGER NOT NULL DEFAULT 0,
            equipped_slot TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (char_iid_hex, item_iid_hex)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS character_bank (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            char_iid_hex TEXT NOT NULL,
            item_did INTEGER NOT NULL,
            name TEXT NOT NULL DEFAULT '',
            price INTEGER NOT NULL DEFAULT 0,
            tab_group INTEGER NOT NULL DEFAULT 1,
            quantity INTEGER NOT NULL DEFAULT 1,
            item_level INTEGER NOT NULL DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    bank_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(character_bank)").fetchall()}
    if "tab_group" not in bank_cols:
        conn.execute("ALTER TABLE character_bank ADD COLUMN tab_group INTEGER NOT NULL DEFAULT 1")
    if "quantity" not in bank_cols:
        conn.execute("ALTER TABLE character_bank ADD COLUMN quantity INTEGER NOT NULL DEFAULT 1")
    if "item_level" not in bank_cols:
        conn.execute("ALTER TABLE character_bank ADD COLUMN item_level INTEGER NOT NULL DEFAULT 1")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS character_meta (
            char_iid_hex TEXT PRIMARY KEY,
            meta_json TEXT NOT NULL DEFAULT '{}'
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS character_enhancements (
            char_iid_hex TEXT NOT NULL,
            enh_did INTEGER NOT NULL,
            cost INTEGER NOT NULL DEFAULT 1,
            PRIMARY KEY (char_iid_hex, enh_did)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS character_quests (
            char_iid_hex TEXT NOT NULL,
            quest_did INTEGER NOT NULL,
            status INTEGER NOT NULL DEFAULT 0,
            completions INTEGER NOT NULL DEFAULT 0,
            reward_claimed INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (char_iid_hex, quest_did)
        )
        """
    )


def allocate_next_char_iid(
    db_path: Optional[Path] = None,
    min_offset: int = 1,
) -> tuple[bytes, int]:
    """Allocate a fresh offline character IID that never collides with existing DB rows."""
    db_path = db_path or DEFAULT_DB_PATH
    base_lo = 0x000814E0
    base_hi = 0x022A0000
    max_offset = 0
    if db_path.exists():
        try:
            conn = sqlite3.connect(str(db_path))
            try:
                for tbl in (
                    "offline_roster",
                    "character_inventory",
                    "character_quests",
                    "character_bank",
                    "character_enhancements",
                ):
                    try:
                        rows = conn.execute(f"SELECT DISTINCT char_iid_hex FROM {tbl}").fetchall()
                    except sqlite3.OperationalError:
                        continue
                    for (cid_hex,) in rows:
                        if not cid_hex or len(str(cid_hex)) != 16:
                            continue
                        try:
                            lo, hi = struct.unpack("<II", bytes.fromhex(str(cid_hex)))
                        except ValueError:
                            continue
                        if hi == base_hi and lo >= base_lo:
                            max_offset = max(max_offset, lo - base_lo)
            finally:
                conn.close()
        except sqlite3.Error:
            pass
    offset = max(int(min_offset), max_offset + 1)
    return struct.pack("<II", base_lo + offset, base_hi), offset + 1


def save_roster_character(
    subscription: str,
    char_iid: bytes,
    spec: CreatedCharacterSpec,
    roster_payload: bytes,
    db_path: Path = DEFAULT_DB_PATH,
) -> None:
    """Persist a newly created DDO client character + its `0x34` blob to SQLite."""
    if not db_path.parent.exists():
        return
    try:
        conn = sqlite3.connect(str(db_path))
        try:
            _ensure_roster_table(conn)
            conn.execute(
                """
                INSERT OR REPLACE INTO offline_roster (
                    char_iid_hex, subscription, name, surname, species_enum,
                    gender_enum, entity_did, class_did, class_name, level,
                    stats_json, roster_34_blob
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    char_iid[:8].hex(),
                    subscription or "DDO_OFFLINE_SUB",
                    spec.name,
                    spec.surname,
                    spec.species_enum,
                    spec.gender_enum,
                    spec.entity_did,
                    spec.class_did,
                    spec.class_name,
                    1,
                    json.dumps(spec.total_stats),
                    roster_payload,
                ),
            )
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error:
        pass


def load_roster_characters(
    subscription: str,
    db_path: Path = DEFAULT_DB_PATH,
) -> list[tuple[bytes, str, bytes]]:
    """Load saved `(char_iid, name, roster_34_blob)` entries for `subscription`."""
    if not db_path.exists():
        return []
    try:
        conn = sqlite3.connect(str(db_path))
        try:
            _ensure_roster_table(conn)
            rows = conn.execute(
                "SELECT char_iid_hex, name, roster_34_blob FROM offline_roster WHERE subscription = ? ORDER BY created_at ASC",
                (subscription or "DDO_OFFLINE_SUB",),
            ).fetchall()
            return [(bytes.fromhex(r[0]), str(r[1]), bytes(r[2])) for r in rows]
        finally:
            conn.close()
    except sqlite3.Error:
        return []


def load_roster_character_by_iid(
    char_iid: bytes,
    db_path: Path = DEFAULT_DB_PATH,
) -> Optional[dict]:
    """Look up a saved character's metadata & `0x34` blob by its 8-byte Character IID."""
    if not db_path.exists():
        return None
    try:
        conn = sqlite3.connect(str(db_path))
        try:
            _ensure_roster_table(conn)
            row = conn.execute(
                "SELECT char_iid_hex, subscription, name, species_enum, gender_enum, entity_did, class_did, class_name, roster_34_blob "
                "FROM offline_roster WHERE char_iid_hex = ?",
                (char_iid[:8].hex(),),
            ).fetchone()
            if row is None:
                return None
            return {
                "char_iid": bytes.fromhex(row[0]),
                "subscription": str(row[1]),
                "name": str(row[2]),
                "species_enum": int(row[3]),
                "gender_enum": int(row[4]),
                "entity_did": int(row[5]),
                "class_did": int(row[6]),
                "class_name": str(row[7]),
                "roster_34_blob": bytes(row[8]),
            }
        finally:
            conn.close()
    except sqlite3.Error:
        return None


def delete_roster_character(
    char_iid: bytes,
    db_path: Path = DEFAULT_DB_PATH,
) -> bool:
    """Remove a saved character from SQLite `offline_roster` (e.g. on C->S `0x22` Delete Character)."""
    if not db_path.exists():
        return False
    try:
        conn = sqlite3.connect(str(db_path))
        try:
            _ensure_character_state_tables(conn)
            cid = char_iid[:8].hex()
            cur = conn.execute("DELETE FROM offline_roster WHERE char_iid_hex = ?", (cid,))
            for tbl in ("character_inventory", "character_bank", "character_enhancements", "character_quests"):
                conn.execute(f"DELETE FROM {tbl} WHERE char_iid_hex = ?", (cid,))
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()
    except sqlite3.Error:
        return False


def update_roster_progress(
    char_iid: bytes,
    level: int,
    xp: int,
    gold: int,
    db_path: Path = DEFAULT_DB_PATH,
) -> None:
    """Persist live combat level/XP/gold progress back into `offline_roster`."""
    if not db_path.exists():
        return
    try:
        conn = sqlite3.connect(str(db_path))
        try:
            _ensure_roster_table(conn)
            row = conn.execute(
                "SELECT stats_json FROM offline_roster WHERE char_iid_hex = ?",
                (char_iid[:8].hex(),),
            ).fetchone()
            stats = {}
            if row and row[0]:
                try:
                    stats = json.loads(row[0])
                except Exception:
                    stats = {}
            # Progress only ever goes up in this game; never let a stale/default state overwrite it.
            saved_level = conn.execute(
                "SELECT level FROM offline_roster WHERE char_iid_hex = ?", (char_iid[:8].hex(),)
            ).fetchone()
            stats["xp"] = max(int(xp), int(stats.get("xp", 0) or 0))
            stats["gold"] = int(gold)
            new_level = max(int(level), int(saved_level[0]) if saved_level and saved_level[0] else 1)
            conn.execute(
                "UPDATE offline_roster SET level = ?, stats_json = ? WHERE char_iid_hex = ?",
                (new_level, json.dumps(stats), char_iid[:8].hex()),
            )
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error:
        pass


def load_roster_progress(char_iid: bytes, db_path: Optional[Path] = None) -> Optional[dict[str, int]]:
    """Saved `{level, xp, gold}` for a character from `offline_roster`, or None if not saved."""
    db_path = db_path or DEFAULT_DB_PATH
    if not db_path.exists():
        return None
    try:
        conn = sqlite3.connect(str(db_path))
        try:
            _ensure_roster_table(conn)
            row = conn.execute(
                "SELECT level, stats_json FROM offline_roster WHERE char_iid_hex = ?",
                (char_iid[:8].hex(),),
            ).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    if not row:
        return None
    try:
        stats = json.loads(row[1] or "{}")
    except ValueError:
        stats = {}
    return {
        "level": int(row[0] or 1),
        "xp": int(stats.get("xp", 0) or 0),
        "gold": int(stats.get("gold", 0) or 0),
    }


def _replace_inventory(conn: sqlite3.Connection, cid: str, items: list[dict]) -> None:
    conn.execute("DELETE FROM character_inventory WHERE char_iid_hex = ?", (cid,))
    for it in items:
        iid_raw = it.get("item_iid")
        iid_hex = iid_raw[:8].hex() if isinstance(iid_raw, (bytes, bytearray)) else str(it.get("item_iid_hex") or "")
        if not iid_hex:
            continue
        conn.execute(
            """
            INSERT OR REPLACE INTO character_inventory
                (char_iid_hex, item_iid_hex, item_did, name, slot_id, price, equipped_slot)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                cid,
                iid_hex,
                int(it.get("item_did", 0)),
                str(it.get("name", "")),
                int(it.get("slot_id", 0)),
                int(it.get("price", 0)),
                str(it.get("equipped_slot", "")),
            ),
        )


def save_character_inventory(
    char_iid: bytes,
    items: list[dict],
    db_path: Optional[Path] = None,
) -> None:
    """Replace the saved offline inventory snapshot for `char_iid`."""
    db_path = db_path or DEFAULT_DB_PATH
    if not db_path.parent.exists():
        return
    try:
        conn = sqlite3.connect(str(db_path))
        try:
            _ensure_character_state_tables(conn)
            _replace_inventory(conn, char_iid[:8].hex(), items)
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error:
        pass


SHARED_BANK_OWNER = "SHARED"


def _bank_owner_key(char_iid: bytes, tab_group: int) -> str:
    return SHARED_BANK_OWNER if int(tab_group) == 2 else char_iid[:8].hex()


def save_bank_transfer(
    char_iid: bytes,
    inventory: list[dict],
    *,
    deposit: Optional[tuple[int, str, int]] = None,
    withdraw_id: Optional[int] = None,
    tab_group: int = 1,
    quantity: int = 1,
    item_level: int = 1,
) -> int:
    """Commit the vault change and replacement backpack snapshot together."""
    if not DEFAULT_DB_PATH.parent.exists():
        return 0
    cid = char_iid[:8].hex()
    owner = _bank_owner_key(char_iid, tab_group)
    try:
        conn = sqlite3.connect(str(DEFAULT_DB_PATH))
        try:
            _ensure_character_state_tables(conn)
            with conn:
                if deposit is not None:
                    cursor = conn.execute(
                        "INSERT INTO character_bank (char_iid_hex, item_did, name, price, tab_group, quantity, item_level) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (owner, *deposit, int(tab_group), max(1, int(quantity)), max(1, int(item_level))),
                    )
                    if cursor.rowcount != 1:
                        return 0
                    row_id = int(cursor.lastrowid or 0)
                else:
                    cursor = conn.execute(
                        "DELETE FROM character_bank WHERE char_iid_hex = ? AND id = ?", (owner, withdraw_id)
                    )
                    if cursor.rowcount != 1:
                        return 0
                    row_id = withdraw_id
                _replace_inventory(conn, cid, inventory)
            return row_id or 0
        finally:
            conn.close()
    except sqlite3.Error:
        return 0


def load_character_inventory(char_iid: bytes, db_path: Optional[Path] = None) -> list[dict]:
    """Load persisted offline inventory items for `char_iid`."""
    db_path = db_path or DEFAULT_DB_PATH
    if not db_path.exists():
        return []
    try:
        conn = sqlite3.connect(str(db_path))
        try:
            _ensure_character_state_tables(conn)
            rows = conn.execute(
                "SELECT item_iid_hex, item_did, name, slot_id, price, equipped_slot "
                "FROM character_inventory WHERE char_iid_hex = ? ORDER BY slot_id ASC, item_iid_hex ASC",
                (char_iid[:8].hex(),),
            ).fetchall()
            return [
                {
                    "item_iid": bytes.fromhex(r[0]),
                    "item_did": int(r[1]),
                    "name": str(r[2]),
                    "slot_id": int(r[3]),
                    "price": int(r[4]),
                    "equipped_slot": str(r[5]),
                }
                for r in rows
            ]
        finally:
            conn.close()
    except sqlite3.Error:
        return []


def add_bank_item(
    char_iid: bytes,
    item_did: int,
    name: str,
    price: int = 0,
    db_path: Optional[Path] = None,
    *,
    tab_group: int = 1,
    quantity: int = 1,
    item_level: int = 1,
) -> int:
    """Deposit an item into `char_iid`'s SQLite bank vault (or Shared Bank if `tab_group=2`)."""
    db_path = db_path or DEFAULT_DB_PATH
    if not db_path.parent.exists():
        return 0
    owner = _bank_owner_key(char_iid, tab_group)
    try:
        conn = sqlite3.connect(str(db_path))
        try:
            _ensure_character_state_tables(conn)
            cur = conn.execute(
                "INSERT INTO character_bank (char_iid_hex, item_did, name, price, tab_group, quantity, item_level) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (owner, int(item_did), str(name or ""), int(price), int(tab_group), max(1, int(quantity)), max(1, int(item_level))),
            )
            conn.commit()
            return int(cur.lastrowid or 0)
        finally:
            conn.close()
    except sqlite3.Error:
        return 0


def load_bank_items(char_iid: bytes, db_path: Optional[Path] = None, *, tab_group: Optional[int] = None) -> list[dict]:
    """List items stored in `char_iid`'s SQLite bank vault.

    - `tab_group=1`: personal bank vault only
    - `tab_group=2`: account-wide Shared Bank (`"SHARED"`) only
    - `tab_group=None`: all bank items visible to `char_iid` (personal + shared)
    """
    db_path = db_path or DEFAULT_DB_PATH
    if not db_path.exists():
        return []
    cid = char_iid[:8].hex()
    try:
        conn = sqlite3.connect(str(db_path))
        try:
            _ensure_character_state_tables(conn)
            if tab_group is None:
                rows = conn.execute(
                    "SELECT id, item_did, name, price, tab_group, quantity, item_level "
                    "FROM character_bank WHERE char_iid_hex IN (?, ?) ORDER BY id ASC",
                    (cid, SHARED_BANK_OWNER),
                ).fetchall()
            elif int(tab_group) == 2:
                rows = conn.execute(
                    "SELECT id, item_did, name, price, tab_group, quantity, item_level "
                    "FROM character_bank WHERE char_iid_hex = ? ORDER BY id ASC",
                    (SHARED_BANK_OWNER,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, item_did, name, price, tab_group, quantity, item_level "
                    "FROM character_bank WHERE char_iid_hex = ? AND tab_group = ? ORDER BY id ASC",
                    (cid, int(tab_group)),
                ).fetchall()
            return [
                {
                    "id": int(r[0]),
                    "item_did": int(r[1]),
                    "name": str(r[2]),
                    "price": int(r[3]),
                    "tab_group": int(r[4]),
                    "quantity": int(r[5]),
                    "item_level": int(r[6]),
                }
                for r in rows
            ]
        finally:
            conn.close()
    except sqlite3.Error:
        return []


def remove_bank_item(
    char_iid: bytes, bank_id: int, db_path: Optional[Path] = None, *, tab_group: int = 1
) -> Optional[dict]:
    """Withdraw a bank item by row id, returning its `{id, item_did, name, price, ...}` or None."""
    db_path = db_path or DEFAULT_DB_PATH
    if not db_path.exists():
        return None
    owner = _bank_owner_key(char_iid, tab_group)
    try:
        conn = sqlite3.connect(str(db_path))
        try:
            _ensure_character_state_tables(conn)
            row = conn.execute(
                "SELECT id, item_did, name, price, tab_group, quantity, item_level "
                "FROM character_bank WHERE char_iid_hex = ? AND id = ?",
                (owner, int(bank_id)),
            ).fetchone()
            if row is None:
                return None
            conn.execute("DELETE FROM character_bank WHERE char_iid_hex = ? AND id = ?", (owner, int(bank_id)))
            conn.commit()
            return {
                "id": int(row[0]),
                "item_did": int(row[1]),
                "name": str(row[2]),
                "price": int(row[3]),
                "tab_group": int(row[4]),
                "quantity": int(row[5]),
                "item_level": int(row[6]),
            }
        finally:
            conn.close()
    except sqlite3.Error:
        return None


def save_character_meta(char_iid: bytes, meta: dict, db_path: Optional[Path] = None) -> None:
    """Persist extended character metadata (difficulty, reaper XP/points, feats, skills, bind zone, favor)."""
    db_path = db_path or DEFAULT_DB_PATH
    if not db_path.parent.exists():
        return
    try:
        conn = sqlite3.connect(str(db_path))
        try:
            _ensure_character_state_tables(conn)
            conn.execute(
                "INSERT OR REPLACE INTO character_meta (char_iid_hex, meta_json) VALUES (?, ?)",
                (char_iid[:8].hex(), json.dumps(meta, ensure_ascii=False)),
            )
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error:
        pass


def load_character_meta(char_iid: bytes, db_path: Optional[Path] = None) -> dict:
    """Load extended character metadata JSON dict for `char_iid`."""
    db_path = db_path or DEFAULT_DB_PATH
    if not db_path.exists():
        return {}
    try:
        conn = sqlite3.connect(str(db_path))
        try:
            _ensure_character_state_tables(conn)
            row = conn.execute(
                "SELECT meta_json FROM character_meta WHERE char_iid_hex = ?",
                (char_iid[:8].hex(),),
            ).fetchone()
            if row is None or not row[0]:
                return {}
            data = json.loads(str(row[0]))
            return data if isinstance(data, dict) else {}
        finally:
            conn.close()
    except (sqlite3.Error, ValueError):
        return {}


def save_character_enhancements(
    char_iid: bytes,
    enhancements: dict[int, int],
    db_path: Optional[Path] = None,
) -> None:
    """Persist `{enh_did: ap_cost}` trained enhancement ranks for `char_iid`."""
    db_path = db_path or DEFAULT_DB_PATH
    if not db_path.parent.exists():
        return
    try:
        conn = sqlite3.connect(str(db_path))
        try:
            _ensure_character_state_tables(conn)
            cid = char_iid[:8].hex()
            conn.execute("DELETE FROM character_enhancements WHERE char_iid_hex = ?", (cid,))
            for did, cost in enhancements.items():
                conn.execute(
                    "INSERT INTO character_enhancements (char_iid_hex, enh_did, cost) VALUES (?, ?, ?)",
                    (cid, int(did), int(cost)),
                )
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error:
        pass


def load_character_enhancements(char_iid: bytes, db_path: Optional[Path] = None) -> dict[int, int]:
    """Load persisted `{enh_did: ap_cost}` trained enhancement ranks for `char_iid`."""
    db_path = db_path or DEFAULT_DB_PATH
    if not db_path.exists():
        return {}
    try:
        conn = sqlite3.connect(str(db_path))
        try:
            _ensure_character_state_tables(conn)
            rows = conn.execute(
                "SELECT enh_did, cost FROM character_enhancements WHERE char_iid_hex = ?",
                (char_iid[:8].hex(),),
            ).fetchall()
            return {int(r[0]): int(r[1]) for r in rows}
        finally:
            conn.close()
    except sqlite3.Error:
        return {}


def save_character_quest(
    char_iid: bytes,
    quest_did: int,
    status: int,
    completions: int = 0,
    reward_claimed: int = 0,
    db_path: Optional[Path] = None,
) -> None:
    """Persist a quest journal entry (`status`: 1=Underway, 2=Failed, 3=Completed) for `char_iid`."""
    db_path = db_path or DEFAULT_DB_PATH
    if not db_path.parent.exists():
        return
    try:
        conn = sqlite3.connect(str(db_path))
        try:
            _ensure_character_state_tables(conn)
            conn.execute(
                """
                INSERT OR REPLACE INTO character_quests
                    (char_iid_hex, quest_did, status, completions, reward_claimed)
                VALUES (?, ?, ?, ?, ?)
                """,
                (char_iid[:8].hex(), int(quest_did), int(status), int(completions), int(reward_claimed)),
            )
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error:
        pass


def save_quest_reward_claim(char_iid: bytes, quest_did: int, item: dict) -> Optional[int]:
    """Commit one quest reward and its journal change together. Return the new completion count."""
    from .quest_rewards import QUEST_STATUS_COMPLETED

    if not DEFAULT_DB_PATH.parent.exists():
        return None
    cid = char_iid[:8].hex()
    try:
        conn = sqlite3.connect(str(DEFAULT_DB_PATH))
        try:
            _ensure_character_state_tables(conn)
            with conn:
                row = conn.execute(
                    """INSERT INTO character_quests
                           (char_iid_hex, quest_did, status, completions, reward_claimed)
                       VALUES (?, ?, ?, 1, 1)
                       ON CONFLICT(char_iid_hex, quest_did) DO UPDATE SET
                           status = excluded.status, completions = character_quests.completions + 1, reward_claimed = 1
                       WHERE character_quests.reward_claimed = 0
                       RETURNING completions""",
                    (cid, quest_did, QUEST_STATUS_COMPLETED),
                ).fetchone()
                if row is None:
                    return None
                conn.execute(
                    """INSERT INTO character_inventory
                           (char_iid_hex, item_iid_hex, item_did, name, slot_id, price, equipped_slot)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (cid, item["item_iid"].hex(), item["item_did"], item["name"],
                     item["slot_id"], item["price"], item["equipped_slot"]),
                )
                return int(row[0])
        finally:
            conn.close()
    except sqlite3.Error:
        return None


def load_character_quests(char_iid: bytes, db_path: Optional[Path] = None) -> dict[int, dict]:
    """Load persisted `{quest_did: {status, completions, reward_claimed}}` journal entries for `char_iid`."""
    db_path = db_path or DEFAULT_DB_PATH
    if not db_path.exists():
        return {}
    try:
        conn = sqlite3.connect(str(db_path))
        try:
            _ensure_character_state_tables(conn)
            rows = conn.execute(
                "SELECT quest_did, status, completions, reward_claimed "
                "FROM character_quests WHERE char_iid_hex = ?",
                (char_iid[:8].hex(),),
            ).fetchall()
            return {
                int(r[0]): {
                    "status": int(r[1]),
                    "completions": int(r[2]),
                    "reward_claimed": bool(r[3]),
                }
                for r in rows
            }
        finally:
            conn.close()
    except sqlite3.Error:
        return {}


def build_raw_object(hdr: bytes, data: bytes) -> tuple[bytes, int]:
    """Combine a pre-formatted Turbine fragment header & payload with its exact split checksum."""
    chk = (turbine_data_checksum(hdr) + turbine_data_checksum(data)) & 0xFFFFFFFF
    return hdr + data, chk


def build_ddo_1byte_large_object(
    opcode_byte: int,
    data: bytes,
    channel_byte: int = 0x02,
) -> tuple[bytes, int]:
    """Build a 1-byte opcode DataObject whose payload is >= 128 bytes (14-byte header!).

    Verified exact on DDO 2026 `#00049` (`36 80 c0 00` for 192 bytes):
      `01 02 <ch> 04 00 00 00 00 00 06 <op_1B> <0x80|hi> <lo> <0x00>`
    """
    n = len(data)
    if n < 0x80:
        return build_data_object(bytes([opcode_byte]), data, channel_byte=channel_byte, len_bytes=1)
    hdr = (
        bytes([0x01, 0x02, channel_byte, 0x04, 0x00, 0x00, 0x00, 0x00, 0x00, 0x06])
        + bytes([opcode_byte, 0x80 | ((n >> 8) & 0x7F), n & 0xFF, 0x00])
    )
    return build_raw_object(hdr, data)


def build_multi_fragment_chunks(
    opcode: bytes,
    payload: bytes,
    msg_id: int,
    channel_byte: int,
    chunk_size: int = 436,
) -> list[tuple[bytes, int]]:
    """Split a large payload into Turbine v2 `01 12` multi-fragment DataObjects.

    Verified bit-for-bit on live DDO 2026 `#00038..#00049` (`81 07`, 12 frags)
    and `#00740..#00742` (`34`, 3 frags).
    """
    slices = [payload[i : i + chunk_size] for i in range(0, len(payload), chunk_size)] or [b""]
    total = len(slices)
    out: list[tuple[bytes, int]] = []
    for idx, chunk in enumerate(slices):
        n = len(chunk)
        prefix = (
            bytes([0x01, 0x12])
            + struct.pack("<H", msg_id)
            + bytes([idx & 0xFF, total & 0xFF, channel_byte, 0x04, 0x00, 0x00, 0x00, 0x00, 0x00, 0x06])
        )
        if idx == 0:
            if len(opcode) == 2:
                len_enc = bytes([0x80 | ((n >> 8) & 0x7F), n & 0xFF]) if n >= 0x80 else struct.pack("<H", n)
                hdr = prefix + opcode + len_enc
            else:
                len_enc = bytes([0x80 | ((n >> 8) & 0x7F), n & 0xFF, 0x00]) if n >= 0x80 else bytes([n])
                hdr = prefix + opcode + len_enc
        else:
            len_enc = bytes([0x80 | ((n >> 8) & 0x7F), n & 0xFF]) if n >= 0x80 else struct.pack("<H", n)
            hdr = prefix + len_enc
        out.append(build_raw_object(hdr, chunk))
    return out


def _auth_token_2b(tok4: bytes) -> tuple[bytes, int]:
    # Event 0x2B DisplayStringInfo (see docs/EVENTS.md): version 00, u64 type 8,
    # StringInfo kind 0 = table string (token tok4, table 0x2500002C), no args.
    d = b"\x00\x08" + (b"\x00" * 8) + tok4 + b"\x2C\x00\x00\x25\x01\x00\x00\x00\x00"
    return build_data_object(b"\x2B", d, channel_byte=0x02, len_bytes=1)


def _prop_810e(prop_payload: bytes) -> tuple[bytes, int]:
    return build_data_object(b"\x81\x0E", prop_payload, channel_byte=0x02, len_bytes=2)


def build_ddo_phase1_packets(session: TurbineSession) -> list[bytes]:
    """Build live-verified DDO 2026 Phase 1 login packets (`seq 2..6`, matching `#00024..#00029`)."""
    client_ip = session.endpoint[0] or "127.0.0.1"
    billing_name = session.subscription or "DDO_OFFLINE_SUB"
    world_name = session.world_name or "Offline Eberron"
    packets: list[bytes] = []

    # seq=2 (#00024): ServerTime + 81 0E Account_IPAddr (0x0919)
    ip_prop = b"\x00\x09\x19\x01" + _encode_turbine_utf16(client_ip) + b"\x01\x00\x00\x00\x00"
    packets.append(session.pack_multi_data([_prop_810e(ip_prop)], include_server_time=True))

    # seq=3 (#00025): 2B Auth Token #1
    packets.append(session.pack_multi_data([_auth_token_2b(b"\x9E\x81\xE5\x0A")]))

    # seq=4 (#00026): BillingRoles (ALL unlocked!), BillingName, 0x100041A5, NumCharactersAllowedForType x2, F000, Token #2
    billing_roles_wire = _account_billing_roles(billing_name, build_all_unlocked_billing_roles())
    billing_prop = b"\x00\x06\xF3\x01" + _encode_turbine_utf16(billing_name) + b"\x01\x00\x00\x00\x00"
    f000_hdr = bytes.fromhex("01020204000000000006f000")
    f000_obj = build_raw_object(f000_hdr, bytes.fromhex("1900010000"))
    packets.append(
        session.pack_multi_data(
            [
                _prop_810e(b"\x00\x06\xF6" + billing_roles_wire),
                _prop_810e(billing_prop),
                _prop_810e(bytes.fromhex("0080a541001000") + bytes([_account_type(billing_name)])),  # Billing@Player.AccountType (1 = VIP)
                _prop_810e(bytes.fromhex("0007f90100000007fa0207f70007f80002")),
                _prop_810e(bytes.fromhex("0007f90100000007fa0207f73207f80002")),
                f000_obj,
                _auth_token_2b(b"\x01\x8D\xE5\x02"),
            ]
        )
    )

    # seq=5 (#00028): Token #3 + 3-entry NumCharactersAllowedForType x2 (50 normal slots!)
    packets.append(
        session.pack_multi_data(
            [
                _auth_token_2b(b"\x14\x2D\x99\x01"),
                _prop_810e(bytes.fromhex("0007f90300000007fa0207f70007f8000207fa0207f70007f8100107fa0207f76407f80001")),
                _prop_810e(bytes.fromhex("0007f90300000007fa0207f73207f8000207fa0207f70007f8100107fa0207f76407f80001")),
            ]
        )
    )

    # seq=6 (#00029): 2C WorldName + 14 WorldReady (ch 3)
    world_obj = build_data_object(
        b"\x2C",
        b"\x00\x01" + _encode_turbine_utf16(world_name) + b"\x01\x00\x00\x00\x00",
        channel_byte=0x02,
        len_bytes=1,
    )
    ready_obj = build_data_object(
        b"\x14",
        bytes.fromhex("00010000000100000000000000"),
        channel_byte=0x03,
        len_bytes=1,
    )
    packets.append(session.pack_multi_data([world_obj, ready_obj]))
    return packets


def build_ddo_phase2_ready_ping(session: TurbineSession) -> bytes:
    """Build live-verified DDO 2026 Phase 2 (`seq=7`, `#00036`): ClientLanguage + `17` Session Ready Ping."""
    lang_obj = _prop_810e(bytes.fromhex("00069a0001"))
    ping_17 = build_data_object(b"\x17", b"\x00", channel_byte=0x03, len_bytes=1)
    return session.pack_multi_data([lang_obj, ping_17])


def patch_world_config_store_url(
    world_cfg_bytes: bytes,
    store_url: str = "http://127.0.0.1:8080/store/",
) -> bytes:
    """Rewrite Store URLs inside `0x8107` so DDO's built-in Chromium Store window opens our
    local Offline DDO Store immediately without waiting for an online SSO token!
    """
    new_url = store_url.encode("ascii")
    out = world_cfg_bytes
    if len(new_url) < 0x80:
        new_token = bytes([len(new_url)]) + new_url
        for old_url in (
            b"https://store.ddo.com/",
            b"http://live.ddo.com/sites/store.ddo.com/store_down/holdup.jpg",
        ):
            old_token = bytes([len(old_url)]) + old_url
            out = out.replace(old_token, new_token)
    # Set World_Webstore_IsSiteDown (0x1000A56F) = True so CEF opens SiteDownUrl (= our local Store!) immediately!
    out = out.replace(b"\x80\x6f\xa5\x00\x10\x00", b"\x80\x6f\xa5\x00\x10\x01")
    # Also switch World_Webstore_Mode (0x0AF7) from Toadman (10 04) -> FreeToPlay (10 03)
    out = out.replace(b"\x0a\xf7\x10\x04", b"\x0a\xf7\x10\x03")
    return out


def build_ddo_phase3_charselect(
    session: TurbineSession,
    data_dir: Path = DEFAULT_DATA_DIR,
    db_path: Optional[Path] = None,
    store_url: str = "http://127.0.0.1:8080/store/",
) -> list[bytes]:
    """Build live-verified DDO 2026 Phase 3 (`seq 8..19`, `#00038..#00049`):
    12-fragment `81 07` World Config blob + Token #4 + `37` Subscription + `36` Account Object!
    """
    acct = session.subscription or "DDO_OFFLINE_SUB"
    client_ip = session.endpoint[0] or "127.0.0.1"
    cfg_path = data_dir / "world_config_8107.bin"
    world_cfg_bytes = cfg_path.read_bytes() if cfg_path.exists() else b"\x00" * 16
    if store_url:
        world_cfg_bytes = patch_world_config_store_url(world_cfg_bytes, store_url=store_url)
    roster_db_path = db_path if db_path is not None else _db_for(data_dir)

    frags = build_multi_fragment_chunks(
        opcode=b"\x81\x07",
        payload=world_cfg_bytes,
        msg_id=1,
        channel_byte=0x09,
        chunk_size=436,
    )
    packets: list[bytes] = []
    # Send fragments 0..N-2 individually
    for frag in frags[:-1]:
        packets.append(session.pack_multi_data([frag]))

    # Final packet packs the last world-config fragment + 2B token + 37 sub + 36 Account Object!
    tok4 = _auth_token_2b(b"\x24\x82\x9F\x01")
    sub37_data = b"\x00\x00\x00\x00\x00" + _encode_turbine_utf16(acct) + (b"\x00" * 12)
    sub37 = build_data_object(b"\x37", sub37_data, channel_byte=0x02, len_bytes=1)

    # Load saved SQLite characters for this account and embed them right inside `0x36`!
    saved = load_roster_characters(acct, db_path=roster_db_path)
    max_id_offset = 0
    char_entries_bytes = bytearray()
    for char_iid, _char_name, roster_blob in saved:
        lo_id = struct.unpack_from("<I", char_iid, 0)[0]
        if lo_id >= 0x000814E0:
            max_id_offset = max(max_id_offset, lo_id - 0x000814E0)
        # Strip leading 1-byte `0x00` RPC prefix from `0x34` blob to get raw CharacterSummary
        char_entries_bytes.extend(roster_blob[1:] if roster_blob[:1] == b"\x00" else roster_blob)
    if max_id_offset >= session.next_char_id:
        session.next_char_id = max_id_offset + 1

    # Live-verified `0x36` Account Object format (exact match to ddo_caster_gameplay.pcapng #00033!):
    #   [0x00 RPC prefix][uint32 LE num_chars][CharacterSummary * num_chars][packed_uint prop_count][Account props]
    # When saved characters exist, also include `0x7F6A` (LastPlayedCharacterIID) so Character Select
    # immediately highlights the most recent character on the 3D pedestal!
    billing_roles_wire = _account_billing_roles(acct, build_all_unlocked_billing_roles(db_path=_db_for(data_dir)), _db_for(data_dir))
    acct_prop_count = 9 if saved else 8
    last_played_prop = (b"\x7F\x6A" + saved[-1][0][:8]) if saved else b""
    acct36_data = (
        b"\x00"
        + struct.pack("<I", len(saved))
        + bytes(char_entries_bytes)
        + encode_packed_uint(acct_prop_count)
        + bytes.fromhex("80a541001000") + bytes([_account_type(acct, _db_for(data_dir))])  # 0x100041A5 AccountType (1 = VIP)
        + b"\x06\xF6" + billing_roles_wire  # Account_BillingRoles (ALL races/classes/archetypes/iconics/packs!)
        + last_played_prop                 # 0x7F6A LastPlayedCharacterIID (when saved chars exist)
        + b"\x08\x02\x01" + _encode_turbine_utf16(acct) + b"\x01\x00\x00\x00\x00"  # Account_GameAccountName
        + bytes.fromhex(
            "07f903000000"
            "07fa0207f73207f80002"
            "07fa0207f70007f81001"
            "07fa0207f76407f80001"
        )  # Account_NumCharactersAllowedForType (50 normal, 0 bonus, 100 admin)
        + bytes.fromhex("069a0001")        # Account_ClientLanguage = 1
        + b"\x06\xF3\x01" + _encode_turbine_utf16(acct) + b"\x01\x00\x00\x00\x00"  # Account_BillingName
        + b"\x09\x19\x01" + _encode_turbine_utf16(client_ip) + b"\x01\x00\x00\x00\x00"  # Account_IPAddr
        + bytes.fromhex("809962001000")    # 0x10006299 Account_IsNew = False
    )

    if len(acct36_data) <= 400:
        acct36 = build_ddo_1byte_large_object(0x36, acct36_data, channel_byte=0x02)
        packets.append(session.pack_multi_data([frags[-1], tok4, sub37, acct36]))
    else:
        packets.append(session.pack_multi_data([frags[-1], tok4, sub37]))
        msg_id = session.next_roster_msg_id
        session.next_roster_msg_id += 1
        acct36_frags = build_multi_fragment_chunks(
            opcode=b"\x36",
            payload=acct36_data,
            msg_id=msg_id,
            channel_byte=0x02,
            chunk_size=436,
        )
        for afrag in acct36_frags:
            packets.append(session.pack_multi_data([afrag]))
    return packets


def build_saved_roster_packets(
    session: TurbineSession,
    data_dir: Path = DEFAULT_DATA_DIR,
) -> list[bytes]:
    """Build `81 0E (0x7F6A)` + `0x34` packets for all saved characters in SQLite.

    Sent once the client mounts 3D Character Select and sends `0x8106` (Ready)!
    """
    acct = session.subscription or "DDO_OFFLINE_SUB"
    saved = load_roster_characters(acct, db_path=_db_for(data_dir))
    packets: list[bytes] = []
    max_id_offset = 0
    for char_iid, char_name, roster_blob in saved:
        lo_id = struct.unpack_from("<I", char_iid, 0)[0]
        if lo_id >= 0x000814E0:
            max_id_offset = max(max_id_offset, lo_id - 0x000814E0)
        msg_id = session.next_roster_msg_id
        session.next_roster_msg_id += 1
        packets.extend(
            build_ddo_character_roster_packets(
                session,
                char_name=char_name,
                char_iid=char_iid,
                msg_id=msg_id,
                roster_payload=roster_blob,
                data_dir=data_dir,
            )
        )
    if max_id_offset >= session.next_char_id:
        session.next_char_id = max_id_offset + 1
    return packets


def build_ddo_character_roster_packets(
    session: TurbineSession,
    char_name: str,
    char_iid: bytes = bytes.fromhex("e014080000002a02"),
    msg_id: int = 2,
    spec: Optional[CreatedCharacterSpec] = None,
    roster_payload: Optional[bytes] = None,
    data_dir: Path = DEFAULT_DATA_DIR,
) -> list[bytes]:
    """Build live-verified DDO 2026 Character Roster reply (`#00738` + `#00740..#00742`).

    When `spec` is supplied (parsed from C->S `0x21`), dynamically builds a genuine
    `0x34` Character Roster payload with the character's exact Race, Class, Gender,
    Entity DID, Appearance meshes & colors, Stats, and Name! Otherwise uses `roster_payload`
    (from SQLite) or falls back to patching `data/char_roster_template_34.bin`.
    """
    if roster_payload is not None:
        raw = roster_payload
    elif spec is not None:
        raw = build_character_roster_34_payload(spec, char_iid=char_iid)
    else:
        tmpl_path = data_dir / "char_roster_template_34.bin"
        if not tmpl_path.exists():
            return []
        raw = tmpl_path.read_bytes()

        # Replace 8-byte IID at offset 0x01..0x09 (after leading 0x00)
        old_iid = bytes.fromhex("e014080000002a02")
        raw = raw.replace(old_iid, char_iid[:8])

        # Replace length-prefixed UTF-16LE "Litefoot [M]" and "Litefoot"
        clean = (char_name.strip() or "Hero")[:20]
        old_full = _encode_turbine_utf16("Litefoot [M]")
        new_full = _encode_turbine_utf16(f"{clean} [M]")
        raw = raw.replace(old_full, new_full)

        old_short = _encode_turbine_utf16("Litefoot")
        new_short = _encode_turbine_utf16(clean)
        raw = raw.replace(old_short, new_short)

    packets: list[bytes] = []
    # First send 81 0E property 0x7F6A = char_iid (#00738)
    packets.append(session.pack_multi_data([_prop_810e(b"\x00\x7F\x6A" + char_iid[:8])]))
    # Then send multi-fragment `34` Character Roster entry (#00740..#00742)
    frags = build_multi_fragment_chunks(
        opcode=b"\x34",
        payload=raw,
        msg_id=msg_id,
        channel_byte=0x02,
        chunk_size=436,
    )
    for frag in frags:
        packets.append(session.pack_multi_data([frag]))
    return packets


def build_chat_init_packet(session: TurbineSession) -> bytes:
    """Build live-verified DDO 2026 Chat `:2900` init packet (`#00027`, `seq=2`, `81 25`)."""
    hdr = bytes.fromhex("020000000000170400000000000681250500")
    obj = build_raw_object(hdr, b"\x00\x00\x00\x00\x00")
    return session.pack_multi_data([obj], include_server_time=True)


# Sent by the live chat server right after login (2026-12 live capture, t=183.7 s), before any
# keepalive: `81 2c` (17 B) and `81 3a` (13 B). Exact bytes from the capture.
CHAT_SETUP_OBJECTS = (
    ("01001704000000000006812c1100", "000c0000000000000005000000ffffffff"),
    ("01001704000000000006813a0d00", "000d0000000000000000000000"),
)


def build_chat_setup_packet(session: TurbineSession) -> bytes:
    """Build the live chat server's post-login setup messages (`81 2c` + `81 3a`) in one packet."""
    objs = [build_raw_object(bytes.fromhex(h), bytes.fromhex(d)) for h, d in CHAT_SETUP_OBJECTS]
    return session.pack_multi_data(objs)


def build_chat_keepalive_pong(session: TurbineSession, ping_counter_le4: bytes) -> bytes:
    """Build live-verified DDO 2026 Chat `:2900` keepalive pong (`81 34`, matching `#00092`)."""
    hdr = bytes.fromhex("0100170400000000000681340900")
    data = b"\x00" + ping_counter_le4[:4] + bytes.fromhex("21a00480")
    obj = build_raw_object(hdr, data)
    return session.pack_multi_data([obj])

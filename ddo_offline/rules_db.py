"""SQLite storage for DDO Offline rules data, DID mappings, and local characters."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Optional

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS game_entities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category TEXT NOT NULL,          -- feat, spell, item, race, class, enhancement, skill, destiny
    name TEXT NOT NULL,
    source_file TEXT NOT NULL,
    description TEXT DEFAULT '',
    attributes_json TEXT NOT NULL DEFAULT '{}',
    dat_did INTEGER,                 -- Optional linked Turbine .dat Data ID
    UNIQUE(category, name)
);

CREATE INDEX IF NOT EXISTS idx_game_entities_category ON game_entities(category);
CREATE INDEX IF NOT EXISTS idx_game_entities_name ON game_entities(name);

CREATE TABLE IF NOT EXISTS dat_index (
    archive_name TEXT NOT NULL,
    did INTEGER NOT NULL,
    offset INTEGER NOT NULL,
    size INTEGER NOT NULL,
    flags INTEGER NOT NULL DEFAULT 0,
    sample_text TEXT DEFAULT '',
    PRIMARY KEY (archive_name, did)
);

CREATE TABLE IF NOT EXISTS ddo_properties (
    prop_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    data_type INTEGER NOT NULL DEFAULT 0,
    type_name TEXT NOT NULL DEFAULT '',
    group_id INTEGER NOT NULL DEFAULT 0,
    usage_scope INTEGER NOT NULL DEFAULT 0,
    enum_did INTEGER NOT NULL DEFAULT 0,
    flags INTEGER NOT NULL DEFAULT 0,
    children_json TEXT NOT NULL DEFAULT '[]'
);

CREATE INDEX IF NOT EXISTS idx_ddo_properties_name ON ddo_properties(name);

CREATE TABLE IF NOT EXISTS localized_strings (
    table_did INTEGER NOT NULL,
    token_id INTEGER NOT NULL,
    text TEXT NOT NULL,
    PRIMARY KEY (table_did, token_id)
);

CREATE INDEX IF NOT EXISTS idx_localized_strings_text ON localized_strings(text);

CREATE TABLE IF NOT EXISTS ddo_enums (
    enum_did INTEGER NOT NULL,
    value_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    PRIMARY KEY (enum_did, value_id)
);

CREATE INDEX IF NOT EXISTS idx_ddo_enums_name ON ddo_enums(name);

CREATE TABLE IF NOT EXISTS characters (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_name TEXT NOT NULL,
    name TEXT NOT NULL UNIQUE,
    race TEXT NOT NULL DEFAULT 'Human',
    primary_class TEXT NOT NULL DEFAULT 'Fighter',
    level INTEGER NOT NULL DEFAULT 1,
    zone_id INTEGER NOT NULL DEFAULT 0,
    pos_x REAL NOT NULL DEFAULT 0.0,
    pos_y REAL NOT NULL DEFAULT 0.0,
    pos_z REAL NOT NULL DEFAULT 0.0,
    build_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""


class OfflineRulesDB:
    """Thin wrapper over SQLite for offline rules, .dat DID indexes, and characters."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA_SQL)
        self._migrate_schema()
        self.conn.commit()

    def _migrate_schema(self) -> None:
        cols = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(ddo_properties)").fetchall()
        }
        migrations = [
            ("data_type", "INTEGER NOT NULL DEFAULT 0"),
            ("type_name", "TEXT NOT NULL DEFAULT ''"),
            ("group_id", "INTEGER NOT NULL DEFAULT 0"),
            ("usage_scope", "INTEGER NOT NULL DEFAULT 0"),
            ("enum_did", "INTEGER NOT NULL DEFAULT 0"),
            ("flags", "INTEGER NOT NULL DEFAULT 0"),
            ("children_json", "TEXT NOT NULL DEFAULT '[]'"),
        ]
        for col, ddl in migrations:
            if col not in cols:
                self.conn.execute(f"ALTER TABLE ddo_properties ADD COLUMN {col} {ddl}")

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "OfflineRulesDB":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def upsert_entity(
        self,
        category: str,
        name: str,
        source_file: str,
        description: str = "",
        attributes: Optional[dict[str, Any]] = None,
        dat_did: Optional[int] = None,
    ) -> None:
        attrs_json = json.dumps(attributes or {}, ensure_ascii=False)
        self.conn.execute(
            """
            INSERT INTO game_entities (category, name, source_file, description, attributes_json, dat_did)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(category, name) DO UPDATE SET
                source_file = excluded.source_file,
                description = excluded.description,
                attributes_json = excluded.attributes_json,
                dat_did = COALESCE(excluded.dat_did, game_entities.dat_did)
            """,
            (category, name, source_file, description, attrs_json, dat_did),
        )

    def upsert_dat_entry(
        self,
        archive_name: str,
        did: int,
        offset: int,
        size: int,
        flags: int = 0,
        sample_text: str = "",
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO dat_index (archive_name, did, offset, size, flags, sample_text)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(archive_name, did) DO UPDATE SET
                offset = excluded.offset,
                size = excluded.size,
                flags = excluded.flags,
                sample_text = excluded.sample_text
            """,
            (archive_name, did, offset, size, flags, sample_text),
        )

    def create_character(
        self,
        account_name: str,
        name: str,
        race: str = "Human",
        primary_class: str = "Fighter",
        level: int = 1,
        build: Optional[dict[str, Any]] = None,
    ) -> int:
        cur = self.conn.execute(
            """
            INSERT INTO characters (account_name, name, race, primary_class, level, build_json)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (account_name, name, race, primary_class, level, json.dumps(build or {})),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def list_characters(self, account_name: Optional[str] = None) -> list[dict[str, Any]]:
        if account_name:
            rows = self.conn.execute(
                "SELECT * FROM characters WHERE account_name = ? ORDER BY id",
                (account_name,),
            ).fetchall()
        else:
            rows = self.conn.execute("SELECT * FROM characters ORDER BY id").fetchall()
        return [dict(r) for r in rows]

    def category_counts(self) -> dict[str, int]:
        rows = self.conn.execute(
            "SELECT category, COUNT(*) AS cnt FROM game_entities GROUP BY category ORDER BY category"
        ).fetchall()
        return {row["category"]: int(row["cnt"]) for row in rows}

    def dat_counts(self) -> dict[str, int]:
        rows = self.conn.execute(
            "SELECT archive_name, COUNT(*) AS cnt FROM dat_index GROUP BY archive_name ORDER BY archive_name"
        ).fetchall()
        return {row["archive_name"]: int(row["cnt"]) for row in rows}

    def bulk_upsert_properties(self, props: dict[int, str]) -> int:
        self.conn.executemany(
            """
            INSERT INTO ddo_properties (prop_id, name) VALUES (?, ?)
            ON CONFLICT(prop_id) DO UPDATE SET name = excluded.name
            """,
            list(props.items()),
        )
        self.conn.commit()
        return len(props)

    def bulk_upsert_property_definitions(self, defs: dict[int, Any]) -> int:
        rows = [
            (
                d.prop_id,
                d.name,
                d.data_type,
                d.type_name,
                d.group_id,
                d.usage_scope,
                d.enum_did,
                d.flags,
                json.dumps(d.children),
            )
            for d in defs.values()
        ]
        self.conn.executemany(
            """
            INSERT INTO ddo_properties
                (prop_id, name, data_type, type_name, group_id, usage_scope, enum_did, flags, children_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(prop_id) DO UPDATE SET
                name = excluded.name,
                data_type = excluded.data_type,
                type_name = excluded.type_name,
                group_id = excluded.group_id,
                usage_scope = excluded.usage_scope,
                enum_did = excluded.enum_did,
                flags = excluded.flags,
                children_json = excluded.children_json
            """,
            rows,
        )
        self.conn.commit()
        return len(rows)

    def property_count(self) -> int:
        row = self.conn.execute("SELECT COUNT(*) AS cnt FROM ddo_properties").fetchone()
        return int(row["cnt"]) if row else 0

    def search_properties(self, query: str, limit: int = 50) -> list[dict[str, Any]]:
        q = query.strip()
        if q.lower().startswith("0x"):
            try:
                pid = int(q, 16)
                rows = self.conn.execute(
                    """
                    SELECT prop_id, name, data_type, type_name, group_id, usage_scope, enum_did, flags, children_json
                    FROM ddo_properties WHERE prop_id = ? LIMIT ?
                    """,
                    (pid, limit),
                ).fetchall()
                return [dict(r) for r in rows]
            except ValueError:
                pass
        like = f"%{q}%"
        rows = self.conn.execute(
            """
            SELECT prop_id, name, data_type, type_name, group_id, usage_scope, enum_did, flags, children_json
            FROM ddo_properties WHERE name LIKE ? ORDER BY prop_id LIMIT ?
            """,
            (like, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def bulk_upsert_strings(self, rows: list[tuple[int, int, str]]) -> int:
        self.conn.executemany(
            """
            INSERT INTO localized_strings (table_did, token_id, text) VALUES (?, ?, ?)
            ON CONFLICT(table_did, token_id) DO UPDATE SET text = excluded.text
            """,
            rows,
        )
        self.conn.commit()
        return len(rows)

    def string_count(self) -> int:
        row = self.conn.execute("SELECT COUNT(*) AS cnt FROM localized_strings").fetchone()
        return int(row["cnt"]) if row else 0

    def search_strings(self, query: str, limit: int = 30) -> list[dict[str, Any]]:
        like = f"%{query}%"
        rows = self.conn.execute(
            """
            SELECT table_did, token_id, text
            FROM localized_strings WHERE text LIKE ? ORDER BY table_did, token_id LIMIT ?
            """,
            (like, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def bulk_upsert_enums(self, rows: list[tuple[int, int, str]]) -> int:
        self.conn.executemany(
            """
            INSERT INTO ddo_enums (enum_did, value_id, name) VALUES (?, ?, ?)
            ON CONFLICT(enum_did, value_id) DO UPDATE SET name = excluded.name
            """,
            rows,
        )
        self.conn.commit()
        return len(rows)

    def enum_count(self) -> int:
        row = self.conn.execute("SELECT COUNT(*) AS cnt FROM ddo_enums").fetchone()
        return int(row["cnt"]) if row else 0

    def search_enums(self, query: str, limit: int = 40) -> list[dict[str, Any]]:
        q = query.strip()
        if q.lower().startswith("0x"):
            try:
                did = int(q, 16)
                rows = self.conn.execute(
                    "SELECT enum_did, value_id, name FROM ddo_enums WHERE enum_did = ? ORDER BY value_id LIMIT ?",
                    (did, limit),
                ).fetchall()
                return [dict(r) for r in rows]
            except ValueError:
                pass
        like = f"%{q}%"
        rows = self.conn.execute(
            "SELECT enum_did, value_id, name FROM ddo_enums WHERE name LIKE ? ORDER BY enum_did, value_id LIMIT ?",
            (like, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def search_entities(
        self, query: str, category: Optional[str] = None, limit: int = 25
    ) -> list[dict[str, Any]]:
        like = f"%{query}%"
        if category:
            rows = self.conn.execute(
                """
                SELECT category, name, description, dat_did, source_file, attributes_json
                FROM game_entities
                WHERE category = ? AND (name LIKE ? OR description LIKE ?)
                ORDER BY name LIMIT ?
                """,
                (category, like, like, limit),
            ).fetchall()
        else:
            rows = self.conn.execute(
                """
                SELECT category, name, description, dat_did, source_file, attributes_json
                FROM game_entities
                WHERE name LIKE ? OR description LIKE ?
                ORDER BY category, name LIMIT ?
                """,
                (like, like, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def commit(self) -> None:
        self.conn.commit()

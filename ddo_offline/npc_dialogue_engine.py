"""Universal Native NPC Dialogue Engine (`0x8573/0x06`) for DDO Offline.

Uses official English client string tokens from `ddo_offline.db` (`localized_strings`)
and `dialogue_builder.build_show_dialogue_body` so Bankers, Vendors, Class Trainers,
Healers/Spirit Binders, Quest Givers, and ambient named NPCs open real clickable
native DDO dialogue windows — with click side-effects wired back to the live server!
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .config import default_db_path
from .dialogue_builder import Option, build_show_dialogue_body

# Verified reusable client string tokens from `data/ddo_offline.db` (`localized_strings`).
TOK_CLOSE = (0x05F8D0DE, 0x250002F9)      # "Close Window."
TOK_YES = (0x00AFAC94, 0x25000010)        # "Yes"
TOK_NO = (0x00E07E69, 0x25000010)         # "No"
TOK_ACCEPT = (0x0DB3D632, 0x250125C5)     # "I accept. Wish me luck."
TOK_TELL_MORE = (0x0DB3D631, 0x25028196)  # "Tell me more."
TOK_SHOW_ITEMS = (0x0F93FC02, 0x25003B3C) # "Show me the items!"
TOK_BANK = (0x0D3F7415, 0x2500000B)       # "Bank"
TOK_REPAIR = (0x048C2BA2, 0x25000021)     # "Repair"
TOK_HEAL = (0x02F5DC55, 0x25015E55)       # "Heal"
TOK_TRAIN = (0x07DFAF4E, 0x25000023)      # "Train"
TOK_UNTRAIN = (0x0073301E, 0x25000023)    # "Untrain"
TOK_FAREWELL = (0x08C179EC, 0x2502A70A)   # "Farewell"
TOK_CONTINUE = (0x00C97E63, 0x2500935B)   # "(continue)"

_DEFAULT_GREETING = TOK_CONTINUE
_TOKEN_CACHE: dict[tuple[str, str], Optional[tuple[int, int]]] = {}


def lookup_npc_string_token(query: str, db_path: Optional[Path] = None) -> Optional[tuple[int, int]]:
    """Find an official client `(token_id, table_did)` matching `query` in `localized_strings`."""
    q = (query or "").strip()
    if not q:
        return None
    path = Path(db_path) if db_path is not None else default_db_path()
    key = (str(path.resolve()) if path.exists() else "", q.lower())
    if key in _TOKEN_CACHE:
        return _TOKEN_CACHE[key]
    found: Optional[tuple[int, int]] = None
    if path.exists():
        try:
            conn = sqlite3.connect(str(path))
            try:
                row = conn.execute(
                    "SELECT token_id, table_did FROM localized_strings WHERE text LIKE ? "
                    "ORDER BY length(text) ASC LIMIT 1",
                    (f"%{q}%",),
                ).fetchone()
                if row is not None:
                    found = (int(row[0]), int(row[1]))
            finally:
                conn.close()
        except sqlite3.Error:
            found = None
    _TOKEN_CACHE[key] = found
    return found


@dataclass
class DialogueNodeSpec:
    line: tuple[int, int]
    options: list[tuple[tuple[int, int], int, bool, Optional[str], Optional[str]]] = field(default_factory=list)
    # Each option tuple: (token_pair, value, closes, next_node_key, action_tag)


@dataclass
class DynamicNpcConversation:
    """Stateful native `0x8573/0x06` dialogue compatible with `session.npc_conversation`."""

    npc_iid: bytes
    npc_name: str
    service_kind: str
    name_token: tuple[int, int]
    nodes: dict[str, DialogueNodeSpec]
    current_key: Optional[str] = "root"
    last_action: Optional[str] = None
    _ids: int = 0x00700000

    def _render_node(self, node_key: str) -> Optional[bytes]:
        spec = self.nodes.get(node_key)
        if spec is None:
            return None
        opts: list[Option] = []
        for tok, val, _closes, _nxt, _act in spec.options:
            # DDO's dialogue UI requires `dialog=29` (closes=False, order >= 1) for selectable
            # action buttons; only the final exit button (value < 0) uses `dialog=7` (closes=True).
            opts.append(Option(tok[0], tok[1], val, closes=(val < 0)))
        ids = iter(range(self._ids, self._ids + 64))
        self._ids += 64
        return build_show_dialogue_body(self.npc_iid, self.name_token, spec.line, opts, ids=ids)

    def start(self) -> Optional[bytes]:
        self.current_key = "root"
        self.last_action = None
        return self._render_node("root")

    def choose(self, value: int) -> Optional[bytes]:
        self.last_action = None
        if self.current_key is None or value < 0:
            self.current_key = None
            return None
        spec = self.nodes.get(self.current_key)
        if spec is None:
            self.current_key = None
            return None
        for _tok, opt_val, closes, next_key, action_tag in spec.options:
            if opt_val == value:
                self.last_action = action_tag
                if closes or not next_key or next_key not in self.nodes:
                    self.current_key = None
                    return None
                self.current_key = next_key
                return self._render_node(next_key)
        self.current_key = None
        return None


def build_service_conversation(
    npc_iid: bytes,
    npc_name: str,
    service_kind: str,
    *,
    quest_key: Optional[str] = None,
    quest_completed: bool = False,
    db_path: Optional[Path] = None,
) -> DynamicNpcConversation:
    """Build a native clickable `0x8573/0x06` dialogue tree for any NPC service role."""
    clean = (npc_name or "Villager").strip()
    name_tok = lookup_npc_string_token(clean, db_path) or _DEFAULT_GREETING
    kind = (service_kind or "ambient").strip().lower()

    if kind == "banker":
        line = lookup_npc_string_token("Bank", db_path) or TOK_BANK
        nodes = {
            "root": DialogueNodeSpec(
                line=line,
                options=[
                    (TOK_BANK, 0, True, None, "open_bank"),
                    (TOK_FAREWELL, -1, True, None, None),
                ],
            )
        }
    elif kind == "vendor":
        line = lookup_npc_string_token("Show me the items!", db_path) or TOK_SHOW_ITEMS
        nodes = {
            "root": DialogueNodeSpec(
                line=line,
                options=[
                    (TOK_SHOW_ITEMS, 0, True, None, "open_shop"),
                    (TOK_REPAIR, 1, True, None, "repair"),
                    (TOK_FAREWELL, -1, True, None, None),
                ],
            )
        }
    elif kind == "trainer":
        line = lookup_npc_string_token("Train", db_path) or TOK_TRAIN
        nodes = {
            "root": DialogueNodeSpec(
                line=line,
                options=[
                    (TOK_TRAIN, 0, True, None, "levelup"),
                    (TOK_UNTRAIN, 1, True, None, "resetap"),
                    (TOK_FAREWELL, -1, True, None, None),
                ],
            )
        }
    elif kind == "healer":
        line = lookup_npc_string_token("Heal", db_path) or TOK_HEAL
        nodes = {
            "root": DialogueNodeSpec(
                line=line,
                options=[
                    (TOK_HEAL, 0, True, None, "heal_and_bind"),
                    (TOK_FAREWELL, -1, True, None, None),
                ],
            )
        }
    elif kind == "quest_giver":
        qk = quest_key or clean.lower().replace(" ", "_")
        q_line = lookup_npc_string_token(qk.replace("_", " "), db_path) or lookup_npc_string_token(clean, db_path) or _DEFAULT_GREETING
        more_line = lookup_npc_string_token(f"Repeat the {qk.replace('_', ' ')}", db_path) or q_line
        accept_action = f"reward:{qk}" if quest_completed else f"bestow:{qk}"
        nodes = {
            "root": DialogueNodeSpec(
                line=q_line,
                options=[
                    (TOK_ACCEPT, 0, True, None, accept_action),
                    (TOK_TELL_MORE, 1, False, "details", None),
                    (TOK_FAREWELL, -1, True, None, None),
                ],
            ),
            "details": DialogueNodeSpec(
                line=more_line,
                options=[
                    (TOK_ACCEPT, 0, True, None, accept_action),
                    (TOK_FAREWELL, -1, True, None, None),
                ],
            ),
        }
    else:
        line = lookup_npc_string_token(clean, db_path) or TOK_CONTINUE
        nodes = {
            "root": DialogueNodeSpec(
                line=line,
                options=[
                    (TOK_CONTINUE, 0, True, None, None),
                    (TOK_FAREWELL, -1, True, None, None),
                ],
            )
        }

    return DynamicNpcConversation(
        npc_iid=npc_iid[:8],
        npc_name=clean,
        service_kind=kind,
        name_token=name_tok,
        nodes=nodes,
    )

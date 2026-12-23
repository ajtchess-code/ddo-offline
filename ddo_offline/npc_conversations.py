"""NPC conversations driven by the client's own dialogue graphs (0x0c records).

A conversation graph (see script_graphs.py) is a tree of Conversation nodes (`DialogText`,
`EndText`) whose response ports (`ResponseText`, `Order`) lead, through labels, gotos, game
callbacks and switches, to the next Conversation node. This module walks that tree live:

- `start()` shows the first Conversation node: its line and its responses in `Order`, plus a
  closing option (value -1, dialog 7) labelled with the node's `EndText` when it has one;
- `choose(value)` follows the clicked response to the next Conversation node (taking the first
  branch of switches, resolving `Goto` to the `Label` of the same name and `Goto_Root` to the
  root), or ends the conversation.

Game-callback side effects (charging gold, healing, banking) aren't run; the text and the menu
are the client's own. No client record says which NPC uses which graph, so `NPC_GRAPHS` maps NPC
templates to graphs by hand (our own table, built from what the graphs say and who says it).
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .dialogue_builder import Option, build_show_dialogue_body

# NPC template -> conversation graph (authored here).
NPC_GRAPHS: dict[int, int] = {
    0x70002903: 0x0C00215E,  # Brother Augustus, Church of the Silver Flame: healing services
}
CLOSE_LABEL = (0x05F8D0DE, 0x250002F9)  # "Close Window."


def _walk_to_conversation(node: dict, labels: dict[str, dict], root: dict, depth: int = 0) -> Optional[dict]:
    if depth > 40 or node is None:
        return None
    cls = node["cls"]
    if cls == "ConversationScriptNode":
        return node
    if cls == "GotoScriptNode":
        target = labels.get(node["fields"].get("Name", ""))
        return _walk_to_conversation(target, labels, root, depth + 1) if target else None
    if cls == "ScriptletParameterScriptNode" and node["fields"].get("ParameterName") == "Goto_Root":
        return root
    for port in node["ports"]:
        for t in port["targets"]:
            found = _walk_to_conversation(t, labels, root, depth + 1)
            if found is not None:
                return found
    return None


def _index(graph: dict) -> tuple[dict[str, dict], Optional[dict]]:
    labels: dict[str, dict] = {}
    first_conv: list[dict] = []

    def visit(nd: dict) -> None:
        if nd["cls"] == "LabelScriptNode":
            labels.setdefault(nd["fields"].get("Name", ""), nd)
        if nd["cls"] == "ConversationScriptNode" and not first_conv:
            first_conv.append(nd)
        for port in nd["ports"]:
            for t in port["targets"]:
                visit(t)

    for r in graph["roots"]:
        visit(r)
    return labels, (first_conv[0] if first_conv else None)


def _si(v: Any) -> Optional[tuple[int, int]]:
    if isinstance(v, dict) and "token_id" in v:
        return int(v["token_id"], 16), int(v["table_did"], 16)
    return None


@dataclass
class Conversation:
    graph: dict
    npc_iid: bytes
    name: tuple[int, int]
    labels: dict = field(default_factory=dict)
    root: Optional[dict] = None
    current: Optional[dict] = None
    _ids: int = 0x00600000

    def __post_init__(self) -> None:
        self.labels, self.root = _index(self.graph)

    def _responses(self, node: dict) -> list[dict]:
        ports = [p for p in node["ports"] if p["cls"] == "ResponseScriptPort" and _si(p["fields"].get("ResponseText"))]
        return sorted(ports, key=lambda p: p["fields"].get("Order", 0))

    def _body(self, node: dict) -> Optional[bytes]:
        line = _si(node["fields"].get("DialogText"))
        if line is None:
            return None
        opts = [Option(*_si(p["fields"]["ResponseText"]), k) for k, p in enumerate(self._responses(node))]
        end = _si(node["fields"].get("EndText")) or CLOSE_LABEL
        opts.append(Option(end[0], end[1], -1, closes=True))
        ids = iter(range(self._ids, self._ids + 64))
        self._ids += 64
        return build_show_dialogue_body(self.npc_iid, self.name, line, opts, ids=ids)

    def start(self) -> Optional[bytes]:
        self.current = self.root
        return self._body(self.root) if self.root else None

    def choose(self, value: int) -> Optional[bytes]:
        """Body of the next dialogue, or None when the conversation ends."""
        if self.current is None or value < 0:
            self.current = None
            return None
        responses = self._responses(self.current)
        if value >= len(responses):
            self.current = None
            return None
        nxt = None
        for t in responses[value]["targets"]:
            nxt = _walk_to_conversation(t, self.labels, self.root)
            if nxt is not None:
                break
        self.current = nxt
        return self._body(nxt) if nxt else None


# ---------------------------------------------------------------------------------------------
# Graphs from the player's files

_DDO_DIR: Optional[Path] = None
_READER = None
_GRAPHS: dict[int, Optional[dict]] = {}


def configure(ddo_dir: Optional[Path]) -> None:
    global _DDO_DIR, _READER
    _DDO_DIR = Path(ddo_dir) if ddo_dir else None
    _READER = None
    _GRAPHS.clear()


def _reader():
    global _READER
    if _READER is None and _DDO_DIR is not None:
        from . import templates
        from .enum_reader import iter_enum_entries
        from .script_graphs import GraphReader
        from .script_schema import extract_schema

        schema = extract_schema(_DDO_DIR / "x64" / "dndclient64.exe")
        types = {v: n for e, v, n in iter_enum_entries(_DDO_DIR / "client_general.dat") if e == 0x230000D7}
        _READER = GraphReader(schema, templates.property_definitions(), types)
    return _READER


def graph(did: int) -> Optional[dict]:
    if did not in _GRAPHS:
        g = None
        reader = _reader()
        if reader is not None:
            import sys

            from .dat_reader import TurbineDatArchive

            sys.setrecursionlimit(max(sys.getrecursionlimit(), 20000))
            try:
                with TurbineDatArchive(_DDO_DIR / "client_gamelogic.dat") as arch:
                    e = arch.find_entry(did)
                    g = reader.parse(arch.read_entry_data(e)) if e else None
            except (OSError, RecursionError, ValueError, struct.error):
                g = None
        _GRAPHS[did] = g
    return _GRAPHS[did]


def conversation_for(npc_template: int, npc_iid: bytes, name: Optional[tuple[int, int]]) -> Optional[Conversation]:
    gid = NPC_GRAPHS.get(npc_template)
    if not gid or name is None:
        return None
    g = graph(gid)
    return Conversation(g, npc_iid, name) if g else None


_AUTO_GRAPHS: dict[str, int] = {}
_AUTO_INDEX_BUILT: bool = False


def build_npc_graph_index(ddo_dir: Optional[Path] = None, max_scan: int = 800) -> dict[str, int]:
    """Scan `client_gamelogic.dat` `0x0C` conversation graphs and index them by normalized NPC name."""
    global _AUTO_INDEX_BUILT
    root = Path(ddo_dir) if ddo_dir is not None else _DDO_DIR
    if root is None:
        return dict(_AUTO_GRAPHS)
    gl_path = root / "client_gamelogic.dat"
    loc_path = root / "client_local_English.dat"
    if not gl_path.exists() or not loc_path.exists():
        return dict(_AUTO_GRAPHS)
    from .dat_reader import TurbineDatArchive
    from .gamelogic_records import dialogue_flow
    from .starter_weapons import _LocalStrings

    try:
        with TurbineDatArchive(gl_path) as gl, _LocalStrings(loc_path) as strings:
            class _Lookup(dict):
                def get(self, key, default=None):
                    tab, tok = key
                    return strings.resolve(tab, tok) or default

            lookup = _Lookup()
            scanned = 0
            for entry in gl.iter_entries():
                if (entry.did >> 24) != 0x0C:
                    continue
                scanned += 1
                if scanned > max_scan:
                    break
                try:
                    raw = gl.read_entry_data(entry, decompress=True)
                    flow = dialogue_flow(raw, lookup)
                except Exception:
                    continue
                if not flow:
                    continue
                first_text = " ".join(txt for _k, txt in flow[:2]).lower()
                for word_key in first_text.split():
                    if len(word_key) >= 6:
                        _AUTO_GRAPHS.setdefault(word_key, entry.did)
        _AUTO_INDEX_BUILT = True
    except Exception:
        pass
    return dict(_AUTO_GRAPHS)


def find_graph_for_npc(npc_template: int, npc_name: str = "") -> Optional[int]:
    """Resolve an NPC's `0x0C` conversation graph DID (explicit map first, then auto-matched index)."""
    if npc_template in NPC_GRAPHS:
        return NPC_GRAPHS[npc_template]
    clean = (npc_name or "").split("[")[0].strip().lower()
    if not clean:
        return None
    if not _AUTO_INDEX_BUILT and _DDO_DIR is not None:
        build_npc_graph_index(_DDO_DIR)
    if clean in _AUTO_GRAPHS:
        return _AUTO_GRAPHS[clean]
    for tok in clean.split():
        if len(tok) >= 6 and tok in _AUTO_GRAPHS:
            return _AUTO_GRAPHS[tok]
    return None


def conversation_for_any(
    npc_template: int,
    npc_iid: bytes,
    name: Optional[tuple[int, int]],
    fallback_name: str = "",
) -> Optional[Conversation]:
    """Return a live client-graph `Conversation` using explicit or auto-matched `0x0C` graphs."""
    gid = find_graph_for_npc(npc_template, fallback_name)
    if not gid or name is None:
        return None
    g = graph(gid)
    return Conversation(g, npc_iid, name) if g else None


_HEALER_WORDS = ("healer", "cleric", "brother ", "sister ", "barkeep", "bartender", "tavern", "innkeeper", "spirit binder")
_TRAINER_WORDS = ("trainer", "master of", "guild", "instructor")
_BANKER_WORDS = ("banker", "kundarak", "bank ", "vault", "teller")


def npc_service_kind(npc_template: int, fallback_name: str = "") -> Optional[str]:
    """Identify an NPC's offline service role (`'vendor'`, `'banker'`, `'healer'`, `'trainer'`, `'quest_giver'`)."""
    from . import templates
    from .quest_rewards import QUEST_BY_BESTOWER
    from .vendors import vendor_for

    v = vendor_for(npc_template)
    if v is not None and v.stock:
        return "vendor"
    props = templates.template_properties(npc_template) or {}
    nm = templates.resolve_string(props.get("Name")) or fallback_name or ""
    low = nm.lower()
    if any(w in low for w in _BANKER_WORDS) or props.get("Inventory_MaxShopSlots"):
        return "banker"
    if any(w in low for w in _HEALER_WORDS):
        return "healer"
    if any(w in low for w in _TRAINER_WORDS):
        return "trainer"
    if npc_template in QUEST_BY_BESTOWER:
        return "quest_giver"
    return None


def dialogue_flow_lines(graph_did: int) -> list[tuple[str, str]]:
    """Clean-room fallback: read `(kind, text)` flow of a 0x0C graph directly from DAT files
    using `gamelogic_records.dialogue_flow` without needing dndclient64.exe."""
    if _DDO_DIR is None or (graph_did >> 24) != 0x0C:
        return []
    from .dat_reader import TurbineDatArchive
    from .gamelogic_records import dialogue_flow
    from .starter_weapons import _LocalStrings

    gl_path = _DDO_DIR / "client_gamelogic.dat"
    loc_path = _DDO_DIR / "client_local_English.dat"
    if not gl_path.exists() or not loc_path.exists():
        return []
    try:
        with TurbineDatArchive(gl_path) as gl, _LocalStrings(loc_path) as strings:
            entry = gl.find_entry(graph_did)
            if entry is None:
                return []
            raw = gl.read_entry_data(entry, decompress=True)

            class _Lookup(dict):
                def get(self, key, default=None):
                    tab, tok = key
                    return strings.resolve(tab, tok) or default

            return dialogue_flow(raw, _Lookup())
    except Exception:
        return []

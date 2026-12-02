"""Find the item IDs for Jeets Shimis' starter-weapon menu in the local client_gamelogic.dat.

Only the "Light Crossbow and Bolts" choice was captured live (items 0x7001580E + 0x700033FB). The
other six weapons are looked up here by name among the game-object templates (0x79xxxxxx) stored
next to the captured crossbow, then saved to data/starter_weapons.json, which the zone server uses
to give the player the weapon they actually picked.

The lookup is self-checking: it first decodes the captured crossbow's own template and refuses to
write anything unless that template's name really mentions a crossbow.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

import struct

from .dat_reader import TurbineDatArchive
from .string_table import parse_string_table_bytes
from .ddo_world_flow import CAPTURED_BOLTS_DID, CAPTURED_CROSSBOW_DID, JEETS_WEAPON_MENU
from .weenie_reader import parse_weenie_properties

# menu name -> (weapon name patterns, ammo name patterns or None)
_SEARCH: dict[str, tuple[tuple[str, ...], Optional[tuple[str, ...]]]] = {
    "Great Axe": (("greataxe",), None),
    "Heavy Mace": (("heavymace",), None),
    "Long Sword": (("longsword",), None),
    "Quarterstaff": (("quarterstaff",), None),
    "Light Crossbow and Bolts": (("lightcrossbow",), ("bolt",)),
    "Longbow and Arrows": (("longbow",), ("arrow",)),
    "Rapier": (("rapier",), None),
}


def _norm(text: str) -> str:
    # Drop grammar tags like "[E]" / "[ps]" that DDO appends to names, then keep letters only.
    return re.sub(r"[^a-z]", "", re.sub(r"\[[^\]]*\]", "", text).lower())


def _strings_in(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings_in(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _strings_in(v)


class _LocalStrings:
    """Resolve `{table_did, token_id}` name references straight from client_local_English.dat.

    The database import missed some string tables (e.g. 0x250104EB, which holds item names), so
    names that the DB can't resolve are read from the game's own string archive here.
    """

    def __init__(self, local_dat: Optional[Path]) -> None:
        self.local_dat = local_dat
        self._archive: Optional[TurbineDatArchive] = None
        self._tables: dict[int, tuple[dict[int, str], bytes]] = {}

    def __enter__(self) -> "_LocalStrings":
        if self.local_dat is not None and self.local_dat.exists():
            self._archive = TurbineDatArchive(self.local_dat)
            self._archive.__enter__()
        return self

    def __exit__(self, *exc: object) -> None:
        if self._archive is not None:
            self._archive.__exit__(None, None, None)

    def _table(self, table_did: int) -> tuple[dict[int, str], bytes]:
        if table_did not in self._tables:
            parsed: dict[int, str] = {}
            raw = b""
            if self._archive is not None:
                entry = self._archive.find_entry(table_did)
                if entry is not None:
                    try:
                        raw = self._archive.read_entry_data(entry, decompress=True)
                        parsed = dict(parse_string_table_bytes(raw))
                    except Exception:
                        pass
            self._tables[table_did] = (parsed, raw)
        return self._tables[table_did]

    def resolve(self, table_did: int, token_id: int) -> Optional[str]:
        parsed, raw = self._table(table_did)
        if token_id in parsed:
            return parsed[token_id]
        # Fallback: locate `<token_id u32><flags u32><num_frags u32><len varint><utf16>` directly.
        key = struct.pack("<I", token_id)
        idx = raw.find(key)
        while idx != -1:
            pos = idx + 12
            if pos < len(raw):
                ln = raw[pos]
                pos += 1
                if ln & 0x80 and pos < len(raw):
                    ln = ((ln & 0x7F) << 8) | raw[pos]
                    pos += 1
                if 0 < ln < 200 and pos + ln * 2 <= len(raw):
                    try:
                        return raw[pos : pos + ln * 2].decode("utf-16-le")
                    except UnicodeDecodeError:
                        pass
            idx = raw.find(key, idx + 1)
        return None


def _names_from_props(props: Any, local: Optional["_LocalStrings"]) -> list[str]:
    out: list[str] = []
    for key in ("Name", "Name_Qualified", "PluralName"):
        v = props.get(key) if isinstance(props, dict) else None
        if isinstance(v, str) and not v.startswith("0x"):
            out.append(v)
        elif isinstance(v, dict):
            if v.get("text"):
                out.append(str(v["text"]))
            elif local is not None and v.get("table_did") and v.get("token_id"):
                try:
                    t = local.resolve(int(v["table_did"], 16), int(v["token_id"], 16))
                except (TypeError, ValueError):
                    t = None
                if t:
                    out.append(t)
    return out


def _template_did(entity_did: int) -> int:
    return 0x79000000 | (entity_did & 0x00FFFFFF)


def _entity_did(template_did: int) -> int:
    return 0x70000000 | (template_did & 0x00FFFFFF)


def find_starter_weapons(
    gamelogic_dat: Path,
    prop_defs: dict,
    string_lookup: dict,
    window: int = 0x1800,
    progress: Optional[Callable[[str], None]] = None,
    local_dat: Optional[Path] = None,
) -> dict[str, Any]:
    """Return {"ok": bool, "message": str, "weapons": {menu name: {"did", "ammo_did", "name"}}}."""
    say = progress or (lambda _m: None)

    with TurbineDatArchive(gamelogic_dat) as archive, _LocalStrings(local_dat) as local:

        def names_of(template_did: int) -> list[str]:
            entry = archive.find_entry(template_did)
            if entry is None:
                return []
            try:
                raw = archive.read_entry_data(entry, decompress=True)
                parsed = parse_weenie_properties(raw, prop_defs, string_lookup)
            except Exception:
                return []
            props = parsed.get("properties", {})
            named = _names_from_props(props, local)
            if named:
                return named
            return [s for s in _strings_in(props) if s and not s.startswith("0x")]

        cross_names = names_of(_template_did(CAPTURED_CROSSBOW_DID))
        if not any("crossbow" in _norm(n) for n in cross_names):
            return {
                "ok": False,
                "message": (
                    f"Self-check failed: template 0x{_template_did(CAPTURED_CROSSBOW_DID):08X} did not decode "
                    f"to a crossbow (got {cross_names[:5]!r}). Not writing anything."
                ),
                "weapons": {},
            }
        say(f"Self-check OK: 0x{_template_did(CAPTURED_CROSSBOW_DID):08X} -> {cross_names[:3]!r}")

        def scan(center_entity_did: int) -> list[tuple[int, list[str]]]:
            found: list[tuple[int, list[str]]] = []
            c = _template_did(center_entity_did)
            for off in range(-window, window + 1):
                did = c + off
                ns = names_of(did)
                if ns:
                    found.append((did, ns))
            return found

        say(f"Scanning {2 * window + 1} templates around the crossbow ...")
        near_weapons = scan(CAPTURED_CROSSBOW_DID)
        say(f"Scanning {2 * window + 1} templates around the bolts ...")
        near_ammo = scan(CAPTURED_BOLTS_DID)

    # Starter gear shares the captured crossbow's naming ("Moldy Light Crossbow"). Only accept
    # candidates with that same prefix; anything else (e.g. "Alchemical Longsword") is a different
    # item that merely shares a weapon type, so it is reported as a near-miss instead of being used.
    cross_norm = _norm(cross_names[0])
    starter_prefix = cross_norm[: cross_norm.find("lightcrossbow")] if "lightcrossbow" in cross_norm else ""
    near_misses: dict[str, list[str]] = {}

    def best(
        label: str, cands: list[tuple[int, list[str]]], patterns: tuple[str, ...], center: int, need_prefix: bool
    ) -> Optional[tuple[int, str]]:
        hits = []
        for did, ns in cands:
            for n in ns:
                nn = _norm(n)
                if not any(p in nn for p in patterns):
                    continue
                if need_prefix and starter_prefix and not nn.startswith(starter_prefix):
                    near_misses.setdefault(label, []).append(f"0x{_entity_did(did):08X} {n}")
                    break
                extra = min(len(nn) - len(starter_prefix) - len(p) for p in patterns if p in nn)
                hits.append((max(0, extra), abs(did - _template_did(center)), did, n))
                break
        if not hits:
            return None
        hits.sort()
        return hits[0][2], hits[0][3]

    weapons: dict[str, Any] = {}
    for menu_name in JEETS_WEAPON_MENU:
        w_pat, a_pat = _SEARCH[menu_name]
        if menu_name == "Light Crossbow and Bolts":
            weapons[menu_name] = {
                "did": f"0x{CAPTURED_CROSSBOW_DID:08X}",
                "ammo_did": f"0x{CAPTURED_BOLTS_DID:08X}",
                "name": "captured",
            }
            continue
        w = best(menu_name, near_weapons, w_pat, CAPTURED_CROSSBOW_DID, need_prefix=True)
        # Ammo: the captured bolts are plain "Bolts" (no prefix), so match plain arrows the same way.
        a = best(menu_name + " ammo", near_ammo, a_pat, CAPTURED_BOLTS_DID, need_prefix=False) if a_pat else None
        if a is not None and _norm(a[1]).rstrip("s") not in {p.rstrip("s") for p in a_pat} and not _norm(a[1]).startswith(a_pat[0]):
            a = None
        if w is None or (a_pat and a is None):
            weapons[menu_name] = {"did": None, "ammo_did": None, "name": None}
            continue
        weapons[menu_name] = {
            "did": f"0x{_entity_did(w[0]):08X}",
            "ammo_did": f"0x{_entity_did(a[0]):08X}" if a else None,
            "name": w[1] + (f" + {a[1]}" if a else ""),
        }
    found = sum(1 for v in weapons.values() if v.get("did"))
    return {
        "ok": True,
        "message": f"Mapped {found}/{len(JEETS_WEAPON_MENU)} starter weapons (name prefix {starter_prefix!r}).",
        "weapons": weapons,
        "near_misses": {k: v[:5] for k, v in near_misses.items()},
    }


def dump_item_names(
    gamelogic_dat: Path,
    prop_defs: dict,
    string_lookup: dict,
    first_entity_did: int,
    last_entity_did: int,
    local_dat: Optional[Path] = None,
) -> list[tuple[int, list[str]]]:
    """Return [(entity_did, names)] for every item template in the inclusive range."""
    out: list[tuple[int, list[str]]] = []
    with TurbineDatArchive(gamelogic_dat) as archive, _LocalStrings(local_dat) as local:
        for ent in range(first_entity_did, last_entity_did + 1):
            entry = archive.find_entry(_template_did(ent))
            if entry is None:
                continue
            try:
                raw = archive.read_entry_data(entry, decompress=True)
                parsed = parse_weenie_properties(raw, prop_defs, string_lookup)
            except Exception:
                continue
            names = _names_from_props(parsed.get("properties", {}), local)
            if names:
                out.append((ent, names))
    return out


def full_scan_starter_weapons(
    gamelogic_dat: Path,
    prop_defs: dict,
    string_lookup: dict,
    local_dat: Optional[Path] = None,
    progress: Optional[Callable[[str], None]] = None,
) -> dict[str, Any]:
    """Scan EVERY item template for weapons named from the same string table as the captured crossbow.

    The crossbow's name lives in string table 0x250104EB; items from the same quest/content set are
    expected to share that table. Only templates whose raw bytes mention the table are decoded, so the
    scan stays reasonably fast.
    """
    say = progress or (lambda _m: None)
    with TurbineDatArchive(gamelogic_dat) as archive, _LocalStrings(local_dat) as local:
        entry = archive.find_entry(_template_did(CAPTURED_CROSSBOW_DID))
        if entry is None:
            return {"ok": False, "message": "Captured crossbow template not found.", "weapons": {}, "candidates": {}}
        parsed = parse_weenie_properties(archive.read_entry_data(entry, decompress=True), prop_defs, string_lookup)
        name_ref = parsed.get("properties", {}).get("Name")
        if not isinstance(name_ref, dict) or not name_ref.get("table_did"):
            return {"ok": False, "message": f"Crossbow name is not a string reference ({name_ref!r}).", "weapons": {}, "candidates": {}}
        table_did = int(name_ref["table_did"], 16)
        table_le = struct.pack("<I", table_did)
        say(f"Crossbow name comes from string table 0x{table_did:08X}; scanning all item templates ...")

        all_patterns = {
            menu: pats for menu, (pats, _ammo) in _SEARCH.items() if menu != "Light Crossbow and Bolts"
        }
        candidates: dict[str, list[tuple[int, str]]] = {m: [] for m in all_patterns}
        seen = 0
        for ent in archive.iter_entries():
            if (ent.did >> 24) != 0x79:
                continue
            seen += 1
            if seen % 20000 == 0:
                say(f"  ... {seen} templates checked")
            try:
                raw = archive.read_entry_data(ent, decompress=True)
            except Exception:
                continue
            if table_le not in raw:
                continue
            try:
                props = parse_weenie_properties(raw, prop_defs, string_lookup).get("properties", {})
            except Exception:
                continue
            ref = props.get("Name")
            if not isinstance(ref, dict) or ref.get("table_did", "").lower() != f"0x{table_did:08x}":
                continue
            names = _names_from_props(props, local)
            if not names:
                continue
            nn = _norm(names[0])
            for menu, pats in all_patterns.items():
                if any(p in nn for p in pats):
                    candidates[menu].append((_entity_did(ent.did), names[0]))
                    break
        say(f"Checked {seen} templates.")

    weapons: dict[str, Any] = {
        "Light Crossbow and Bolts": {
            "did": f"0x{CAPTURED_CROSSBOW_DID:08X}",
            "ammo_did": f"0x{CAPTURED_BOLTS_DID:08X}",
            "name": "captured",
        }
    }
    for menu in JEETS_WEAPON_MENU:
        if menu in weapons:
            continue
        cands = candidates.get(menu) or []
        # Only auto-pick when exactly one item matches; otherwise list them for a human to choose.
        if len(cands) == 1:
            did, name = cands[0]
            weapons[menu] = {"did": f"0x{did:08X}", "ammo_did": None, "name": name}
        else:
            weapons[menu] = {"did": None, "ammo_did": None, "name": None}
    # Longbow needs arrows too; never guess ammo.
    lb = weapons.get("Longbow and Arrows")
    if lb and lb.get("did"):
        lb["did"] = None
        lb["name"] = None
    found = sum(1 for v in weapons.values() if v.get("did"))
    return {
        "ok": True,
        "message": f"Mapped {found}/{len(JEETS_WEAPON_MENU)} starter weapons from table 0x{table_did:08X}.",
        "weapons": weapons,
        "candidates": {k: [f"0x{d:08X} {n}" for d, n in v[:12]] for k, v in candidates.items()},
    }


def save_starter_weapons(result: dict[str, Any], data_dir: Path) -> Path:
    p = data_dir / "starter_weapons.json"
    p.write_text(json.dumps({"weapons": result["weapons"]}, indent=2), encoding="utf-8")
    return p

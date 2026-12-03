"""Official game icons for the PANEL (classes, past lives), read from the player's own DDO client.

Like DDO Builder, the panel shows the game's own feat and class icons, but here they come straight
from the installed client (nothing is shipped):

1. the client's English strings (`localized_strings`, imported from client_local_English.dat when the
   server first runs) give the string-table tokens for names such as "Past Life: Fighter";
2. game objects in client_gamelogic.dat refer to their name as a StringInfo token
   (`00 <token_id u32> <table_did u32>`, see weenie_reader.decode_property_value), so every record
   carrying that token is a candidate for the feat/class;
3. the `0x41xxxxxx` surfaces the record references are checked in client_surface.dat; a small square
   one (feat icons are 32x32) is the icon, served as PNG by `/api/store/icon/<did>`.

Scanning client_gamelogic.dat takes a minute or two, so it runs once in the background and the result
is cached in the save database (`panel_icons`). The page shows plain gems until icons are ready.
"""

from __future__ import annotations

import re
import sqlite3
import struct
import threading
from pathlib import Path
from typing import Callable, Optional

from .server_settings import PAST_LIFE_KINDS, HEROIC_PAST_LIFE_CLASSES

INDEX_VERSION = 1
_MAX_RECORD = 256 * 1024
_ICON_SIZES = {32: 0, 48: 1, 64: 2, 36: 3, 40: 3, 24: 4, 105: 6}

_lock = threading.Lock()
_building: set[str] = set()


def wanted_labels() -> dict[str, list[str]]:
    """Panel label -> names to look for in the client's strings, best first."""
    out: dict[str, list[str]] = {}
    for cls in HEROIC_PAST_LIFE_CLASSES:
        out[f"class:{cls}"] = [cls]
        out[f"heroic:{cls}"] = [f"Past Life: {cls}", f"{cls} Past Life", cls]
    for name in PAST_LIFE_KINDS["racial"]:
        out[f"racial:{name}"] = [f"Racial Past Life: {name}", f"Past Life: {name}", name]
    for name in PAST_LIFE_KINDS["iconic"]:
        out[f"iconic:{name}"] = [f"Iconic Past Life: {name}", f"Past Life: {name}", name]
    for name in PAST_LIFE_KINDS["epic"]:
        short = name.split(":", 1)[-1].strip()
        sphere = name.split(":", 1)[0].strip()
        out[f"epic:{name}"] = [f"Epic Past Life: {short}", f"Epic Past Life: {sphere}: {short}", f"Past Life: {short}"]
    return out


def _ensure_table(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS panel_icons (label TEXT PRIMARY KEY, icon_did INTEGER)")


def cached_icons(db_path: Path) -> Optional[dict[str, str]]:
    """{label: '41xxxxxx'} once the index was built for this version, else None."""
    if not Path(db_path).exists():
        return None
    conn = sqlite3.connect(str(db_path))
    try:
        _ensure_table(conn)
        rows = dict(conn.execute("SELECT label, icon_did FROM panel_icons").fetchall())
    finally:
        conn.close()
    if rows.get("__version__") != INDEX_VERSION:
        return None
    return {k: f"{v:08x}" for k, v in rows.items() if not k.startswith("__") and v}


def _surface_size(surface, did: int, cache: dict[int, Optional[tuple[int, int]]]) -> Optional[tuple[int, int]]:
    if did in cache:
        return cache[did]
    size = None
    try:
        entry = surface.find_entry(did)
        if entry is not None:
            head = surface.read_entry_data(entry, decompress=True)[:24]
            if len(head) >= 24:
                _d, _v, w, h, _fmt, _dl = struct.unpack_from("<IIIIII", head, 0)
                if 16 <= w <= 128 and w == h:
                    size = (w, h)
    except Exception:
        size = None
    cache[did] = size
    return size


def build_icon_index(db_path: Path, ddo_install_dir: Path, progress: Optional[Callable[[str], None]] = None) -> dict[str, str]:
    """Scan the client once and store label -> icon DID in `panel_icons`."""
    from .dat_reader import TurbineDatArchive

    labels = wanted_labels()
    conn = sqlite3.connect(str(db_path))
    try:
        _ensure_table(conn)
        wanted_texts = {t.lower() for names in labels.values() for t in names}
        tokens: dict[str, list[tuple[int, int]]] = {}
        try:
            for table_did, token_id, text in conn.execute("SELECT table_did, token_id, text FROM localized_strings"):
                key = str(text).strip().lower()
                if key in wanted_texts:
                    tokens.setdefault(key, []).append((int(table_did), int(token_id)))
        except sqlite3.Error:
            tokens = {}
    finally:
        conn.close()

    # byte pattern of a token reference -> the lowercase name it stands for
    pattern_text: dict[bytes, str] = {}
    for text, refs in tokens.items():
        for table_did, token_id in refs:
            pattern_text[struct.pack("<II", token_id, table_did)] = text
    found: dict[str, tuple[int, int]] = {}  # text -> (score, icon_did); lower score is better
    if pattern_text:
        rx = re.compile(b"|".join(re.escape(p) for p in pattern_text))
        size_cache: dict[int, Optional[tuple[int, int]]] = {}
        with TurbineDatArchive(ddo_install_dir / "client_gamelogic.dat") as gl, \
                TurbineDatArchive(ddo_install_dir / "client_surface.dat") as surf:
            for n, entry in enumerate(gl.iter_entries()):
                if progress and n % 20000 == 0:
                    progress(f"Scanning game data for icons ({n:,} records)...")
                try:
                    if getattr(entry, "size", 0) > _MAX_RECORD:
                        continue
                    raw = gl.read_entry_data(entry, decompress=True)
                except Exception:
                    continue
                if len(raw) > _MAX_RECORD:
                    continue
                m = rx.search(raw)
                if m is None:
                    continue
                icon, icon_rank = None, 99
                for i in range(0, len(raw) - 3):
                    if raw[i + 3] != 0x41:
                        continue
                    did = struct.unpack_from("<I", raw, i)[0]
                    size = _surface_size(surf, did, size_cache)
                    if size and _ICON_SIZES.get(size[0], 5) < icon_rank:
                        icon, icon_rank = did, _ICON_SIZES.get(size[0], 5)
                if icon is None:
                    continue
                for mm in rx.finditer(raw):
                    text = pattern_text[mm.group(0)]
                    # Prefer records named by this string (it comes early) with a feat-sized icon.
                    score = icon_rank * 100000 + min(mm.start(), 99999)
                    if text not in found or score < found[text][0]:
                        found[text] = (score, icon)

    result: dict[str, int] = {}
    for label, names in labels.items():
        for name in names:
            hit = found.get(name.lower())
            if hit:
                result[label] = hit[1]
                break
    conn = sqlite3.connect(str(db_path))
    try:
        _ensure_table(conn)
        conn.execute("DELETE FROM panel_icons")
        conn.executemany("INSERT INTO panel_icons(label, icon_did) VALUES(?, ?)", list(result.items()))
        conn.execute("INSERT INTO panel_icons(label, icon_did) VALUES('__version__', ?)", (INDEX_VERSION,))
        conn.commit()
    finally:
        conn.close()
    return {k: f"{v:08x}" for k, v in result.items()}


def icons_or_start_build(db_path: Path, ddo_install_dir: Optional[Path]) -> dict[str, object]:
    """Icons for the page; starts the one-time background scan when needed."""
    icons = cached_icons(db_path)
    if icons is not None:
        return {"ready": True, "icons": icons}
    if ddo_install_dir is None or not (Path(ddo_install_dir) / "client_gamelogic.dat").exists() or not Path(db_path).exists():
        return {"ready": True, "icons": {}, "unavailable": True}
    key = str(Path(db_path).resolve())
    with _lock:
        if key not in _building:
            _building.add(key)

            def run():
                try:
                    build_icon_index(Path(db_path), Path(ddo_install_dir))
                except Exception as exc:  # leave icons off; the page keeps working without them
                    print(f"[Panel] Icon scan failed: {exc!r}")
                    try:  # don't rescan on every page load
                        conn = sqlite3.connect(str(db_path))
                        _ensure_table(conn)
                        conn.execute("INSERT OR REPLACE INTO panel_icons(label, icon_did) VALUES('__version__', ?)", (INDEX_VERSION,))
                        conn.commit()
                        conn.close()
                    except sqlite3.Error:
                        pass
                finally:
                    with _lock:
                        _building.discard(key)

            threading.Thread(target=run, name="ddo-panel-icons", daemon=True).start()
    return {"ready": False, "icons": {}}

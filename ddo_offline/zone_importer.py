"""OpenOrbits-style Zone & Entity Spawn Importer for DDO `.pcapng` / `.pcap` captures.

Walk through any DDO zone, tavern, enclave, wilderness, or dungeon while recording UDP
traffic (`portrange 9000-9100 or port 2900`), then run:

    python -m ddo_offline import-zone captures/my_walkthrough.pcapng

This module:
  1. Decompresses all Turbine v2 S->C streams using `client_general.dat`'s Huffman trie.
  2. Identifies every Zone Instance session (`00020000` -> `SYNACK` -> `ACK`) and maps its
     exact display name from Chat `:2900` `(ZoneName)+General` channel joins.
  3. Extracts every `0x8083` entity spawn (`entity_iid`, `entity_did`, resolved localized
     name from `client_gamelogic.dat` + `localized_strings`) and companion `0x53` `(cell_id, x, y, z)`
     coordinates into SQLite (`imported_zones` and `zone_spawns` tables in `data/ddo_offline.db`).
  4. Saves each zone's checksum-verified load stream to `data/zones/<slug>.json.gz` so the
     offline server can immediately hand off and spawn you into that zone on `127.0.0.1:9001`!
"""

from __future__ import annotations

import gzip
import json
import re
import sqlite3
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .dat_reader import TurbineDatArchive
from .ddo_world_flow import parse_entity_53, split_world_packet
from .huffman import DDO_WORLD_C2S_GUID, DDO_WORLD_S2C_GUID, TurbineHuffmanDecoder
from .pcap_analyzer import iter_pcap_udp
from .turbine_protocol import (
    IsaacGenerator,
    TurbineHeader,
    turbine_header_checksum,
)

DEFAULT_DATA_DIR = Path(__file__).resolve().parent.parent / "data"
from .config import default_db_path  # noqa: E402

DEFAULT_DB_PATH = default_db_path()
DEFAULT_ZONES_DIR = DEFAULT_DATA_DIR / "zones"


@dataclass
class ImportedZoneSummary:
    slug: str
    name: str
    source_port: int
    packet_count: int
    spawn_count: int
    stream_file: str
    spawn_x: float
    spawn_y: float
    spawn_z: float


def slugify_zone_name(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", name.strip().lower()).strip("_")
    return slug or "unknown_zone"


def _ensure_zone_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS imported_zones (
            slug TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            source_port INTEGER NOT NULL,
            packet_count INTEGER NOT NULL DEFAULT 0,
            spawn_count INTEGER NOT NULL DEFAULT 0,
            stream_file TEXT NOT NULL,
            spawn_x REAL NOT NULL DEFAULT 0.0,
            spawn_y REAL NOT NULL DEFAULT 0.0,
            spawn_z REAL NOT NULL DEFAULT 0.0,
            source_pcap TEXT NOT NULL DEFAULT '',
            imported_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS zone_spawns (
            zone_slug TEXT NOT NULL,
            entity_iid TEXT NOT NULL,
            entity_did INTEGER NOT NULL,
            name TEXT NOT NULL DEFAULT '',
            cell_id INTEGER NOT NULL DEFAULT 0,
            x REAL NOT NULL DEFAULT 0.0,
            y REAL NOT NULL DEFAULT 0.0,
            z REAL NOT NULL DEFAULT 0.0,
            PRIMARY KEY (zone_slug, entity_iid)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS zone_portals (
            source_zone TEXT NOT NULL,
            portal_iid TEXT NOT NULL,
            dest_zone TEXT NOT NULL,
            PRIMARY KEY (source_zone, portal_iid)
        )
        """
    )


def seed_zone_catalog_if_empty(
    db_path: Path = DEFAULT_DB_PATH,
    seed_path: Optional[Path] = None,
    force: bool = False,
) -> dict[str, int]:
    """Populate `imported_zones`, `zone_portals`, and `zone_spawns` from `data/zone_catalog.json.gz`.

    Safe to call on every server boot or update: never touches player saves (`offline_roster`,
    `characters`, `offline_store_purchases`) and skips work if already populated unless `force=True`.
    """
    src = seed_path or (DEFAULT_DATA_DIR / "zone_catalog.json.gz")
    if not src.exists():
        return {"zones": 0, "portals": 0, "spawns": 0}
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    try:
        _ensure_zone_tables(conn)
        with gzip.open(src, "rt", encoding="utf-8") as fh:
            payload = json.load(fh)
        zones = payload.get("imported_zones") or []
        portals = payload.get("zone_portals") or []
        spawns = payload.get("zone_spawns") or []
        if any(z["slug"] == "the_collaborator" for z in zones):
            legacy = conn.execute(
                "SELECT 1 FROM imported_zones WHERE slug = 'redemption' "
                "AND source_pcap = 'zone_catalog.json.gz' AND source_port = 9031"
            ).fetchone()
            if legacy:
                # Let this seed install the corrected recording and its population.
                conn.execute("DELETE FROM imported_zones WHERE slug = 'redemption'")
                conn.execute("DELETE FROM zone_spawns WHERE zone_slug = 'redemption'")
            for portal in portals:
                source, dest = portal["source_zone"], portal["dest_zone"]
                if "the_collaborator" in (source, dest):
                    conn.execute(
                        "DELETE FROM zone_portals WHERE source_zone = ? AND portal_iid = ? AND dest_zone = ?",
                        ("redemption" if source == "the_collaborator" else source, portal["portal_iid"],
                         "redemption" if dest == "the_collaborator" else dest),
                    )
        if not force:
            existing = {r[0] for r in conn.execute("SELECT slug FROM imported_zones")}
            # Objects a newer catalog has a position for, still at (0, 0, 0) here (never overwrites
            # a real position).
            conn.executemany(
                "UPDATE zone_spawns SET cell_id = ?, x = ?, y = ?, z = ? "
                "WHERE zone_slug = ? AND entity_iid = ? AND x = 0 AND y = 0 AND z = 0",
                [
                    (int(s["cell_id"]), float(s["x"]), float(s["y"]), float(s["z"]), s["zone_slug"], s["entity_iid"])
                    for s in spawns
                    if (float(s["x"]), float(s["y"]), float(s["z"])) != (0.0, 0.0, 0.0)
                ],
            )
            if existing:
                # Already seeded: only add what a newer catalog brings (new zones, their spawns, new
                # portals). Never overwrites rows that are already there.
                known_portals = {(r[0], r[1]) for r in conn.execute("SELECT source_zone, portal_iid FROM zone_portals")}
                new_slugs = {z["slug"] for z in zones} - existing
                zones = [z for z in zones if z["slug"] in new_slugs]
                spawns = [s for s in spawns if s["zone_slug"] in new_slugs]
                portals = [p for p in portals if (p["source_zone"], p["portal_iid"]) not in known_portals]
                if not (zones or spawns or portals):
                    conn.commit()
                    return {"zones": 0, "portals": 0, "spawns": 0}
        conn.executemany(
            """
            INSERT OR REPLACE INTO imported_zones
                (slug, name, source_port, packet_count, spawn_count, stream_file, spawn_x, spawn_y, spawn_z, source_pcap)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'zone_catalog.json.gz')
            """,
            [
                (
                    z["slug"],
                    z["name"],
                    int(z["source_port"]),
                    int(z["packet_count"]),
                    int(z["spawn_count"]),
                    str(z["stream_file"]),
                    float(z["spawn_x"]),
                    float(z["spawn_y"]),
                    float(z["spawn_z"]),
                )
                for z in zones
            ],
        )
        conn.executemany(
            "INSERT OR REPLACE INTO zone_portals (source_zone, portal_iid, dest_zone) VALUES (?, ?, ?)",
            [(p["source_zone"], p["portal_iid"], p["dest_zone"]) for p in portals],
        )
        conn.executemany(
            """
            INSERT OR REPLACE INTO zone_spawns
                (zone_slug, entity_iid, entity_did, name, cell_id, x, y, z)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    s["zone_slug"],
                    s["entity_iid"],
                    int(s["entity_did"]),
                    str(s.get("name") or ""),
                    int(s["cell_id"]),
                    float(s["x"]),
                    float(s["y"]),
                    float(s["z"]),
                )
                for s in spawns
            ],
        )
        conn.commit()
        return {"zones": len(zones), "portals": len(portals), "spawns": len(spawns)}
    finally:
        conn.close()


def lookup_zone_portal(
    source_zone: str,
    portal_iid_hex: str,
    db_path: Path = DEFAULT_DB_PATH,
) -> Optional[str]:
    """Look up the destination zone slug for an interactive gate/door/portal IID."""
    if not db_path.exists():
        seed_zone_catalog_if_empty(db_path=db_path)
    if not db_path.exists():
        return None
    conn = sqlite3.connect(str(db_path))
    try:
        _ensure_zone_tables(conn)
        row = conn.execute(
            "SELECT dest_zone FROM zone_portals WHERE source_zone = ? AND portal_iid = ?",
            (source_zone.strip().lower(), portal_iid_hex.strip().lower()),
        ).fetchone()
        if row:
            return str(row[0])
        # Fallback match by portal_iid globally (unique 8-byte gate IIDs)
        row2 = conn.execute(
            "SELECT dest_zone FROM zone_portals WHERE portal_iid = ? LIMIT 1",
            (portal_iid_hex.strip().lower(),),
        ).fetchone()
        return str(row2[0]) if row2 else None
    finally:
        conn.close()


def list_zone_portals(db_path: Path = DEFAULT_DB_PATH) -> list[tuple[str, str, str]]:
    """Return all `(source_zone, portal_iid, dest_zone)` links extracted from captures."""
    if not db_path.exists():
        return []
    conn = sqlite3.connect(str(db_path))
    try:
        _ensure_zone_tables(conn)
        rows = conn.execute(
            "SELECT source_zone, portal_iid, dest_zone FROM zone_portals ORDER BY source_zone, dest_zone"
        ).fetchall()
        return [(str(r[0]), str(r[1]), str(r[2])) for r in rows]
    finally:
        conn.close()


def list_imported_zones(db_path: Path = DEFAULT_DB_PATH) -> list[ImportedZoneSummary]:
    """Return all imported offline zones sorted alphabetically."""
    seed_zone_catalog_if_empty(db_path=db_path)
    if not db_path.exists():
        return []
    conn = sqlite3.connect(str(db_path))
    try:
        _ensure_zone_tables(conn)
        rows = conn.execute(
            "SELECT slug, name, source_port, packet_count, spawn_count, stream_file, spawn_x, spawn_y, spawn_z "
            "FROM imported_zones ORDER BY name ASC"
        ).fetchall()
        return [
            ImportedZoneSummary(
                slug=r[0],
                name=r[1],
                source_port=int(r[2]),
                packet_count=int(r[3]),
                spawn_count=int(r[4]),
                stream_file=str(r[5]),
                spawn_x=float(r[6]),
                spawn_y=float(r[7]),
                spawn_z=float(r[8]),
            )
            for r in rows
        ]
    finally:
        conn.close()


def _infer_zone_name_from_stream(
    entries: list[dict],
    spawns: dict[str, int],
    strings: dict[tuple[int, int], str],
    port: int,
) -> str:
    """Fallback zone/dungeon/tavern name resolver for solo instances without a Chat General channel."""
    found_texts: set[str] = set()
    for entry in entries[:60]:
        for _hh, dh in entry.get("pieces", []):
            raw = bytes.fromhex(dh)
            pos = 0
            while True:
                idx = raw.find(b"\x25", pos)
                if idx == -1:
                    break
                pos = idx + 1
                if idx >= 7:
                    tok, tbl = struct.unpack_from("<II", raw, idx - 7)
                    txt = strings.get((tbl, tok))
                    if txt:
                        found_texts.add(txt)

    blob = " ".join(found_texts)
    if "The Grotto" in found_texts or "Speak with the Cleric, Cellimas" in found_texts:
        return "The Grotto"
    if "ill maintained storehouse" in blob:
        return "The Storehouse's Secret"
    if "notice something strange about the wall to the West" in blob or "Secret Door Lever" in found_texts:
        return "Heyton's Rest"
    if "Exit to Stormreach Harbor[n]" in found_texts:
        return "The Leaky Dinghy"
    if "Korthos Village" in found_texts:
        return "Korthos Village (Snowy)"
    if "The Marketplace[n]" in found_texts:
        return "The Marketplace Interior"
    if any(did == 0x7000B90A for did in spawns.values()):
        return "Shipwreck Shore"
    return f"Zone_{port}"


def _resolve_did_name(
    did: int,
    arch: Optional[TurbineDatArchive],
    strings: dict[tuple[int, int], str],
    cache: dict[int, str],
) -> str:
    if did in cache:
        return cache[did]
    if arch is None:
        return ""
    wdid = 0x79000000 | (did & 0x00FFFFFF)
    e = arch.find_entry(wdid)
    if e is None or e.size > 32768:
        cache[did] = ""
        return ""
    raw = arch.read_contiguous_record(e.offset, e.size)
    pos = 0
    while True:
        idx = raw.find(b"\x25", pos)
        if idx == -1:
            break
        pos = idx + 1
        if idx >= 7:
            tok, tbl = struct.unpack_from("<II", raw, idx - 7)
            s = strings.get((tbl, tok))
            if s and 2 <= len(s) <= 60:
                cache[did] = s
                return s
    cache[did] = ""
    return ""


def import_zones_from_pcap(
    pcap_path: Path,
    ddo_install_dir: Path,
    db_path: Path = DEFAULT_DB_PATH,
    zones_dir: Path = DEFAULT_ZONES_DIR,
    max_packets_per_zone: int = 360,
) -> list[ImportedZoneSummary]:
    """Import all Zone Instance streams and entity spawns from `pcap_path` into SQLite & `data/zones/`."""
    gen_dat = ddo_install_dir / "client_general.dat"
    gl_dat = ddo_install_dir / "client_gamelogic.dat"
    s2c_dec = TurbineHuffmanDecoder.from_client_general_dat(gen_dat, guid=DDO_WORLD_S2C_GUID)
    c2s_dec = TurbineHuffmanDecoder.from_client_general_dat(gen_dat, guid=DDO_WORLD_C2S_GUID)
    if s2c_dec is None:
        raise FileNotFoundError(f"Could not load S->C Huffman decoder from {gen_dat}")

    zones_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    _ensure_zone_tables(conn)
    strings: dict[tuple[int, int], str] = {}
    try:
        for tbl, tok, txt in conn.execute("SELECT table_did, token_id, text FROM localized_strings"):
            strings[(int(tbl), int(tok))] = str(txt)
    except sqlite3.Error:
        pass

    # Pass 1: Track every Zone Instance session (start index on `00020000` SYN), Chat zone names,
    # and every S->C Data packet per session!
    active_sessions: dict[int, dict] = {}   # port -> current session dict
    all_sessions: list[dict] = []
    chat_zone_events: list[tuple[int, str]] = []  # (pkt_idx, zone_name)

    for dg in iter_pcap_udp(str(pcap_path)):
        sp = dg.src_port if (9000 <= dg.src_port <= 9100 or dg.src_port == 2900) else dg.dst_port
        if sp != 2900 and not (9000 <= sp <= 9100):
            continue
        direction = "C->S" if dg.dst_port == sp else "S->C"
        raw = dg.payload

        uh = TurbineHeader.unpack_unencrypted(raw)
        if uh is not None:
            body = raw[22 : 22 + uh.data_length]
            if uh.action == b"\x00\x02\x00\x00" and sp != 2900:
                sess = {
                    "port": sp,
                    "start_idx": dg.index,
                    "isaac_srv": None,
                    "seen_seqs": set(),
                    "entries": [],
                    "positions": {},  # iid_hex -> (cell_id, x, y, z)
                    "spawns": {},     # iid_hex -> entity_did
                    "player_spawn": (0.0, 0.0, 0.0),
                    "last_portal_iid": "",
                    "last_portal_idx": -1,
                    "handoffs": [],   # list of (portal_iid, dst_port)
                }
                active_sessions[sp] = sess
                all_sessions.append(sess)
            elif uh.action == b"\x00\x04\x00\x00" and sp in active_sessions and len(body) >= 28:
                _, _sid, ss, _sc = struct.unpack_from(">HHII", body, 16)
                active_sessions[sp]["isaac_srv"] = IsaacGenerator(ss)
            continue

        if direction == "C->S":
            if sp != 2900 and sp in active_sessions and c2s_dec is not None:
                c_out = None
                if len(raw) >= 20:
                    rh = TurbineHeader.unpack_raw20(raw[:20])
                    if rh and rh.data_length == len(raw) - 20:
                        c_out = raw
                if c_out is None:
                    un = TurbineHeader.unpack_session_uncompressed(raw)
                    if un is not None:
                        c_out = raw[0:2] + raw[3:]
                if c_out is None:
                    de = c2s_dec.decompress(raw)
                    if de and len(de) >= 20:
                        dh = TurbineHeader.unpack_raw20(de[:20])
                        if dh and dh.data_length == len(de) - 20:
                            c_out = de
                if c_out is not None:
                    cbody = c_out[20:]
                    # Portal / Gate / Door Use inside `03 40 ... 27`: `64 8d <8B iid>`
                    p_idx = cbody.find(b"\x64\x8d")
                    if p_idx != -1 and p_idx + 10 <= len(cbody):
                        tiid = cbody[p_idx + 2 : p_idx + 10].hex()
                        if tiid != "0000000000000000" and not tiid.endswith("00002a02"):
                            active_sessions[sp]["last_portal_iid"] = tiid
                            active_sessions[sp]["last_portal_idx"] = dg.index
                    # Also `00 21 00 a9 83` Interact NPC/Door
                    a_idx = cbody.find(b"\x00\x21\x00\xa9\x83\x0c\x00\x00\x00")
                    if a_idx != -1 and a_idx + 21 <= len(cbody):
                        tiid = cbody[a_idx + 13 : a_idx + 21].hex()
                        if tiid != "0000000000000000" and not tiid.endswith("00002a02"):
                            active_sessions[sp]["last_portal_iid"] = tiid
                            active_sessions[sp]["last_portal_idx"] = dg.index
            continue

        # Chat :2900 zone-channel JOINS (`0x8141`, NOT `0x8152` leave!) give exact display names!
        if sp == 2900:
            if b"\x81\x41" in raw and b"\x28\x00" in raw:
                for m in re.finditer(rb"(?:[\x20-\x7e]\x00){6,}", raw):
                    s = m.group().decode("utf-16-le", errors="ignore")
                    if s.startswith("(") and "+General" in s:
                        zname = s.split(")")[0][1:].strip()
                        if zname:
                            chat_zone_events.append((dg.index, zname))
            continue

        sess = active_sessions.get(sp)
        if sess is None or sess["isaac_srv"] is None:
            continue

        out = None
        if len(raw) >= 20:
            rh = TurbineHeader.unpack_raw20(raw[:20])
            if rh and rh.data_length == len(raw) - 20:
                out = raw
        if out is None:
            un = TurbineHeader.unpack_session_uncompressed(raw)
            if un is not None:
                out = raw[0:2] + raw[3:]
        if out is None:
            de = s2c_dec.decompress(raw)
            if de and len(de) >= 20:
                dh = TurbineHeader.unpack_raw20(de[:20])
                if dh and dh.data_length == len(de) - 20:
                    out = de
        if out is None:
            continue

        hdr = TurbineHeader.unpack_raw20(out[:20])
        assert hdr is not None
        body = out[20:]
        # Record outgoing `00000802` Zone Handoff + the portal IID that triggered it!
        if hdr.action == b"\x00\x00\x08\x02" and len(body) >= 14:
            dst_p = struct.unpack_from(">H", body, 12)[0]
            if sess["last_portal_iid"] and (dg.index - sess["last_portal_idx"]) <= 180:
                sess["handoffs"].append((sess["last_portal_iid"], dst_p))
                sess["last_portal_iid"] = ""
            continue
        if not (hdr.action[3] & 0x04):
            continue
        if hdr.sequence_number in sess["seen_seqs"]:
            continue
        sess["seen_seqs"].add(hdr.sequence_number)

        # Extract ALL entity positions (`03 00 ... <8B IID> 53 1e 00`) & spawns (`04 00 ... <8B IID> 80 83`)
        # across the entire zone walkthrough (even beyond max_packets_per_zone!)
        pos_cursor = 0
        while True:
            idx = body.find(b"\x80\x83", pos_cursor)
            if idx == -1:
                break
            pos_cursor = idx + 2
            if idx >= 14 and body[idx - 14 : idx - 12] == b"\x04\x00":
                ent_iid = body[idx - 8 : idx].hex()
                dstart = idx + 4
                if dstart + 13 <= len(body):
                    ent_did = struct.unpack_from("<I", body, dstart + 9)[0]
                    sess["spawns"].setdefault(ent_iid, ent_did)

        pos_cursor = 0
        while True:
            idx = body.find(b"\x03\x00\x02", pos_cursor)
            if idx == -1:
                break
            pos_cursor = idx + 3
            # Any `03 00 02 <seq> <iid> 53 <len>` move update. Only the plain 30-byte outdoor form was
            # read before, so objects in dungeons/interiors (which add the room) never got a position.
            if idx + 16 <= len(body) and body[idx + 13] == 0x53 and body[idx + 15] < 0x80:
                ln = body[idx + 14]
                mv = parse_entity_53(body[idx + 16 : idx + 16 + ln])
                if mv is None or "x" not in mv or not all(abs(float(mv[k])) < 1e5 for k in ("x", "y", "z")):  # type: ignore[arg-type]
                    continue
                ent_iid = body[idx + 5 : idx + 13].hex()
                cell_id = int(mv["landblock"])  # type: ignore[arg-type]
                x, y, z = float(mv["x"]), float(mv["y"]), float(mv["z"])  # type: ignore[arg-type]
                sess["positions"][ent_iid] = (cell_id, x, y, z)
                if sess["player_spawn"] == (0.0, 0.0, 0.0):
                    sess["player_spawn"] = (x, y, z)

        # Store checksum-verified initial zone load stream (up to max_packets_per_zone packets)
        if len(sess["entries"]) < max_packets_per_zone:
            gen: IsaacGenerator = sess["isaac_srv"]
            xor_val = gen.xor_for_sequence(hdr.sequence_number) if (hdr.action[3] & 0x02) else 0
            try:
                pieces, calc_dchk = split_world_packet(hdr.action, body)
                calc_full = turbine_header_checksum(
                    hdr.session_id,
                    hdr.data_length,
                    hdr.action,
                    hdr.sequence_number,
                    calc_dchk,
                    hdr.ack_nr,
                    xor_val,
                )
                if calc_full == hdr.checksum:
                    prefix_count = (
                        int(bool(hdr.action[2] & 0x40))
                        + int(bool(hdr.action[2] & 0x01))
                        + int(bool(hdr.action[0] & 0x01))
                        + int(bool(hdr.action[0] & 0x02))
                        + int(bool(hdr.action[0] & 0x04))
                        + int(bool(hdr.action[0] & 0x08))
                    )
                    sub_pieces = pieces[prefix_count:]
                    sess["entries"].append(
                        {
                            "kind": "data",
                            "seq": hdr.sequence_number,
                            "pieces": [[a.hex(), b.hex()] for a, b in sub_pieces],
                        }
                    )
            except Exception:
                pass

    # Match each session to its closest Chat `(ZoneName)+General` event right after `start_idx`!
    used_names: dict[str, int] = {}
    arch_ctx = TurbineDatArchive(gl_dat) if gl_dat.exists() else None
    if arch_ctx is not None:
        arch_ctx.__enter__()
    did_name_cache: dict[int, str] = {}
    results: list[ImportedZoneSummary] = []

    try:
        for i, sess in enumerate(all_sessions):
            if not sess["entries"]:
                continue
            start_i = sess["start_idx"]
            next_i = all_sessions[i + 1]["start_idx"] if (i + 1 < len(all_sessions)) else 10**9
            # The chat join can arrive a few packets before the zone's SYN, so take the closest
            # join from a little before the session start up to the next session.
            matched_name = ""
            best = None
            for c_idx, zname in chat_zone_events:
                if start_i - 40 <= c_idx < next_i:
                    dist = abs(c_idx - start_i)
                    if best is None or dist < best:
                        best, matched_name = dist, zname
            if not matched_name:
                matched_name = _infer_zone_name_from_stream(
                    sess["entries"], sess["spawns"], strings, sess["port"]
                )

            slug = slugify_zone_name(matched_name)
            sess["resolved_slug"] = slug
            # If the same zone was visited multiple times, keep the richer capture
            prev = used_names.get(slug, -1)
            if prev >= len(sess["spawns"]) + len(sess["entries"]):
                continue
            used_names[slug] = len(sess["spawns"]) + len(sess["entries"])

            stream_path = zones_dir / f"{slug}.json.gz"
            with gzip.open(stream_path, "wt", encoding="utf-8") as fh:
                json.dump(sess["entries"], fh)

            sx, sy, sz = sess["player_spawn"]
            conn.execute(
                """
                INSERT OR REPLACE INTO imported_zones (
                    slug, name, source_port, packet_count, spawn_count, stream_file,
                    spawn_x, spawn_y, spawn_z, source_pcap
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    slug,
                    matched_name,
                    sess["port"],
                    len(sess["entries"]),
                    len(sess["spawns"]),
                    str(stream_path),
                    sx,
                    sy,
                    sz,
                    pcap_path.name,
                ),
            )

            for iid_hex, ent_did in sess["spawns"].items():
                cid, x, y, z = sess["positions"].get(iid_hex, (0, 0.0, 0.0, 0.0))
                nm = _resolve_did_name(ent_did, arch_ctx, strings, did_name_cache)
                conn.execute(
                    """
                    INSERT OR REPLACE INTO zone_spawns (
                        zone_slug, entity_iid, entity_did, name, cell_id, x, y, z
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (slug, iid_hex, ent_did, nm, cid, x, y, z),
                )

            results.append(
                ImportedZoneSummary(
                    slug=slug,
                    name=matched_name,
                    source_port=sess["port"],
                    packet_count=len(sess["entries"]),
                    spawn_count=len(sess["spawns"]),
                    stream_file=str(stream_path),
                    spawn_x=sx,
                    spawn_y=sy,
                    spawn_z=sz,
                )
            )
        # Persist extracted portal/gate transitions `(source_zone, portal_iid -> dest_zone)` matched by dst_port!
        for i, sess in enumerate(all_sessions):
            src_slug = sess.get("resolved_slug")
            if not src_slug:
                continue
            for piid, dst_port in sess.get("handoffs", []):
                dst_slug = None
                for nxt in all_sessions[i + 1 :]:
                    if nxt["port"] == dst_port and nxt.get("resolved_slug"):
                        dst_slug = nxt["resolved_slug"]
                        break
                if dst_slug and dst_slug != src_slug:
                    conn.execute(
                        "INSERT OR REPLACE INTO zone_portals (source_zone, portal_iid, dest_zone) VALUES (?, ?, ?)",
                        (src_slug, piid, dst_slug),
                    )
        conn.commit()
    finally:
        if arch_ctx is not None:
            arch_ctx.__exit__(None, None, None)
        conn.close()

    return results

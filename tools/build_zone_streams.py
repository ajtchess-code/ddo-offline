"""Build new offline zones (and their portals) from a decoded live capture session.

Usage:
    python tools/build_zone_streams.py [--db strings.db] [--names iid_names.json] [--rebuild slug,slug] <session_dir_or_packets.partNN.jsonl.gz ...>

For every zone visit in the session (a new server session on a zone port), the zone is identified by
the area/quest names in its own messages. Zones the server doesn't have yet are written to
data/zones/<slug>.json.gz: the zone-in burst (first ENTRY_PACKETS data packets, exactly what the live
server sent on arrival) plus every entity the live server created later in the visit, placed where it
first appeared (so the whole map is populated, not just the first 360 packets).

data/zone_catalog.json.gz gets the new zones, their spawns, and portals:
* into each new zone from Korthos Village (village door/portal objects keep their index across
  village instances: 01 Heyton's crypt, 04 Storehouse, 03 Korthos Hall, 1d Wavecrest Tavern,
  06 Korthos Island; registered for every village instance the offline server ships), and
* back out to Korthos Village (the exit the player used in the capture).
"""

from __future__ import annotations

import gzip
import json
import re
import struct
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ddo_offline.capture_decode import annotate, load_string_tokens  # noqa: E402
from ddo_offline.areas import placement_area_id  # noqa: E402
from ddo_offline.ddo_world_flow import build_entity_move_53, parse_entity_53  # noqa: E402

ENTRY_PACKETS = 360
LIVE_PLAYER_NAME = "Monkfoot [M]"
REF_PLAYER_NAME = "Litefoot [M]"  # what the zone-in patcher swaps for the offline character's name
ZONES = {
    "The Cannith Crystal": "the_cannith_crystal",
    "Stopping the Sahuagin": "stopping_the_sahuagin",
    "The Wavecrest Tavern": "the_wavecrest_tavern",
    "Cannith Manufactury": "redemption",
    "Abandoned Cannith Manufactury": "redemption",
    "Misery's Peak": "misery_s_peak",
    "Decrepit Catacombs": "necromancer_s_doom",
    "Cannith Aqueduct": "sacrifices",
    "Korthos Island": "korthos_island",
    "Heyton's Rest": "heyton_s_rest",
    "The Storehouse's Secret": "the_storehouse_s_secret",
    "Korthos Village": "korthos_village",
    "The Grotto": "the_grotto",
}
# Quest instances whose text names a public area (e.g. The Collaborator happens in the Wavecrest Tavern):
# a distinctive objective identifies them first.
ZONE_HINTS = {
    "Protect the Wavecrest Tavern": ("The Collaborator", "the_collaborator"),
    "Defeat Jacoby Drexelhand": ("The Collaborator", "the_collaborator"),
}
QUEST_AREAS = {
    0x70002950: ("The Collaborator", "the_collaborator"),
    0x70002D8D: ("Redemption", "redemption"),
    0x70002965: ("Sacrifices", "sacrifices"),
    0x70003D0B: ("Necromancer's Doom", "necromancer_s_doom"),
    0x7000B566: ("Misery's Peak", "misery_s_peak"),
}
# Village object index (first two bytes of its iid) of the door/portal into each zone.
VILLAGE_DOOR_INDEX = {
    "heyton_s_rest": "0100",
    "the_storehouse_s_secret": "0400",
    "the_cannith_crystal": "0300",
    "stopping_the_sahuagin": "0300",  # also entered from Korthos Hall
    "the_wavecrest_tavern": "1d00",
    "korthos_island": "0600",
}
VILLAGE_SLUGS = ("korthos_village", "zone_9023")


def identify_visit(records: list[dict], tokens: dict) -> tuple[str, str]:
    server = [r for r in records if r["dir"] == "S->C"]
    area_id = placement_area_id(server)
    if area_id in QUEST_AREAS:
        return QUEST_AREAS[area_id]
    counts = Counter()
    for r in server:
        for h, d in r.get("pieces", []):
            if h.startswith(("0240", "0250")):
                for label in annotate([(bytes.fromhex(h), bytes.fromhex(d))], "S->C", tokens).get("strings", []):
                    if label in ZONES or label in ZONE_HINTS:
                        counts[label] += 1
    for label, quest in ZONE_HINTS.items():
        if counts.get(label):
            return quest
    name = counts.most_common(1)[0][0] if counts else ""
    return name, ZONES.get(name, "")


def load_records(paths: list[Path]) -> list[dict]:
    files: list[Path] = []
    for p in paths:
        files.extend(sorted(p.glob("packets.part*.jsonl.gz")) if p.is_dir() else [p])
    recs: list[dict] = []
    for f in files:
        with gzip.open(f, "rt", encoding="utf-8") as fh:
            recs.extend(json.loads(line) for line in fh if line.strip())
    recs.sort(key=lambda r: r.get("t", 0.0))
    return [r for r in recs if r.get("port") not in (2900, 9006)]


def split_sessions(recs: list[dict]) -> list[dict]:
    """One entry per server session (sequence numbers restart when the port hosts a new zone)."""
    cur: dict[int, dict] = {}
    last: dict[int, int] = {}
    out: list[dict] = []
    for r in recs:
        p = r["port"]
        if r["dir"] == "S->C" and r.get("seq") is not None:
            if p not in last or r["seq"] < last[p] - 50:
                cur[p] = {"port": p, "t0": r["t"], "t1": r["t"], "recs": []}
                out.append(cur[p])
            last[p] = r["seq"]
        if p in cur:
            cur[p]["recs"].append(r)
            cur[p]["t1"] = r["t"]
    return [s for s in out if len(s["recs"]) > 50]


def prefix_count(act: bytes) -> int:
    return (
        int(bool(act[2] & 0x40)) + int(bool(act[2] & 0x01)) + int(bool(act[0] & 0x01))
        + int(bool(act[0] & 0x02)) + int(bool(act[0] & 0x04)) + int(bool(act[0] & 0x08))
    )


def last_use(recs: list[dict], t0: float, t1: float) -> str:
    use = ""
    for r in recs:
        if r["dir"] != "C->S" or not (t0 <= r["t"] <= t1):
            continue
        for h, d in r.get("pieces", []):
            if h.startswith("0340") and h[10:12] == "27":
                b = bytes.fromhex(d)
                j = b.find(b"\x64\x8d")
                if j >= 0 and b[j + 2 : j + 10] != b"\x00" * 8:
                    use = b[j + 2 : j + 10].hex()
    return use


def rename(hexdata: str) -> str:
    live = (bytes([len(LIVE_PLAYER_NAME)]) + LIVE_PLAYER_NAME.encode("utf-16-le")).hex()
    ref = (bytes([len(REF_PLAYER_NAME)]) + REF_PLAYER_NAME.encode("utf-16-le")).hex()
    return hexdata.replace(live, ref)


def _is_player(iid_hex: str) -> bool:
    return iid_hex.endswith("00002a02") and struct.unpack("<I", bytes.fromhex(iid_hex[:8]))[0] >= 0x100


def build_stream(sess: dict) -> tuple[list[dict], list[dict]]:
    entries: list[dict] = []
    seen: set[int] = set()
    created: dict[str, tuple[str, str, int]] = {}
    # Big creations come in several `04 10` fragments (often over several packets, fragment 0 not first).
    frag_groups: dict[tuple, dict[int, list[str]]] = {}
    frag_created: dict[str, tuple[list[list[str]], int]] = {}
    first_move: dict[str, dict] = {}
    for r in sess["recs"]:
        if r["dir"] != "S->C" or "act" not in r or not r.get("pieces"):
            continue
        act = bytes.fromhex(r["act"])
        if not (act[3] & 0x04) or r["seq"] in seen:
            continue
        seen.add(r["seq"])
        pieces = [
            [h, rename(d)] for h, d in r["pieces"][prefix_count(act) :]
            if not (h.startswith("0140") and len(d) >= 10 and d[6:10] == "af85")  # other players (social feed)
        ]
        if len(entries) < ENTRY_PACKETS:
            entries.append({"kind": "data", "seq": r["seq"], "pieces": pieces})
            continue
        for h, d in pieces:
            hb = bytes.fromhex(h)
            if len(hb) >= 17 and hb[:2] == b"\x04\x10":
                iid = hb[8:16].hex()
                grp = frag_groups.setdefault((hb[2:6], iid), {})
                grp[hb[6]] = [h, d]
                if len(grp) == hb[7] and all(i in grp for i in range(hb[7])):
                    first = bytes.fromhex(grp[0][0])
                    data = bytes.fromhex("".join(grp[i][1] for i in range(hb[7])))
                    if first[16:18] == b"\x80\x83" and len(data) >= 13 and not _is_player(iid):
                        frag_created.setdefault(iid, ([grp[i] for i in range(hb[7])], struct.unpack_from("<I", data, 9)[0]))
                continue
            if len(hb) >= 16 and hb[:6] == b"\x04\x00\x01\x00\x00\x00" and hb[14:16] == b"\x80\x83":
                created.setdefault(hb[6:14].hex(), (h, d, struct.unpack_from("<I", bytes.fromhex(d), 9)[0]))
            elif len(hb) >= 14 and hb[:3] == b"\x03\x00\x02" and hb[13] == 0x53:
                mv = parse_entity_53(bytes.fromhex(d))
                if mv and "parent_iid" not in mv and "quat" not in mv:
                    first_move.setdefault(hb[5:13].hex(), mv)
    in_entry = {h[12:28] for e in entries for h, _ in e["pieces"] if h.startswith("040001000000")}
    spawns: list[dict] = []
    pop: list[list[str]] = []
    in_entry |= {h[16:32] for e in entries for h, _ in e["pieces"] if h.startswith("0410")}
    todo: list[tuple[str, list[list[str]], int]] = [(iid, [[h, d]], did) for iid, (h, d, did) in created.items()]
    todo += [(iid, frags, did) for iid, (frags, did) in frag_created.items() if iid not in created]
    for iid, creation, did in todo:
        if iid.endswith("2a02") or iid in in_entry or iid not in first_move:
            continue
        mv = first_move[iid]
        move = build_entity_move_53(
            0, bytes.fromhex(iid), int(mv["landblock"]), float(mv["x"]), float(mv["y"]), float(mv["z"]),
            int(mv.get("yaw", 0)), pos_flags=int(mv["pos_flags"]) & ~0x08, room=mv.get("room"),
            game_time=float(mv["time"]),
        )
        pop += creation + [[move[:16].hex(), move[16:].hex()]]
        spawns.append({"iid": iid, "did": did, "x": mv["x"], "y": mv["y"], "z": mv["z"]})
    chunk: list[list[str]] = []
    for p in pop:
        chunk.append(p)
        if sum(len(a) + len(b) for a, b in chunk) // 2 > 900:
            entries.append({"kind": "live_population", "seq": 0, "pieces": chunk})
            chunk = []
    if chunk:
        entries.append({"kind": "live_population", "seq": 0, "pieces": chunk})
    return entries, spawns


def main(argv: list[str]) -> int:
    db_path = ROOT / "data" / "ddo_offline.db"
    if argv[:1] == ["--db"] and len(argv) >= 2:
        db_path = Path(argv[1])  # a database with the full string tables (see `dat import-strings`)
        argv = argv[2:]
    names: dict[str, str] = {}
    if argv[:1] == ["--names"] and len(argv) >= 2:
        for k, v in json.loads(Path(argv[1]).read_text(encoding="utf-8")).items():
            nm = v[3] if isinstance(v, list) else str(v)
            if nm:
                names[k] = nm
        argv = argv[2:]
    rebuild: set[str] = set()
    if argv[:1] == ["--rebuild"] and len(argv) >= 2:
        rebuild = {x for x in argv[1].split(",") if x}  # existing zone slugs to rebuild from this session
        argv = argv[2:]
    if not argv:
        print(__doc__)
        return 2
    tokens = load_string_tokens(db_path)
    recs = load_records([Path(a) for a in argv])
    sessions = split_sessions(recs)
    zones_dir = ROOT / "data" / "zones"
    cat_path = ROOT / "data" / "zone_catalog.json.gz"
    with gzip.open(cat_path, "rt", encoding="utf-8") as fh:
        catalog = json.load(fh)
    have = {z["slug"] for z in catalog["imported_zones"]}
    portals = {(p["source_zone"], p["portal_iid"]): p["dest_zone"] for p in catalog["zone_portals"]}

    built: dict[str, dict] = {}
    for i, s in enumerate(sessions):
        zone_name, slug = identify_visit(s["recs"], tokens)
        s["slug"] = slug
        print(f"  {s['port']} {s['t0']:7.1f}-{s['t1']:7.1f} {len(s['recs']):5d} records -> {slug or '?'}")
        if not slug or (slug in have and slug not in rebuild):
            continue
        if slug in built and len(built[slug]["session"]["recs"]) >= len(s["recs"]):
            continue
        entries, spawns = build_stream(s)
        prev = [o for o in sessions[:i] if o["t1"] >= s["t0"] - 1]
        # The session idles on after the player leaves; the exit is the last thing used before the
        # player's last movement in it.
        moves = [r["t"] for r in s["recs"] if r["dir"] == "C->S" and r.get("move")]
        t_left = moves[-1] if moves else s["t1"]
        exit_iid = last_use(s["recs"], t_left - 30, t_left + 1)
        built[slug] = {"name": zone_name, "session": s, "entries": entries, "spawns": spawns, "exit": exit_iid,
                       "prev": prev}

    for slug, b in built.items():
        if slug in have:
            # Rebuilding: keep the names the catalog already had (they came from the game files).
            for sp in catalog["zone_spawns"]:
                if sp["zone_slug"] == slug and sp.get("name"):
                    names.setdefault(sp["entity_iid"], sp["name"])
            catalog["imported_zones"] = [z for z in catalog["imported_zones"] if z["slug"] != slug]
            catalog["zone_spawns"] = [sp for sp in catalog["zone_spawns"] if sp["zone_slug"] != slug]
        path = zones_dir / f"{slug}.json.gz"
        with gzip.open(path, "wt", encoding="utf-8") as fh:
            json.dump(b["entries"], fh, separators=(",", ":"))
        sx = sy = sz = 0.0
        for e in b["entries"]:
            for h, d in e["pieces"]:
                if h.startswith("034002") and h[10:12] == "53":
                    dd = bytes.fromhex(d)
                    if len(dd) >= 28:
                        sx, sy, sz = struct.unpack_from("<fff", dd, 16)
                        break
            if sx:
                break
        catalog["imported_zones"].append({
            "slug": slug, "name": b["name"], "source_port": b["session"]["port"],
            "packet_count": len(b["entries"]), "spawn_count": len(b["spawns"]),
            "stream_file": f"data/zones/{slug}.json.gz", "spawn_x": sx, "spawn_y": sy, "spawn_z": sz,
        })
        for sp in b["spawns"]:
            catalog["zone_spawns"].append({
                "zone_slug": slug, "entity_iid": sp["iid"], "entity_did": sp["did"],
                "name": names.get(sp["iid"], ""), "cell_id": 0, "x": sp["x"], "y": sp["y"], "z": sp["z"],
            })
        print(f"  built {slug}: {len(b['entries'])} entries, {len(b['spawns'])} extra entities")

    # Doors/NPCs used to move between zones: whenever the player starts moving in a different zone
    # session, the last thing they used in the previous one took them there.
    owner: dict[int, dict] = {}
    timeline: list[tuple[float, dict]] = []
    for sess in sessions:
        for r in sess["recs"]:
            if r["dir"] == "C->S" and r.get("move"):
                timeline.append((r["t"], sess))
    timeline.sort(key=lambda x: x[0])
    prev_sess = None
    for t, sess in timeline:
        if prev_sess is not None and sess is not prev_sess and sess.get("slug") and prev_sess.get("slug"):
            use = last_use(prev_sess["recs"], t - 30, t) or last_use(prev_sess["recs"], t - 90, t)
            if use and not use.endswith("2a02") and prev_sess["slug"] != sess["slug"]:
                src, dst = prev_sess["slug"], sess["slug"]
                # Village doors are registered per shipped village instance below; everything else
                # (dungeon exits, tavern doors, quest-giver NPCs) uses ids from this same visit.
                if src not in VILLAGE_SLUGS and (src, use) not in portals:
                    portals[(src, use)] = dst
                    print(f"  portal {src} --{use}--> {dst}")
        prev_sess = sess

    # Village doors into every Korthos zone, for each village instance the server ships.
    for vslug in VILLAGE_SLUGS:
        vpath = zones_dir / f"{vslug}.json.gz"
        if not vpath.exists():
            continue
        with gzip.open(vpath, "rt", encoding="utf-8") as fh:
            raw = fh.read()
        # Village objects: <u16 index> 00 <u16 instance> 78 16 04 (e.g. 01 00 00 2b b1 78 16 04).
        inst: Counter = Counter()
        for m in re.finditer(r"([0-9a-f]{4})00([0-9a-f]{2}b[01])781604", raw):
            if m.start() % 2 == 0:
                inst[m.group(2)] += 1
        if not inst:
            continue
        key = inst.most_common(1)[0][0]
        for dest, idx in VILLAGE_DOOR_INDEX.items():
            if dest in have or dest in built:
                portals.setdefault((vslug, f"{idx}00{key}781604"), dest)

    catalog["zone_portals"] = [
        {"source_zone": a, "portal_iid": b, "dest_zone": c} for (a, b), c in sorted(portals.items())
    ]
    with gzip.open(cat_path, "wt", encoding="utf-8") as fh:
        json.dump(catalog, fh, separators=(",", ":"))
    print(f"catalog: {len(catalog['imported_zones'])} zones, {len(catalog['zone_portals'])} portals")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

"""Build the offline Grotto dungeon population + quest script from a decoded live capture session.

Usage:
    python tools/build_grotto_quest.py [--names iid_names.json] <session_dir_or_packets.partNN.jsonl.gz ...>

`--names` maps entity iid -> display name (resolve them with `capture_decode.EntityNamer`, which needs
client_gamelogic.dat + the full string tables) so the combat code knows each monster's name.

Reads the privacy-scrubbed records written by `ddo_offline.capture_decode` (Shipwreck Shore -> The Grotto
-> Korthos run) and writes:

* data/zones/the_grotto.json.gz       existing zone-in stream + every dungeon entity from the live run
                                       (doors, levers, traps, chest, Jeets, Sahuagin ...), placed where the
                                       live server first showed them
* data/quests/the_grotto.json.gz      quest beats: trigger -> captured server responses (objectives,
                                       banners, dialogue windows, door/trap/chest state), with relative delays

Beat times below come from docs/GROTTO_DECODED.md (the decoded objective chain of that session).
"""

from __future__ import annotations

import gzip
import json
import math
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ddo_offline.ddo_world_flow import build_entity_move_53, parse_entity_53, parse_physics_75  # noqa: E402

PORT = 9062
# Beach and dungeon are one instance in the live game; the instance loads at ~182 s and the player
# drops into the dungeon (landblock 0x01E3A45F) at 356 s. Keep only objects placed in the dungeon.
DUNGEON_T0, DUNGEON_T1 = 180.0, 720.0
DUNGEON_LANDBLOCK = 0x01E3A45F
LIVE_PLAYER_IID = "2817080000002a02"
LIVE_PLAYER_NAME = "Monkfoot [M]"
REF_PLAYER_NAME = "Litefoot [M]"  # same length; swapped for the offline character's name at runtime


def scrub(d_hex: str) -> str:
    live = (bytes([len(LIVE_PLAYER_NAME)]) + LIVE_PLAYER_NAME.encode("utf-16-le")).hex()
    ref = (bytes([len(REF_PLAYER_NAME)]) + REF_PLAYER_NAME.encode("utf-16-le")).hex()
    return d_hex.replace(live, ref)


def is_social_feed(h: str, d: str) -> bool:
    return h.startswith("0140") and len(d) >= 10 and d[6:10] == "af85"
PROP_DEATH_LIFE_STATE = 0x10000E0C
GROTTO_STREAM = ROOT / "data" / "zones" / "the_grotto.json.gz"
QUEST_OUT = ROOT / "data" / "quests" / "the_grotto.json.gz"

# --------------------------------------------------------------------------- beat definitions
# trigger kinds: use(iid) | area(t: player position at that time) | kills(t0, t1: who died then)
#                | after(beat, delay) | conversation(npc_iid, groups=[(t0,t1)...], end=(t0,t1))
BEATS: list[dict] = [
    {"id": "cellimas_intro", "kind": "conversation", "npc": "e44791b104002a03",
     "groups": [(365.15, 365.30), (365.85, 366.00), (367.35, 367.45), (367.90, 368.00)],
     "window": (368.70, 372.35)},
    {"id": "crevice", "kind": "area", "at": 406.93, "window": (406.85, 407.00)},
    {"id": "gate_lever", "kind": "use", "iid": "f4000001384e1a04", "window": (426.15, 427.80)},
    {"id": "door_lever_objective", "kind": "area", "at": 440.88, "window": (440.80, 440.95)},
    {"id": "door_lever", "kind": "use", "iid": "f5000001384e1a04", "window": (442.10, 444.50), "optional": True},
    {"id": "ambush", "kind": "kills", "between": (455.0, 513.0), "window": (513.15, 513.30)},
    {"id": "locked_door_found", "kind": "area", "at": 526.18, "window": (526.10, 526.30)},
    {"id": "key", "kind": "use", "iid": "e84791b104002a03", "window": (535.10, 535.70), "near_at": 535.16},
    {"id": "unlock_exit", "kind": "use", "iid": "0e000001384e1a04", "window": (545.50, 547.25)},
    {"id": "rest_shrine_found", "kind": "area", "at": 549.36, "window": (549.30, 549.45)},
    {"id": "rest", "kind": "use", "iid": "01000001384e1a04", "window": (551.40, 563.50), "optional": True},
    {"id": "trap_found", "kind": "area", "at": 569.56, "window": (569.50, 569.60)},
    {"id": "jeets_trap", "kind": "conversation", "npc": "934891b104002a03",
     "groups": [(571.00, 571.30), (572.10, 572.20)], "window": (573.45, 580.35)},
    {"id": "gate_door", "kind": "use", "iid": "16010001384e1a04", "window": (583.20, 584.85)},
    {"id": "antechamber", "kind": "area", "at": 602.35, "window": (602.30, 604.10)},
    {"id": "high_priestess", "kind": "kills", "between": (605.0, 620.0), "window": (620.10, 620.20)},
    {"id": "chest", "kind": "use", "iid": "0d000001384e1a04", "window": (640.70, 642.90), "optional": True},
    # Taking the loot (`33 00 12 84 <item>`): items are created into the inventory. Outside the step order.
    {"id": "take_loot", "kind": "request", "pattern": "0033001284", "after": "chest", "unordered": True,
     "window": (644.62, 644.80)},
    {"id": "passage", "kind": "area", "at": 671.84, "window": (671.60, 671.90)},
    {"id": "search", "kind": "area", "at": 685.39, "window": (685.30, 687.85), "radius": 5.0},
    # The secret door's creation was lost from the capture too: walking into the doorway counts.
    {"id": "secret_door", "kind": "use", "iid": "374b91b104002a03", "window": (688.80, 690.40), "near_at": 689.0},
    {"id": "cellimas_end", "kind": "conversation", "npc": "e44791b104002a03",
     "groups": [(702.40, 702.45), (703.15, 703.25)], "window": (704.30, 708.30), "xp": 545},
]
AREA_RADIUS = 8.0
# Messages that only belong to the live player's combat or chat are never replayed.
SKIP_TEXT_PREFIX = ("You attack", "#1:^", "#3:^", "You roll", "^ ", "(#1")


def load_records(paths: list[Path]) -> list[dict]:
    files: list[Path] = []
    for p in paths:
        files.extend(sorted(p.glob("packets.part*.jsonl.gz")) if p.is_dir() else [p])
    recs: list[dict] = []
    for f in files:
        with gzip.open(f, "rt", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    recs.append(json.loads(line))
    recs.sort(key=lambda r: r.get("t", 0.0))
    return [r for r in recs if r.get("port") == PORT]


def _pieces(r: dict) -> list[tuple[bytes, bytes]]:
    return [(bytes.fromhex(h), bytes.fromhex(d)) for h, d in r.get("pieces", [])]


def is_creation(h: bytes) -> bool:
    return len(h) >= 16 and h[:6] == b"\x04\x00\x01\x00\x00\x00" and h[14:16] == b"\x80\x83"


def is_move53(h: bytes) -> bool:
    return len(h) >= 14 and h[:3] == b"\x03\x00\x02" and h[13] == 0x53


def player_positions(recs: list[dict]) -> list[tuple[float, float, float, float]]:
    out = []
    for r in recs:
        if r["dir"] != "S->C":
            continue
        for h, d in _pieces(r):
            if h[:3] == b"\x03\x40\x05" and len(h) >= 6 and h[5] == 0x75:
                ph = parse_physics_75(d)
                if ph:
                    out.append((r["t"], float(ph["x"]), float(ph["y"]), float(ph["z"])))
    return out


def pos_at(positions, t: float) -> tuple[float, float, float]:
    best = min(positions, key=lambda p: abs(p[0] - t))
    return best[1], best[2], best[3]


def deaths(recs: list[dict]) -> dict[str, float]:
    from ddo_offline.wire_properties import read_prop_id

    died: dict[str, float] = {}
    for r in recs:
        if r["dir"] != "S->C":
            continue
        for h, d in _pieces(r):
            if len(h) >= 14 and h[:4] == b"\x04\x00\x01\x00" and len(d) >= 3:
                try:
                    pid, pos = read_prop_id(d, 1)
                except Exception:
                    continue
                if pid == PROP_DEATH_LIFE_STATE and d[pos : pos + 2] == b"\x00\x03":
                    died.setdefault(h[6:14].hex(), r["t"])
    return died


PROP_TOTAL_XP = 0x10000CDC


def is_total_xp(h: bytes, d: bytes) -> bool:
    """`02 40 .. 5e` player property update of Character_TotalXP (the live character's own total)."""
    if h[:2] != b"\x02\x40" or len(h) < 7 or h[6] != 0x5E or len(d) < 3:
        return False
    from ddo_offline.wire_properties import read_prop_id

    try:
        return read_prop_id(d, 1)[0] == PROP_TOTAL_XP
    except Exception:
        return False


def window_pieces(recs, t0: float, t1: float, base_t: float, monsters: set[str]) -> list[dict]:
    """Server responses in [t0, t1]: UI messages + non-monster entity state (+ new items)."""
    from ddo_offline.capture_decode import decode_ui_message

    out: list[dict] = []
    for r in recs:
        if r["dir"] != "S->C" or not (t0 <= r["t"] <= t1):
            continue
        keep: list[list[str]] = []
        for h, d in _pieces(r):
            if h[:2] in (b"\x02\x40", b"\x02\x50"):
                if is_total_xp(h, d):
                    continue  # XP is awarded by the runner (offline character's own total)
                ui = decode_ui_message(h, d)
                if ui and ui["kind"] == "panel" and len(d) < 120:
                    continue  # floating combat numbers / "Hit!" panels
                if ui and ui["kind"] == "system_text":
                    txt = d.decode("utf-16-le", "ignore")
                    if any(s in txt for s in SKIP_TEXT_PREFIX):
                        continue
                keep.append([h.hex(), scrub(d.hex())])
            elif len(h) >= 14 and h[:2] == b"\x04\x00" and h[2:4] in (b"\x01\x00", b"\x02\x00"):
                iid = h[6:14].hex()
                if iid in monsters or iid.endswith("2a02"):
                    continue
                keep.append([h.hex(), scrub(d.hex())])
            elif is_move53(h):
                iid = h[5:13].hex()
                if iid in monsters or iid.endswith("2a02"):
                    continue
                keep.append([h.hex(), scrub(d.hex())])
        if keep:
            out.append({"delay": round(max(0.0, r["t"] - base_t), 3), "pieces": keep})
    return out


def main(argv: list[str]) -> int:
    names: dict[str, str] = {}
    if argv[:1] == ["--names"] and len(argv) >= 2:
        raw = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
        for k, v in raw.items():
            nm = v[3] if isinstance(v, list) else str(v)
            if nm:
                names[k] = nm
        argv = argv[2:]
    if not argv:
        print(__doc__)
        return 2
    recs = load_records([Path(a) for a in argv])
    print(f"{len(recs):,} records on port {PORT}")
    with gzip.open(GROTTO_STREAM, "rt", encoding="utf-8") as fh:
        base_stream: list[dict] = json.load(fh)
    # Keep only the original zone-in entries if this script already ran.
    base_stream = [e for e in base_stream if e.get("kind") != "live_population"]
    for e in base_stream:
        e["pieces"] = [p for p in e["pieces"] if not is_social_feed(p[0], p[1])]

    old_iids: set[str] = set()
    old_npc_by_did: dict[int, str] = {}
    for e in base_stream:
        for hh, dh in e["pieces"]:
            h, d = bytes.fromhex(hh), bytes.fromhex(dh)
            if is_creation(h) and len(d) >= 13:
                iid = h[6:14].hex()
                old_iids.add(iid)
                did = struct.unpack_from("<I", d, 9)[0]
                if iid.endswith("2a03"):
                    old_npc_by_did.setdefault(did, iid)

    # ---- population
    created: dict[str, tuple[float, bytes, bytes, int]] = {}
    first_move: dict[str, tuple[bytes, bytes, dict]] = {}
    for r in recs:
        if r["dir"] != "S->C" or not (DUNGEON_T0 <= r["t"] <= DUNGEON_T1):
            continue
        for h, d in _pieces(r):
            if is_creation(h) and len(d) >= 13:
                created.setdefault(h[6:14].hex(), (r["t"], h, d, struct.unpack_from("<I", d, 9)[0]))
            elif is_move53(h):
                mv = parse_entity_53(d)
                if mv and "parent_iid" not in mv:
                    first_move.setdefault(h[5:13].hex(), (h, d, mv))

    iid_map: dict[str, str] = {LIVE_PLAYER_IID: "PLAYER"}
    pop_pieces: list[list[str]] = []
    spawns: list[dict] = []
    for iid, (t, h, d, did) in sorted(created.items(), key=lambda kv: kv[1][0]):
        if iid.endswith("2a02") or iid in old_iids:
            continue
        if iid.endswith("2a03") and did in old_npc_by_did:
            iid_map[iid] = old_npc_by_did[did]  # e.g. Cellimas already exists in the zone-in stream
            continue
        if iid not in first_move:
            continue  # inventory / loot items (no world position) are created by their beat
        mh, md, mv = first_move[iid]
        if int(mv["landblock"]) != DUNGEON_LANDBLOCK:
            continue  # beach (Shipwreck Shore) object
        if mv.get("quat") is not None:
            move = bytes(mh[:3]) + b"\x00\x00" + bytes(mh[5:]) + md  # static object with full rotation
        else:
            move = build_entity_move_53(
                0, bytes.fromhex(iid), int(mv["landblock"]), float(mv["x"]), float(mv["y"]), float(mv["z"]),
                int(mv.get("yaw", 0)), pos_flags=int(mv["pos_flags"]) & ~0x08, room=mv.get("room"),
                game_time=float(mv["time"]),
            )
        hdr_len = 16
        pop_pieces.append([h.hex(), d.hex()])
        pop_pieces.append([move[:hdr_len].hex(), move[hdr_len:].hex()])
        spawns.append({"iid": iid, "did": did, "x": mv["x"], "y": mv["y"], "z": mv["z"], "room": mv.get("room")})

    # Monsters whose creation packets were lost from the capture (Wi-Fi capture drops) but that the
    # player fought: clone a creation of the same kind (most common DID in the same kill group).
    died_all = deaths(recs)
    for spec in BEATS:
        if spec["kind"] != "kills":
            continue
        a, z = spec["between"]
        group = [i for i, t in died_all.items() if a <= t <= z]
        dids = [created[i][3] for i in group if i in created]
        if not dids:
            continue
        tmpl_did = max(set(dids), key=dids.count)
        tmpl_iid = next(i for i in group if i in created and created[i][3] == tmpl_did)
        _t, th, td, _did = created[tmpl_iid]
        for iid in group:
            if iid in created or iid not in first_move:
                continue
            old_b, new_b = bytes.fromhex(tmpl_iid), bytes.fromhex(iid)
            mh, md, mv = first_move[iid]
            move = build_entity_move_53(
                0, new_b, int(mv["landblock"]), float(mv["x"]), float(mv["y"]), float(mv["z"]),
                int(mv.get("yaw", 0)), pos_flags=int(mv["pos_flags"]) & ~0x08, room=mv.get("room"),
                game_time=float(mv["time"]),
            )
            pop_pieces.append([th.replace(old_b, new_b).hex(), td.replace(old_b, new_b).hex()])
            pop_pieces.append([move[:16].hex(), move[16:].hex()])
            spawns.append({"iid": iid, "did": tmpl_did, "x": mv["x"], "y": mv["y"], "z": mv["z"],
                           "room": mv.get("room"), "cloned_from": tmpl_iid})

    entries = list(base_stream)
    chunk: list[list[str]] = []
    size = 0
    for p in pop_pieces:
        n = (len(p[0]) + len(p[1])) // 2
        if chunk and size + n > 900:
            entries.append({"kind": "live_population", "seq": 0, "pieces": chunk})
            chunk, size = [], 0
        chunk.append(p)
        size += n
    if chunk:
        entries.append({"kind": "live_population", "seq": 0, "pieces": chunk})

    # ---- quest beats
    died = deaths(recs)
    monsters = {iid for iid in died}
    positions = player_positions(recs)
    beats_out: list[dict] = []
    for spec in BEATS:
        b: dict = {"id": spec["id"], "kind": spec["kind"], "optional": bool(spec.get("optional"))}
        if spec.get("unordered"):
            b["unordered"] = True
        if spec.get("after"):
            b["after"] = spec["after"]
        if spec.get("pattern"):
            b["pattern"] = spec["pattern"]
        t0, t1 = spec["window"]
        if spec["kind"] == "use":
            b["iid"] = iid_map.get(spec["iid"], spec["iid"])
            if spec.get("near_at"):
                # The object's creation was lost from the capture: also fire when the player reaches it.
                b["pos"] = pos_at(positions, spec["near_at"])
                b["radius"] = 3.0
        elif spec["kind"] == "area":
            b["pos"] = pos_at(positions, spec["at"])
            b["radius"] = spec.get("radius", AREA_RADIUS)
        elif spec["kind"] == "kills":
            a, z = spec["between"]
            present = {sp["iid"] for sp in spawns} | old_iids
            b["iids"] = sorted(i for i, t in died.items() if a <= t <= z and i in present)
        elif spec["kind"] == "conversation":
            b["npc"] = iid_map.get(spec["npc"], spec["npc"])
            b["groups"] = [window_pieces(recs, g0, g1, g0, monsters) for g0, g1 in spec["groups"]]
        b["response"] = window_pieces(recs, t0, t1, t0, monsters)
        if spec.get("xp"):
            b["xp"] = spec["xp"]
        beats_out.append(b)
        n = sum(len(x["pieces"]) for x in b["response"])
        print(f"  beat {spec['id']:22s} {spec['kind']:12s} {n:3d} pieces")

    for sp in spawns:
        src = sp.get("cloned_from", sp["iid"])
        if names.get(src):
            sp["name"] = names[src]
    with gzip.open(GROTTO_STREAM, "wt", encoding="utf-8") as fh:
        json.dump(entries, fh, separators=(",", ":"))
    QUEST_OUT.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(QUEST_OUT, "wt", encoding="utf-8") as fh:
        json.dump(
            {"zone": "the_grotto", "live_player_iid": LIVE_PLAYER_IID, "live_player_name": REF_PLAYER_NAME,
             "iid_map": iid_map, "beats": beats_out, "spawns": spawns},
            fh, separators=(",", ":"),
        )
    print(f"population: {len(spawns)} entities appended ({len(entries) - len(base_stream)} entries); "
          f"iid remaps: {len(iid_map) - 1}")
    print(f"wrote {GROTTO_STREAM.relative_to(ROOT)} and {QUEST_OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

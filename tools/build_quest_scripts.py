"""Derive quest scripts automatically from a decoded live capture session.

Usage:
    python tools/build_quest_scripts.py --db strings.db [--names iid_names.json] <session dir> [slug ...]

For each quest visit in the session (default: every Korthos quest except The Grotto, whose script is
hand-tuned by build_grotto_quest.py), this writes:

* data/zones/<slug>.json.gz    zone-in burst + full population from the SAME visit, so every object and
                               NPC the script refers to exists with the same id
* data/quests/<slug>.json.gz   the quest's steps

How steps are derived:
* Every time the server sent an objective/banner update, that is a step. Its response is everything
  the server sent from the trigger until just after the update (objectives, banners, door/trap/chest
  state, items, text).
* The trigger is whatever the player did right before:
  - a dialogue: the NPC they used + each dialogue window they clicked through -> `conversation`
  - an object they used in the previous 15 s -> `use`
  - monsters dying in the previous 2 s -> `kills` (every monster killed since the previous step)
  - otherwise reaching the spot they were standing on -> `area`
* XP: Character_TotalXP increases in the step become the step's `xp` (the live total itself is not replayed).
"""

from __future__ import annotations

import gzip
import json
import sys
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import build_grotto_quest as G  # noqa: E402
import build_zone_streams as Z  # noqa: E402
from ddo_offline.capture_decode import annotate, load_string_tokens  # noqa: E402

DEFAULT_SLUGS = ("heyton_s_rest", "the_storehouse_s_secret", "the_cannith_crystal", "redemption", "stopping_the_sahuagin")
CLUSTER_SEC = 1.0
USE_LOOKBACK_SEC = 15.0
KILL_LOOKBACK_SEC = 4.0
DIALOG_REPLY_SEC = 1.0


def _ui_events(recs: list[dict], tokens) -> list[tuple[float, str, list[str]]]:
    out = []
    for r in recs:
        if r["dir"] != "S->C":
            continue
        for h, d in r.get("pieces", []):
            if not h.startswith(("0240", "0250")):
                continue
            n = annotate([(bytes.fromhex(h), bytes.fromhex(d))], "S->C", tokens)
            for u in n.get("ui", []):
                if u["kind"] in ("banner", "objectives", "dialogue"):
                    out.append((r["t"], u["kind"], n.get("strings", [])))
    return out


def _client_actions(recs: list[dict]) -> list[tuple[float, str, str]]:
    """(t, 'use'|'click', iid) from the client's movement frames and requests."""
    out = []
    last_use: dict[str, float] = {}
    for r in recs:
        if r["dir"] != "C->S":
            continue
        for h, d in r.get("pieces", []):
            b = bytes.fromhex(d)
            if h.startswith("0340") and h[10:12] == "27":
                j = b.find(b"\x64\x8d")
                if j >= 0 and b[j + 2 : j + 10] != b"\x00" * 8:
                    iid = b[j + 2 : j + 10].hex()
                    if r["t"] - last_use.get(iid, -99) > 3.0:  # the frame repeats while the use is held
                        out.append((r["t"], "use", iid))
                    last_use[iid] = r["t"]
            elif h.startswith("0240") and b"\x00\x01\x00\x73\x85" in b:
                out.append((r["t"], "click", ""))
    return out


def _compact_uint(b: bytes, pos: int) -> int:
    """Turbine compact uint: `0xxxxxxx` (1 byte), `10xxxxxx xxxxxxxx` (2 bytes), else 4 bytes."""
    b0 = b[pos]
    if b0 < 0x80:
        return b0
    if b0 < 0xC0:
        return ((b0 & 0x3F) << 8) | b[pos + 1]
    return ((b0 & 0x3F) << 24) | (b[pos + 1] << 16) | (b[pos + 2] << 8) | b[pos + 3]


def _xp_changes(recs: list[dict]) -> list[tuple[float, int]]:
    """Character_TotalXP updates (`02 40 .. 5e`, `00 4c dc <compact uint>`): live 81 d6 = 470."""
    out = []
    last = None
    for r in recs:
        if r["dir"] != "S->C":
            continue
        for h, d in r.get("pieces", []):
            hb, db = bytes.fromhex(h), bytes.fromhex(d)
            if G.is_total_xp(hb, db) and len(db) >= 4:
                val = _compact_uint(db, 3)
                if last is not None and val > last:
                    out.append((r["t"], val - last))
                last = val
    return out


def derive_beats(recs: list[dict], tokens, monsters_died: dict[str, float], positions, monsters: set[str],
                 present: set[str], xp: Optional[list[tuple[float, int]]] = None) -> list[dict]:
    """`xp`: XP gains during this visit, computed over the whole session (the first update inside a
    visit is still a gain relative to the previous zone)."""
    ui = _ui_events(recs, tokens)
    acts = _client_actions(recs)
    if xp is None:
        xp = _xp_changes(recs)
    milestones = [t for t, k, _ in ui if k in ("banner", "objectives")]
    dialogs = [t for t, k, _ in ui if k == "dialogue"]
    clusters: list[float] = []
    for t in milestones:
        if not clusters or t - clusters[-1] > CLUSTER_SEC:
            clusters.append(t)

    beats: list[dict] = []
    used_actions: set[int] = set()
    prev_t = recs[0]["t"] if recs else 0.0
    prev_c = prev_t
    conv_n = 0
    for c in clusters:
        start = max(prev_t, c - USE_LOOKBACK_SEC)
        window_end = c + CLUSTER_SEC
        beat: dict = {}
        # Conversation: a dialogue window in the lead-up, opened by using an NPC
        # Conversation: the player used an NPC and a dialogue window answered within a few seconds.
        opener = None
        for i, (t, k, iid) in enumerate(acts):
            if (k == "use" and prev_c <= t < c and i not in used_actions and iid.endswith("2a03")
                    and iid not in monsters and any(t <= dt <= t + 5.0 for dt in dialogs)):
                opener = i
                break
        conv_dialogs = [dt for dt in dialogs if opener is not None and acts[opener][0] <= dt < c]
        if conv_dialogs:
            if opener is not None:
                used_actions.add(opener)
                npc = acts[opener][2]
                clicks = [t for t, k, _ in acts if k == "click" and acts[opener][0] < t < c]
                groups = []
                g0 = conv_dialogs[0]
                groups.append(G.window_pieces(recs, g0 - 0.05, g0 + 0.3, g0 - 0.05, monsters))
                for ct in clicks:
                    nxt = [t for t in conv_dialogs if ct < t <= ct + DIALOG_REPLY_SEC]
                    if nxt:
                        groups.append(G.window_pieces(recs, nxt[0] - 0.05, nxt[0] + 0.3, nxt[0] - 0.05, monsters))
                last_click = clicks[-1] if clicks else c - 0.05
                conv_n += 1
                beat = {"id": f"talk_{conv_n}", "kind": "conversation", "npc": npc, "groups": groups,
                        "response": G.window_pieces(recs, last_click + 0.01, window_end, last_click + 0.01, monsters)}
        if not beat:
            use_i = max(
                (i for i, (t, k, iid) in enumerate(acts)
                 if k == "use" and start <= t <= c and i not in used_actions
                 and iid not in monsters and not iid.endswith("2a02")
                 # world objects only: static ids, or NPCs/objects placed in the zone (not inventory items)
                 and (not iid.endswith("2a03") or iid in present)),
                default=None,
            )
            killed = [i for i, t in monsters_died.items() if prev_t < t <= c and i in present]
            recent_kill = any(c - KILL_LOOKBACK_SEC <= monsters_died[i] <= c for i in killed)
            if recent_kill and killed:
                beat = {"kind": "kills", "iids": sorted(killed),
                        "response": G.window_pieces(recs, c - 0.05, window_end, c - 0.05, monsters)}
            elif use_i is not None:
                used_actions.add(use_i)
                t_use, _, iid = acts[use_i]
                beat = {"kind": "use", "iid": iid,
                        "response": G.window_pieces(recs, t_use + 0.01, window_end, t_use + 0.01, monsters)}
            else:
                beat = {"kind": "area", "pos": G.pos_at(positions, c), "radius": G.AREA_RADIUS,
                        "response": G.window_pieces(recs, c - 0.05, window_end, c - 0.05, monsters)}
        beat.setdefault("id", f"step_{len(beats) + 1}_{beat['kind']}")
        beat["optional"] = False
        beat["_t"] = c
        beats.append(beat)
        prev_t = window_end
        prev_c = c
    # XP: each Character_TotalXP increase goes to the step closest in time (completion XP often lands
    # a few seconds after the last objective update).
    for t, v in xp:
        if beats:
            b = min(beats, key=lambda bb: abs(bb["_t"] - t))
            b["xp"] = b.get("xp", 0) + v
    for b in beats:
        b.pop("_t", None)
    return beats


def main(argv: list[str]) -> int:
    db = None
    names: dict[str, str] = {}
    while argv[:1] in (["--db"], ["--names"]):
        if argv[0] == "--db":
            db = Path(argv[1])
        else:
            for k, v in json.loads(Path(argv[1]).read_text(encoding="utf-8")).items():
                nm = v[3] if isinstance(v, list) else str(v)
                if nm:
                    names[k] = nm
        argv = argv[2:]
    if not argv:
        print(__doc__)
        return 2
    session_dir, slugs = Path(argv[0]), tuple(argv[1:]) or DEFAULT_SLUGS
    tokens = load_string_tokens(db)
    if not tokens:
        print("need --db with the full string tables")
        return 2
    all_recs = Z.load_records([session_dir])
    xp_all = _xp_changes(all_recs)
    sessions = Z.split_sessions(all_recs)
    # Name every visit (same rules as build_zone_streams) and keep the largest visit per quest.
    chosen: dict[str, dict] = {}
    for s in sessions:
        counts: dict[str, int] = {}
        for r in s["recs"]:
            if r["dir"] != "S->C":
                continue
            for h, d in r.get("pieces", []):
                if h.startswith(("0240", "0250")):
                    for txt in annotate([(bytes.fromhex(h), bytes.fromhex(d))], "S->C", tokens).get("strings", []):
                        if txt in Z.ZONES or txt in Z.ZONE_HINTS:
                            counts[txt] = counts.get(txt, 0) + 1
        hint = next((Z.ZONE_HINTS[t] for t in Z.ZONE_HINTS if counts.get(t)), None)
        name = hint[0] if hint else (max(counts, key=counts.get) if counts else "")
        slug = hint[1] if hint else Z.ZONES.get(name, "")
        if slug in slugs and (slug not in chosen or len(s["recs"]) > len(chosen[slug]["recs"])):
            s["slug"], s["name"] = slug, name
            chosen[slug] = s

    for slug in slugs:
        s = chosen.get(slug)
        if s is None:
            print(f"  {slug}: not in this session")
            continue
        recs = s["recs"]
        entries, spawns = Z.build_stream(s)
        for sp in spawns:
            if names.get(sp["iid"]):
                sp["name"] = names[sp["iid"]]
        died = G.deaths(recs)
        present = {sp["iid"] for sp in spawns}
        for e in entries:
            for h, _ in e["pieces"]:
                if h.startswith("040001000000") and h[28:32] == "8083":
                    present.add(h[12:28])
        moves = [r["t"] for r in recs if r["dir"] == "C->S" and r.get("move")]
        t_in, t_out = (moves[0], moves[-1] + 10.0) if moves else (s["t0"], s["t1"])
        own_times = [r["t"] for r in recs if r["dir"] == "S->C"]
        # XP updates sent by this zone's server while the player was in it
        xp_here = [(t, v) for t, v in xp_all if t_in <= t <= t_out and any(abs(x - t) < 0.05 for x in own_times)]
        beats = derive_beats(recs, tokens, died, G.player_positions(recs), set(died), present, xp_here)
        with gzip.open(ROOT / "data" / "zones" / f"{slug}.json.gz", "wt", encoding="utf-8") as fh:
            json.dump(entries, fh, separators=(",", ":"))
        with gzip.open(ROOT / "data" / "quests" / f"{slug}.json.gz", "wt", encoding="utf-8") as fh:
            json.dump({"zone": slug, "name": s["name"], "live_player_iid": G.LIVE_PLAYER_IID,
                       "live_player_name": G.REF_PLAYER_NAME, "iid_map": {}, "beats": beats, "spawns": spawns,
                       "derived": "auto (tools/build_quest_scripts.py)"}, fh, separators=(",", ":"))
        kinds = {}
        for b in beats:
            kinds[b["kind"]] = kinds.get(b["kind"], 0) + 1
        xp = sum(b.get("xp", 0) for b in beats)
        print(f"  {slug}: {len(entries)} stream entries, {len(spawns)} extra entities, "
              f"{len(beats)} steps {kinds}, {xp} XP")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

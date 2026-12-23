"""Co-Op: show the other players of a hosted session in each other's worlds.

The server already runs one independent zone session per connected client. This module makes those
sessions see each other:

* **Spawn.** When two players are in the same zone, each client is sent a creation of the other
  player's character the way the live server shows other players (decoded from 20 live creations):
  `04 10 <channel> <seq 0> <frag> <count> <iid> 80 83` fragments of 436 bytes, a "remote view"
  property collection (`00 <count> <props>`; data/coop_player_template.json, built from a real
  captured player and scrubbed) with the guest's own name, head/hair/colours, level and hit points,
  then the equipment section. Without the template it falls back to the player's own spawn message.
* **Movement.** Each server tick, a player's position (tracked by their own physics, see
  `LiveZoneCombatState.handle_movement_packet`) is relayed to the others as a `03 00 02 <seq> <iid> 53`
  movement update, the message live uses for other players and monsters.
* **Leaving.** Removed like live removes any object: `04 04 <channel> <next seq> <iid> 6c 01 00`.
  The next creation of that player uses the next channel number with sequence 0 (as live does).
* **Chat.** Say chat is relayed to the other players in the same zone as a chat line with the name.

Live sends other players with more state (equipment, animations, party membership) that is not decoded
yet; those are the next steps once two-player captures exist.
"""

from __future__ import annotations

import json
import struct
import time
from pathlib import Path
from typing import Iterable, Optional

from .ddo_world_flow import (
    DEFAULT_DATA_DIR,
    _REF_ENTITY_DID,
    _load_stream,
    _patch_8083_player_appearance,
    build_entity_move_53,
)

# Resend a stationary player's position this often, so a late or dropped update heals itself.
POSITION_REFRESH_SEC = 1.0
HIDDEN_Z = -5000.0

_SPAWN_TEMPLATE: Optional[tuple[bytes, bytes]] = None
_REMOTE_TEMPLATE: Optional[dict] = None
FRAGMENT_SIZE = 0x1B4  # live splits creations into 436-byte fragments
# Properties the template must not carry over: the guest's own values replace them.
_IDENTITY_NAMES = ("Name", "Name_Qualified", "Appearance_InstanceList", "Character_TotalLevel", "MaxHitPoints",
                   "MaxHitPoints_Base", "SpellPoints")


def _remote_template(data_dir: Path = DEFAULT_DATA_DIR) -> Optional[dict]:
    global _REMOTE_TEMPLATE
    if _REMOTE_TEMPLATE is None:
        try:
            _REMOTE_TEMPLATE = json.loads((data_dir / "coop_player_template.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _REMOTE_TEMPLATE = {}
    return _REMOTE_TEMPLATE or None


def build_remote_player_body(transfer, cs=None, data_dir: Path = DEFAULT_DATA_DIR) -> Optional[bytes]:
    """The `80 83` body live sends for ANOTHER player, filled in with `transfer`'s character."""
    from .ddo_world_flow import _APPEARANCE_AND_NAME_PIDS, _extract_raw_props_from_roster_34
    from .wire_properties import encode_packed_uint, encode_prop

    tpl = _remote_template(data_dir)
    if tpl is None:
        return None
    guest = _extract_raw_props_from_roster_34(transfer.roster_34_blob) if transfer.roster_34_blob else {}
    by_name = {name: (pid, ptype) for pid, name, ptype, _raw in tpl["props"]}
    replaced = set(guest) | {by_name[n][0] for n in _IDENTITY_NAMES if n in by_name}
    props = [bytes.fromhex(raw) for pid, _n, _t, raw in tpl["props"] if pid not in replaced]
    props += [guest[pid] for pid in sorted(guest)]
    level = int(getattr(cs, "level", 1) or 1)
    for name, value in (("Character_TotalLevel", level),
                        ("MaxHitPoints", getattr(cs, "max_hp", None)),
                        ("MaxHitPoints_Base", getattr(cs, "max_hp", None)),
                        ("SpellPoints", getattr(cs, "max_sp", None))):
        if name in by_name and value is not None:
            props.append(encode_prop(by_name[name][0], by_name[name][1], int(value)))
    if 0x0000011C not in guest:  # no roster appearance: at least show the name
        props.append(encode_prop(0x0000011C, "StringInfo", str(transfer.char_name or "Adventurer")))
    coll = b"\x00" + encode_packed_uint(len(props)) + b"".join(props)
    header = bytearray(bytes.fromhex(tpl["header"]))
    struct.pack_into("<I", header, 9, int(transfer.entity_did) & 0xFFFFFFFF)
    return bytes(header) + b"\x73" + struct.pack("<I", len(coll)) + coll + bytes.fromhex(tpl["tail"])


def _len_after_2byte_op(prefix_len: int, n: int) -> bytes:
    """Length after a 2-byte op, as live encodes it: u16 LE, or `0x80|hi lo` (+ pad to even) from 0x80."""
    if n < 0x80:
        return struct.pack("<H", n)
    out = bytes([0x80 | ((n >> 8) & 0x7F), n & 0xFF])
    return out + (b"\x00" if (prefix_len + 2) & 1 else b"")


def build_remote_player_create(channel: int, iid: bytes, body: bytes) -> list[bytes]:
    """`80 83` creation sub-objects: one `04 00` if it fits, else `04 10` fragments like live."""
    if len(body) <= FRAGMENT_SIZE:
        prefix = b"\x04\x00" + struct.pack("<HH", channel & 0xFFFF, 0) + iid[:8] + b"\x80\x83"
        return [prefix + _len_after_2byte_op(len(prefix), len(body)) + body]
    chunks = [body[i : i + FRAGMENT_SIZE] for i in range(0, len(body), FRAGMENT_SIZE)]
    subs = []
    for idx, chunk in enumerate(chunks):
        prefix = b"\x04\x10" + struct.pack("<HH", channel & 0xFFFF, 0) + bytes([idx, len(chunks)]) + iid[:8]
        if idx == 0:
            prefix += b"\x80\x83"
        subs.append(prefix + _len_after_2byte_op(len(prefix), len(chunk)) + chunk)
    return subs


def build_remote_player_remove(channel: int, seq: int, iid: bytes) -> bytes:
    """`04 04 <channel> <seq> <iid> 6c 01 00`: live's 'remove this object' (bursts of them on zone exit)."""
    return b"\x04\x04" + struct.pack("<HH", channel & 0xFFFF, seq & 0xFFFF) + iid[:8] + b"\x6c\x01\x00"


def _self_spawn_template(data_dir: Path = DEFAULT_DATA_DIR) -> Optional[tuple[bytes, bytes]]:
    """The player's own `04 40 .. 80 83` avatar creation from the Enter World stream."""
    global _SPAWN_TEMPLATE
    if _SPAWN_TEMPLATE is None:
        for entry in _load_stream(data_dir / "enter_world_logon.json.gz"):
            for h_hex, d_hex in entry.get("pieces", []):
                h = bytes.fromhex(h_hex)
                if len(h) >= 8 and h[:2] == b"\x04\x40" and h[6:8] == b"\x80\x83":
                    _SPAWN_TEMPLATE = (h, bytes.fromhex(d_hex))
                    break
            if _SPAWN_TEMPLATE is not None:
                break
    return _SPAWN_TEMPLATE


def _compact_len(prefix: bytes, n: int) -> bytes:
    if n < 0x80:
        return prefix + bytes([n])
    hdr = prefix + bytes([0x80 | ((n >> 8) & 0x7F), n & 0xFF])
    return hdr + (b"\x00" if len(hdr) & 1 else b"")


def build_other_player_create(seq: int, transfer, data_dir: Path = DEFAULT_DATA_DIR) -> Optional[bytes]:
    """`04 00 02 00 <seq> <iid> 80 83` creation of `transfer`'s character as someone else's avatar."""
    tpl = _self_spawn_template(data_dir)
    if tpl is None:
        return None
    hdr, data = tpl
    if _REF_ENTITY_DID not in data and not transfer.roster_34_blob:
        return None
    _hdr, body = _patch_8083_player_appearance(
        hdr,
        data,
        entity_did=int(transfer.entity_did),
        char_name=str(transfer.char_name),
        gender_enum=int(transfer.gender_enum),
        roster_34_blob=transfer.roster_34_blob,
    )
    prefix = b"\x04\x00\x02\x00" + struct.pack("<H", seq & 0xFFFF) + bytes(transfer.char_iid[:8]) + b"\x80\x83"
    return _compact_len(prefix, len(body)) + body


def _position(cs) -> tuple:
    return (
        int(cs.cell_id),
        round(float(cs.pos_x), 2),
        round(float(cs.pos_y), 2),
        round(float(cs.pos_z), 2),
        int(cs.yaw_byte) & 0xFF,
        int(getattr(cs, "pos_flags", 0)),
        getattr(cs, "room", None),
    )


def build_other_player_move(viewer_cs, mover_cs, iid: bytes, *, hidden: bool = False) -> bytes:
    """`03 00 02 <seq> <iid> 53` placing `mover_cs`'s character in `viewer_cs`'s world."""
    pos_flags = int(getattr(mover_cs, "pos_flags", 0))
    room = getattr(mover_cs, "room", None) if (pos_flags & 0x08) else None
    return build_entity_move_53(
        viewer_cs.next_entity_0300_seq(iid),
        iid,
        int(mover_cs.cell_id),
        float(mover_cs.pos_x),
        float(mover_cs.pos_y),
        HIDDEN_Z if hidden else float(mover_cs.pos_z),
        int(mover_cs.yaw_byte) & 0xFF,
        pos_flags=pos_flags & ~0x08,
        room=room,
        vx=0.0 if hidden else float(getattr(mover_cs, "vel_x", 0.0)),
        vy=0.0 if hidden else float(getattr(mover_cs, "vel_y", 0.0)),
    )


def _in_world(session) -> bool:
    return (
        session.channel == "zone"
        and getattr(session, "zone_spawn_done", False)
        and getattr(session, "combat_state", None) is not None
        and getattr(session, "zone_transfer", None) is not None
    )


def coop_tick(sessions: Iterable, now: Optional[float] = None, data_dir: Path = DEFAULT_DATA_DIR) -> list[tuple]:
    """Spawn, move and remove other players for every in-world session. Returns (channel, endpoint, packet)."""
    from .world_combat import pack_combat_sub_objects

    now = time.time() if now is None else now
    players = [s for s in sessions if _in_world(s)]
    out: list[tuple] = []
    for viewer in players:
        # iid -> {"shown", "channel", "pos", "sent"}: per viewer, the other players its client knows.
        seen: dict[bytes, dict] = viewer.__dict__.setdefault("coop_seen", {})
        vcs = viewer.combat_state
        vt = viewer.zone_transfer
        subs: list[bytes] = []
        present: set[bytes] = set()
        for other in players:
            if other is viewer:
                continue
            ot = other.zone_transfer
            iid = bytes(ot.char_iid[:8])
            if iid == bytes(vt.char_iid[:8]) or ot.zone_slug != vt.zone_slug:
                continue
            present.add(iid)
            ocs = other.combat_state
            st = seen.get(iid)
            if st is None or not st["shown"]:
                channel = (st["channel"] + 1) if st else 1
                body = build_remote_player_body(ot, ocs, data_dir=data_dir)
                if body is not None:
                    create = build_remote_player_create(channel, iid, body)
                else:
                    legacy = build_other_player_create(0, ot, data_dir=data_dir)
                    if legacy is None:
                        continue
                    create = [legacy]
                vcs.entity_0300_seqs.pop(iid, None)  # a new object's movement channel starts at #0
                subs.extend(create)
                st = {"shown": True, "channel": channel, "pos": None, "sent": 0.0, "hp": None}
                seen[iid] = st
            pos = _position(ocs)
            if pos != st["pos"] or now - st["sent"] >= POSITION_REFRESH_SEC:
                subs.append(build_other_player_move(vcs, ocs, iid))
                st["pos"], st["sent"] = pos, now
            cur_hp = int(getattr(ocs, "hp", 0))
            if st.get("hp") != cur_hp:
                from .world_combat import PROP_HIT_POINTS_SHARED, build_entity_prop_sub_object, encode_signed_int32_wire

                subs.append(
                    build_entity_prop_sub_object(
                        vcs.next_entity_seq(iid), iid, PROP_HIT_POINTS_SHARED, encode_signed_int32_wire(cur_hp)
                    )
                )
                st["hp"] = cur_hp
        for iid, st in seen.items():
            if iid not in present and st["shown"]:
                subs.append(build_remote_player_remove(st["channel"], 1, iid))
                st["shown"], st["pos"] = False, None
        if subs:
            # Keep each datagram well under the MTU (a creation fragment is ~450 bytes).
            batch: list[bytes] = []
            size = 0
            for sub in subs:
                if batch and size + len(sub) > 1000:
                    out.append((viewer.channel, viewer.endpoint, pack_combat_sub_objects(viewer, batch)))
                    batch, size = [], 0
                batch.append(sub)
                size += len(sub)
            out.append((viewer.channel, viewer.endpoint, pack_combat_sub_objects(viewer, batch)))
    return out


def relay_say_chat(sessions: Iterable, speaker, text: str) -> list[tuple]:
    """Say chat from `speaker` shown to the other players in the same zone."""
    from .world_combat import build_server_chat_packet

    if not _in_world(speaker) or not text:
        return []
    name = str(speaker.zone_transfer.char_name or "Adventurer")
    line = f"[{name}] says, '{text[:240]}'"
    out = []
    for s in sessions:
        if s is speaker or not _in_world(s) or s.zone_transfer.zone_slug != speaker.zone_transfer.zone_slug:
            continue
        cs = s.combat_state
        out.append((s.channel, s.endpoint, build_server_chat_packet(s, line, seq_u16=cs.next_chat_seq(), msg_counter=cs.next_msg_seq())))
    return out


def relay_combat_action(sessions: Iterable, actor, description: str) -> list[tuple]:
    """Broadcast a combat/spell action notice + facing update to teammates in the same zone."""
    from .world_combat import build_server_chat_sub_object, pack_combat_sub_objects

    if not _in_world(actor) or not description:
        return []
    actor_iid = bytes(actor.zone_transfer.char_iid[:8])
    actor_name = str(actor.zone_transfer.char_name or "Adventurer")
    zslug = actor.zone_transfer.zone_slug
    out: list[tuple] = []
    for s in sessions:
        if s is actor or not _in_world(s) or s.zone_transfer.zone_slug != zslug:
            continue
        vcs = s.combat_state
        subs = [
            build_other_player_move(vcs, actor.combat_state, actor_iid),
            build_server_chat_sub_object(
                vcs.next_chat_seq(), vcs.next_msg_seq(), f"[Party] {actor_name} {description}"
            ),
        ]
        out.append((s.channel, s.endpoint, pack_combat_sub_objects(s, subs)))
    return out


def share_party_kill(
    sessions: Iterable,
    killer,
    monster_name: str,
    xp_reward: int,
    gold_reward: int,
    *,
    max_dist: float = 60.0,
) -> list[tuple]:
    """Share kill XP (`0x839F/0x44`), gold, and reconstructed quest progress across nearby party members."""
    import math
    from .protocol_ui_rpc import build_xp_popup_sub
    from .world_combat import build_server_chat_sub_object, pack_combat_sub_objects

    if not _in_world(killer):
        return []
    kcs = killer.combat_state
    zslug = killer.zone_transfer.zone_slug
    peers = [
        s for s in sessions
        if s is not killer
        and _in_world(s)
        and s.zone_transfer.zone_slug == zslug
        and math.hypot(s.combat_state.pos_x - kcs.pos_x, s.combat_state.pos_y - kcs.pos_y) <= max_dist
    ]
    if not peers:
        return []
    share_gold = max(1, int(gold_reward) // (len(peers) + 1)) if gold_reward > 0 else 0
    out: list[tuple] = []
    for peer in peers:
        pcs = peer.combat_state
        xp_gain = pcs.scale_xp(max(0, int(xp_reward)))
        pcs.xp += xp_gain
        pcs.gold += share_gold
        subs: list[bytes] = []
        if xp_gain > 0:
            subs.append(build_xp_popup_sub(pcs.next_chat_seq(), xp_gain))
        lvl_note = " LEVEL UP!" if pcs.check_level_ups() else ""
        subs.append(
            build_server_chat_sub_object(
                pcs.next_chat_seq(),
                pcs.next_msg_seq(),
                f"[Party] {killer.zone_transfer.char_name} slew {monster_name}! +{xp_gain} XP, +{share_gold} gp.{lvl_note}",
            )
        )
        rq = getattr(peer, "reconstructed_quest", None)
        if rq is not None and not rq.finished:
            rev = rq.on_kill(monster_name)
            if rev:
                if rev.xp_awarded > 0:
                    pcs.xp += pcs.scale_xp(rev.xp_awarded)
                    pcs.check_level_ups()
                    subs.append(build_xp_popup_sub(pcs.next_chat_seq(), rev.xp_awarded))
                if rev.favor_awarded > 0 and rev.patron:
                    pcs.patron_favor[rev.patron] = int(pcs.patron_favor.get(rev.patron, 0)) + rev.favor_awarded
                for ln in rev.messages:
                    subs.append(build_server_chat_sub_object(pcs.next_chat_seq(), pcs.next_msg_seq(), ln))
        out.append((peer.channel, peer.endpoint, pack_combat_sub_objects(peer, subs)))
    return out


def cast_party_heal(
    sessions: Iterable,
    caster,
    heal_amount: int,
    spell_label: str = "Cure Light Wounds",
    target_iid: Optional[bytes] = None,
    radius: float = 15.0,
) -> tuple[list[tuple], list[str]]:
    """Heal a targeted teammate or all injured party members within `radius` (full heal, no self-penalty)."""
    import math
    from .world_combat import (
        PROP_HIT_POINTS,
        build_self_prop_sub_object,
        build_server_chat_sub_object,
        encode_signed_int32_wire,
        pack_combat_sub_objects,
    )

    if not _in_world(caster) or heal_amount <= 0:
        return [], []
    ccs = caster.combat_state
    cname = str(caster.zone_transfer.char_name or "Ally")
    zslug = caster.zone_transfer.zone_slug
    out: list[tuple] = []
    summaries: list[str] = []
    tgt_key = bytes(target_iid[:8]) if target_iid and len(target_iid) >= 8 else b""
    for peer in sessions:
        if peer is caster or not _in_world(peer) or peer.zone_transfer.zone_slug != zslug:
            continue
        piid = bytes(peer.zone_transfer.char_iid[:8])
        pcs = peer.combat_state
        if pcs.hp >= pcs.max_hp or pcs.hp <= 0:
            continue
        dist = math.hypot(pcs.pos_x - ccs.pos_x, pcs.pos_y - ccs.pos_y)
        if tgt_key and piid == tgt_key:
            pass
        elif tgt_key:
            continue
        elif dist > radius:
            continue
        gained = min(pcs.max_hp - pcs.hp, int(heal_amount))
        pcs.hp += gained
        subs = [
            build_self_prop_sub_object(pcs.next_sub_seq(), PROP_HIT_POINTS, encode_signed_int32_wire(pcs.hp)),
            build_server_chat_sub_object(
                pcs.next_chat_seq(), pcs.next_msg_seq(),
                f"[Party Heal] {cname}'s {spell_label} heals you for +{gained} HP! ({pcs.hp}/{pcs.max_hp})",
            ),
        ]
        out.append((peer.channel, peer.endpoint, pack_combat_sub_objects(peer, subs)))
        summaries.append(f"{peer.zone_transfer.char_name} (+{gained} HP)")
    return out, summaries


def party_status_lines(sessions: Iterable, viewer) -> list[str]:
    """Return formatted status lines for all connected in-world players."""
    players = [s for s in sessions if _in_world(s)]
    if not players:
        return ["[Party] No players currently in-world."]
    lines = [f"[Party] Connected adventurers ({len(players)}):"]
    for p in players:
        cs = p.combat_state
        nm = str(p.zone_transfer.char_name or "Adventurer")
        mark = " (you)" if p is viewer else ""
        split = cs.class_split_display() if hasattr(cs, "class_split_display") else f"{cs.class_name} {cs.level}"
        lines.append(
            f"  - {nm}{mark}: {split} | HP {cs.hp}/{cs.max_hp} | SP {cs.sp}/{cs.max_sp} | {p.zone_transfer.zone_slug}"
        )
    return lines

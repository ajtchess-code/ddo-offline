"""Co-Op: show the other players of a hosted session in each other's worlds.

The server already runs one independent zone session per connected client. This module makes those
sessions see each other:

* **Spawn.** When two players are in the same zone, each client is sent a creation of the other
  player's avatar: the same `0x8083` avatar object the server sends a player for themselves
  (`enter_world_logon` #00751, patched with that character's entity, head/hair/colors and name), but
  addressed to the other character's instance id on the regular entity channel
  (`04 00 02 00 <seq> <iid> 80 83`), the way live creates every other object.
* **Movement.** Each server tick, a player's position (tracked by their own physics, see
  `LiveZoneCombatState.handle_movement_packet`) is relayed to the others as a `03 00 02 <seq> <iid> 53`
  movement update, the message live uses for other players and monsters.
* **Leaving.** No capture shows how live removes another player, so a player who leaves the zone is
  moved far below the world (out of sight) instead.
* **Chat.** Say chat is relayed to the other players in the same zone as a chat line with the name.

Live sends other players with more state (equipment, animations, party membership) that is not decoded
yet; those are the next steps once two-player captures exist.
"""

from __future__ import annotations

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
        seen: dict[bytes, list] = viewer.__dict__.setdefault("coop_seen", {})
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
            state = seen.get(iid)
            if state is None or state[0] == "hidden":
                if state is None:
                    create = build_other_player_create(vcs.next_entity_seq(iid), ot, data_dir=data_dir)
                    if create is None:
                        continue
                    subs.append(create)
                state = ["shown", None, 0.0]
                seen[iid] = state
            pos = _position(ocs)
            if pos != state[1] or now - state[2] >= POSITION_REFRESH_SEC:
                subs.append(build_other_player_move(vcs, ocs, iid))
                state[1], state[2] = pos, now
        for iid, state in seen.items():
            if iid not in present and state[0] == "shown":
                subs.append(build_other_player_move(vcs, vcs, iid, hidden=True))
                state[0], state[1] = "hidden", None
        if subs:
            # Keep each datagram well under the MTU (an avatar creation is ~400 bytes).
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

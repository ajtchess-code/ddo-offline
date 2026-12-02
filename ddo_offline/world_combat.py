"""Live 3D DDO World Combat, Spellcasting, Property Deltas & Chat Broadcast Engine.

Implements checksum-verified Turbine v2 S->C world packets for:
  - Player self property deltas (`04 40 ... 5f`): HitPoints, MaxHitPoints, SpellPoints,
    MaxSpellPoints, Ability scores (STR/DEX/CON/INT/WIS/CHA), and CL_IsPlayerInCombat.
  - Entity/Monster property deltas (`04 00 ... 5f`): HitPoints_Shared (live 3D HP bar),
    Death_LifeState (`1`=Alive, `3`=Dying, `2`=Dead), and NPC_Enemy aggro target.
  - Server Chat / Combat Log broadcasts (`02 40 ... 80 bd ... 00 91 00 a5 83`, matching `#03006`).
  - Live d20 melee/ranged attacks, spell/feat casts (`0x8AE1`), monster counter-attacks,
    mob death, XP/gold awards, and `!rest`/`!stats`/`!zones` commands.
"""

from __future__ import annotations

import gzip
import json
import math
import random
import sqlite3
import struct
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .ddo_world_flow import inspect_zone_stream_state, pack_world_packet
from .turbine_protocol import ACTION_DATA, TurbineSession
from .wire_properties import (
    CLASS_DID_INFO,
    encode_packed_uint,
    encode_prop_id,
)

DEFAULT_DATA_DIR = Path(__file__).resolve().parent.parent / "data"
DEFAULT_DB_PATH = DEFAULT_DATA_DIR / "ddo_offline.db"

# Verified DDO 2026 Property IDs (from `ddo_properties` & live `#08755`/`#08760`/`0x8084`)
PROP_HIT_POINTS = 0x1000080D         # 48 0d (Player current HP)
PROP_MAX_HIT_POINTS = 0x1000080E     # 48 0e (Player max HP)
PROP_HIT_POINTS_SHARED = 0x100050A9  # 80 a9 50 00 10 (Monster/Entity 3D HP bar)
PROP_SPELL_POINTS = 0x10001953       # 59 53 (Player current SP)
PROP_MAX_SPELL_POINTS = 0x10001954   # 59 54 (Player max SP)
PROP_DEATH_LIFE_STATE = 0x10000E0C   # 4e 0c (Enum: 1=Alive, 2=Dead, 3=Incapacitated)
PROP_NPC_ENEMY = 0x100007FF          # 47 ff (InstanceID: current aggro target)
PROP_IN_COMBAT = 0x1000D42A          # 80 2a d4 00 10 (Bool)
PROP_IN_COMBAT_MODE = 0x10000639     # CL_InCombatMode (Bool) - set by the beach wake-up script
PROP_NOT_DETECTABLE = 0x000002D7     # Physics_NotDetectable (Bool) - set during the intro

PROP_STRENGTH = 0x10000816           # 48 16
PROP_DEXTERITY = 0x10000814          # 48 14
PROP_CONSTITUTION = 0x10000810       # 48 10
PROP_INTELLIGENCE = 0x10000812       # 48 12
PROP_WISDOM = 0x10000811             # 48 11
PROP_CHARISMA = 0x10000813           # 48 13

# Base level-1 stat profiles by class name (real DDO tabletop defaults)
_CLASS_PROFILES: dict[str, dict[str, int]] = {
    "Barbarian": {"hp": 46, "sp": 0, "str": 18, "dex": 12, "con": 16, "int": 8, "wis": 8, "cha": 8, "atk": 5, "dmg": 10},
    "Fighter": {"hp": 42, "sp": 0, "str": 18, "dex": 13, "con": 15, "int": 10, "wis": 8, "cha": 8, "atk": 5, "dmg": 9},
    "Paladin": {"hp": 40, "sp": 60, "str": 16, "dex": 10, "con": 14, "int": 8, "wis": 10, "cha": 16, "atk": 5, "dmg": 9},
    "Monk": {"hp": 36, "sp": 0, "str": 14, "dex": 16, "con": 14, "int": 8, "wis": 16, "cha": 8, "atk": 5, "dmg": 8},
    "Ranger": {"hp": 36, "sp": 60, "str": 14, "dex": 18, "con": 14, "int": 10, "wis": 12, "cha": 8, "atk": 5, "dmg": 8},
    "Rogue": {"hp": 32, "sp": 0, "str": 10, "dex": 18, "con": 12, "int": 16, "wis": 8, "cha": 10, "atk": 4, "dmg": 8},
    "Bard": {"hp": 32, "sp": 125, "str": 10, "dex": 14, "con": 14, "int": 12, "wis": 8, "cha": 18, "atk": 3, "dmg": 6},
    "Cleric": {"hp": 36, "sp": 165, "str": 12, "dex": 10, "con": 14, "int": 8, "wis": 18, "cha": 14, "atk": 3, "dmg": 7},
    "Favored Soul": {"hp": 36, "sp": 195, "str": 12, "dex": 10, "con": 14, "int": 8, "wis": 14, "cha": 18, "atk": 3, "dmg": 7},
    "Druid": {"hp": 36, "sp": 165, "str": 10, "dex": 12, "con": 14, "int": 10, "wis": 18, "cha": 10, "atk": 3, "dmg": 7},
    "Artificer": {"hp": 34, "sp": 140, "str": 10, "dex": 14, "con": 14, "int": 18, "wis": 8, "cha": 10, "atk": 4, "dmg": 7},
    "Alchemist": {"hp": 32, "sp": 165, "str": 8, "dex": 14, "con": 14, "int": 18, "wis": 10, "cha": 8, "atk": 3, "dmg": 7},
    "Warlock": {"hp": 34, "sp": 140, "str": 8, "dex": 14, "con": 14, "int": 10, "wis": 8, "cha": 18, "atk": 3, "dmg": 8},
    "Wizard": {"hp": 30, "sp": 175, "str": 8, "dex": 12, "con": 14, "int": 18, "wis": 10, "cha": 8, "atk": 2, "dmg": 6},
    "Sorcerer": {"hp": 30, "sp": 225, "str": 8, "dex": 12, "con": 14, "int": 10, "wis": 8, "cha": 18, "atk": 2, "dmg": 6},
}

_ARCHETYPE_BASE: dict[str, str] = {
    "Acolyte of the Skin": "Warlock",
    "Blightcaster": "Druid",
    "Dark Apostate": "Cleric",
    "Dark Hunter": "Ranger",
    "Dragon Lord": "Fighter",
    "Sacred Fist": "Paladin",
    "Stormsinger": "Bard",
    "Wild Mage": "Sorcerer",
    "Fist of the Light": "Monk",
    "Spell Slinger": "Artificer",
}

# Non-hostile keywords (friendly NPCs, doors, vendors, quest givers)
_NON_HOSTILE_WORDS = (
    "jeets", "cellimas", "talbron", "vendor", "barkeep", "merchant", "trainer",
    "banker", "auctioneer", "mail", "guard", "refugee", "captain", "exit",
    "gate", "door", "portal", "tavern", "shrine", "hireling", "kaja", "viggie",
    "ursa", "escher", "rinar", "event", "lantern", "borderlands", "lever",
    "collectible", "chest", "mailbox", "innkeeper", "healer", "spirit binder",
)


def encode_signed_int32_wire(value: int) -> bytes:
    """Encode an Int32 property value in Turbine v2 wire format (matches `#08755`: `-10` -> `e0 f6 ff ff ff`)."""
    if value < 0:
        return b"\xE0" + struct.pack("<i", value)
    if value < 0x80:
        return bytes([value])
    if value < 0x4000:
        return bytes([0x80 | ((value >> 8) & 0x3F), value & 0xFF])
    return b"\xE0" + struct.pack("<i", value)


def _encode_compact_len_5f(sub_hdr_prefix: bytes, data_len: int) -> bytes:
    """Encode `0x5F` length field with exact 2-byte alignment rule (verified 100% by `split_world_packet`)."""
    if data_len < 0x80:
        return sub_hdr_prefix + bytes([data_len])
    hdr = sub_hdr_prefix + bytes([0x80 | ((data_len >> 8) & 0x7F), data_len & 0xFF])
    if len(hdr) & 1:
        hdr += b"\x00"
    return hdr


def _encode_compact_len_80bd(sub_hdr_prefix: bytes, data_len: int) -> bytes:
    """Encode `0x80BD` 2-byte opcode length field (verified 100% by `split_world_packet`)."""
    if data_len < 0x80:
        return sub_hdr_prefix + struct.pack("<H", data_len)
    hdr = sub_hdr_prefix + bytes([0x80 | ((data_len >> 8) & 0x7F), data_len & 0xFF])
    if len(hdr) & 1:
        hdr += b"\x00"
    return hdr


def build_self_prop_sub_object(seq_u16: int, prop_id: int, value_bytes: bytes) -> bytes:
    """Build a `04 40 <4B> 5f <len> 00 <prop_id> <val>` sub-object updating a property on the player."""
    data = b"\x00" + encode_prop_id(prop_id) + value_bytes
    prefix = b"\x04\x40\x01\x00" + struct.pack("<H", seq_u16 & 0xFFFF) + b"\x5F"
    return _encode_compact_len_5f(prefix, len(data)) + data


def build_entity_prop_sub_object(
    seq_u16: int,
    entity_iid: bytes,
    prop_id: int,
    value_bytes: bytes,
) -> bytes:
    """Build a `04 00 <4B> <8B entity_iid> 5f <len> 00 <prop_id> <val>` sub-object updating any 3D entity."""
    data = b"\x00" + encode_prop_id(prop_id) + value_bytes
    prefix = b"\x04\x00\x01\x00" + struct.pack("<H", seq_u16 & 0xFFFF) + entity_iid[:8] + b"\x5F"
    return _encode_compact_len_5f(prefix, len(data)) + data


def build_server_chat_sub_object(seq_u16: int, msg_counter: int, text: str) -> bytes:
    """Build a live S->C Chat/Combat Log sub-object (`02 40 ... 80 bd ... 00 91 00 a5 83`, matching `#03006`!)."""
    clean = (text or "").replace("\r", " ").replace("\n", " ")[:180]
    u16 = clean.encode("utf-16-le")
    inner = (
        b"\x00\x00\x00\x00"
        + b"\x01"
        + struct.pack("<H", msg_counter & 0xFFFF)
        + b"\x1B\x00\x00\x00\x00"
        + b"\x10\x97\x00"
        + encode_packed_uint(len(clean))
        + u16
        + b"\x00\x00\x01\x00\x00\x00\x00\x00"
    )
    data = b"\x00\x91\x00\xA5\x83" + struct.pack("<I", len(inner)) + inner
    prefix = b"\x02\x40\x01\x00" + struct.pack("<H", seq_u16 & 0xFFFF) + b"\x80\xBD"
    return _encode_compact_len_80bd(prefix, len(data)) + data


def pack_combat_sub_objects(session: TurbineSession, sub_objects: list[bytes]) -> bytes:
    """Pack one or more combat/property/chat sub-objects into a single checksum-verified world packet."""
    return pack_world_packet(session, ACTION_DATA, b"".join(sub_objects))


# Exact 21-byte standing & 20-byte moving physics trailers from live `#01266` / `#05131` / `#05160`
_PHYSICS_75_GROUND_TRAILER = bytes.fromhex("0110010000000800000001040c04000000ffff7fff")
_PHYSICS_75_MOVING_TRAILER = bytes.fromhex("10010000000810000001040c04000000ffff7fff")
_HEIGHTMAPS_CACHE: Optional[dict[str, list[list[float]]]] = None


def sample_zone_ground_z(
    zone_slug: str,
    x: float,
    y: float,
    fallback_z: float,
    data_dir: Path = DEFAULT_DATA_DIR,
) -> float:
    """Smoothly interpolate terrain elevation `Z` from captured zone ground points so uphill/downhill
    walking never clips under terrain!
    """
    global _HEIGHTMAPS_CACHE
    if _HEIGHTMAPS_CACHE is None:
        p = data_dir / "zone_heightmaps.json.gz"
        raw: dict[str, list[list[float]]] = {}
        if p.exists():
            with gzip.open(p, "rt", encoding="utf-8") as fh:
                raw = json.load(fh)
        _HEIGHTMAPS_CACHE = {k: _clean_height_points(v) for k, v in raw.items()}
    pts = _HEIGHTMAPS_CACHE.get(zone_slug) or _HEIGHTMAPS_CACHE.get("shipwreck_shore" if zone_slug == "the_grotto" else "")
    if not pts:
        return fallback_z
    # The height points are positions of entities seen in the capture (NPCs, props, birds, upper decks),
    # not a real terrain mesh. Only trust nearby points at roughly the player's current height so
    # bridges/stairs/rooftops and flying objects never yank the player up or down.
    near: list[tuple[float, float]] = []
    for px, py, pz in pts:
        d2 = (px - x) ** 2 + (py - y) ** 2
        if d2 < 144.0 and abs(pz - fallback_z) <= 2.5:
            near.append((d2, pz))
    if not near:
        return fallback_z
    near.sort(key=lambda t: t[0])
    top = near[:4]
    if top[0][0] < 0.04:
        target = top[0][1]
    else:
        w_sum = 0.0
        z_sum = 0.0
        for d2, pz in top:
            w = 1.0 / (d2 + 0.25)
            w_sum += w
            z_sum += w * pz
        target = z_sum / w_sum
    # Never step more than 0.5 m vertically per update (a run tick covers ~0.7 m horizontally).
    return fallback_z + max(-0.5, min(0.5, target - fallback_z))


def _clean_height_points(pts: list[list[float]]) -> list[tuple[float, float, float]]:
    """Drop garbage (huge/zero coordinates) and points far above/below their neighbours (birds, props)."""
    good = [
        (float(px), float(py), float(pz))
        for px, py, pz in pts
        if abs(px) < 2000 and abs(py) < 2000 and abs(pz) < 2000 and not (px == 0.0 and py == 0.0)
    ]
    out: list[tuple[float, float, float]] = []
    for i, (x, y, z) in enumerate(good):
        nb = sorted(pz for j, (px, py, pz) in enumerate(good) if j != i and (px - x) ** 2 + (py - y) ** 2 < 64.0)
        if len(nb) >= 3 and abs(z - nb[len(nb) // 2]) > 3.0:
            continue
        out.append((x, y, z))
    return out


def decode_c2s_move_byte(move_byte: int) -> tuple[float, float]:
    """Decode DDO's packed 1-byte movement vector (`0x80 + fwd*15 + strafe`) into `(fwd, strafe)` in `[-1..1]`."""
    if move_byte in (0x00, 0x80):
        return 0.0, 0.0
    s = move_byte - 0x80
    fwd = round(s / 15.0)
    fwd = max(-8, min(8, fwd))
    strafe = max(-7, min(7, s - fwd * 15))
    return fwd / 8.0, strafe / 7.0


def build_physics_ack_75_sub_object(
    seq_0340_05: int,
    client_tick: int,
    cell_id: int,
    x: float,
    y: float,
    z: float,
    yaw_byte: int,
    vx: float = 0.0,
    vy: float = 0.0,
) -> bytes:
    """Build a live-verified `03 40 05 <seq> 75` Server Physics Reconciliation ACK!

    - Standing (`vx == 0 and vy == 0`): 45B (`flags=0x0000`, `75 2d 00`, matching `#01266`/`#05131`)
    - Moving (`vx != 0 or vy != 0`): 53B (`flags=0x0600`, `75 35 00` + `vx, vy` floats, matching `#05160`!)
    """
    if vx != 0.0 or vy != 0.0:
        body = (
            b"\x00\x06"
            + struct.pack("<II", client_tick & 0xFFFFFFFF, cell_id & 0xFFFFFFFF)
            + b"\x00"
            + struct.pack("<fff", float(x), float(y), float(z))
            + bytes([yaw_byte & 0xFF])
            + b"\x01"
            + struct.pack("<ff", float(vx), float(vy))
            + _PHYSICS_75_MOVING_TRAILER
        )
    else:
        body = (
            b"\x00\x00"
            + struct.pack("<II", client_tick & 0xFFFFFFFF, cell_id & 0xFFFFFFFF)
            + b"\x00"
            + struct.pack("<fff", float(x), float(y), float(z))
            + bytes([yaw_byte & 0xFF])
            + _PHYSICS_75_GROUND_TRAILER
        )
    hdr = b"\x03\x40\x05" + struct.pack("<H", seq_0340_05 & 0xFFFF) + b"\x75" + struct.pack("<H", len(body))
    return hdr + body


def build_server_chat_packet(session: TurbineSession, text: str, seq_u16: int = 1, msg_counter: int = 1) -> bytes:
    """Build a single standalone S->C live chat/combat log packet."""
    return pack_combat_sub_objects(session, [build_server_chat_sub_object(seq_u16, msg_counter, text)])


@dataclass
class LiveMonster:
    iid: bytes
    entity_did: int
    name: str
    max_hp: int
    hp: int
    ac: int
    attack_bonus: int
    damage_max: int
    xp_reward: int
    gold_reward: int
    alive: bool = True


@dataclass
class LiveZoneCombatState:
    """Tracks live player vitals, monster HP/death state, and sub-object sequence counters for a Zone session."""

    zone_slug: str
    player_name: str
    class_name: str = "Fighter"
    level: int = 1
    max_hp: int = 40
    hp: int = 40
    max_sp: int = 0
    sp: int = 0
    abilities: dict[str, int] = field(default_factory=lambda: {
        "STR": 14, "DEX": 14, "CON": 14, "INT": 12, "WIS": 10, "CHA": 10,
    })
    attack_bonus: int = 5
    weapon_damage_max: int = 8
    weapon_name: str = "Starter Longsword"
    player_ac: int = 15
    xp: int = 0
    gold: int = 0
    kills: int = 0
    sub_seq_0440: int = 0x00AA
    sub_seq_0240: int = 0x00DC
    sub_seq_0340_05: int = 0x000D
    sub_seq_0400: int = 0x0100
    entity_seqs: dict[bytes, int] = field(default_factory=dict)
    msg_seq: int = 0x0800
    cell_id: int = 0x578C65DF
    pos_x: float = 48.0
    pos_y: float = 121.0
    pos_z: float = 208.5
    yaw_byte: int = 0xEA
    last_physics_tick: int = -1
    last_ack_tick: int = -1
    last_ack_wall: float = 0.0
    was_moving: bool = False
    last_attack_ts: float = 0.0
    monsters: dict[bytes, LiveMonster] = field(default_factory=dict)
    spawn_names: dict[bytes, tuple[int, str]] = field(default_factory=dict)

    def next_sub_seq(self) -> int:
        """Next contiguous `04 40` player property-delta sub-channel sequence number."""
        v = self.sub_seq_0440
        self.sub_seq_0440 = (self.sub_seq_0440 + 1) & 0xFFFF or 1
        return v

    def next_chat_seq(self) -> int:
        """Next contiguous `02 40` server RPC/chat sub-channel sequence number."""
        v = self.sub_seq_0240
        self.sub_seq_0240 = (self.sub_seq_0240 + 1) & 0xFFFF or 1
        return v

    def next_physics_seq(self) -> int:
        """Next contiguous `03 40 05` server physics-ACK sequence number."""
        v = self.sub_seq_0340_05
        self.sub_seq_0340_05 = (self.sub_seq_0340_05 + 1) & 0xFFFF or 1
        return v

    def next_entity_seq(self, entity_iid: Optional[bytes] = None) -> int:
        """Next contiguous `04 00` entity property-delta sequence number for `entity_iid`."""
        if entity_iid is not None and len(entity_iid) >= 8:
            key = entity_iid[:8]
            v = self.entity_seqs.get(key, 1)
            self.entity_seqs[key] = (v + 1) & 0xFFFF or 1
            return v
        v = self.sub_seq_0400
        self.sub_seq_0400 = (self.sub_seq_0400 + 1) & 0xFFFF or 1
        return v

    def next_msg_seq(self) -> int:
        self.msg_seq = (self.msg_seq + 1) & 0xFFFF
        if self.msg_seq == 0:
            self.msg_seq = 1
        return self.msg_seq

    @classmethod
    def create_for_zone(
        cls,
        zone_slug: str,
        player_name: str,
        class_did: int = 0x70000004,
        db_path: Path = DEFAULT_DB_PATH,
    ) -> "LiveZoneCombatState":
        cname = str(CLASS_DID_INFO.get(class_did, (0, "Fighter"))[1])
        base_class = _ARCHETYPE_BASE.get(cname, cname)
        prof = _CLASS_PROFILES.get(base_class, _CLASS_PROFILES["Fighter"])
        zinfo = inspect_zone_stream_state(zone_slug)
        st = cls(
            zone_slug=zone_slug,
            player_name=player_name or "Hero",
            class_name=cname,
            level=1,
            max_hp=prof["hp"],
            hp=prof["hp"],
            max_sp=prof["sp"],
            sp=prof["sp"],
            abilities={
                "STR": prof["str"],
                "DEX": prof["dex"],
                "CON": prof["con"],
                "INT": prof["int"],
                "WIS": prof["wis"],
                "CHA": prof["cha"],
            },
            attack_bonus=prof["atk"],
            weapon_damage_max=prof["dmg"],
            weapon_name="Starter Quarterstaff" if prof["sp"] >= 140 else "Starter Longsword",
            player_ac=13 + max(0, (prof["dex"] - 10) // 2),
            sub_seq_0440=int(zinfo["next_0440"]),
            sub_seq_0240=int(zinfo["next_0240"]),
            sub_seq_0340_05=int(zinfo["next_0340_05"]),
            entity_seqs=dict(zinfo.get("entity_next") or {}),
            cell_id=int(zinfo["cell_id"]),
            pos_x=float(zinfo["x"]),
            pos_y=float(zinfo["y"]),
            pos_z=float(zinfo["z"]),
            yaw_byte=int(zinfo["yaw"]),
        )
        st.load_zone_spawns(db_path=db_path)
        return st

    def handle_movement_packet(
        self,
        session: TurbineSession,
        sub_body: bytes,
    ) -> Optional[bytes]:
        """Process a C->S `03 40 02 ... 27` movement frame and emit an S->C `03 40 05 ... 75` physics ACK!"""
        idx = sub_body.find(b"\x03\x40\x02")
        if idx == -1 or idx + 8 > len(sub_body) or sub_body[idx + 5] != 0x27:
            return None
        # `03 40 02 <2B seq> 27 <2B len>` is ALWAYS 8 bytes (even!), whether len < 0x80 (`2e 00`) or >= 0x80 (`80 9a`)!
        d27_start = idx + 8
        if d27_start + 34 > len(sub_body):
            return None
        d27 = sub_body[d27_start:]
        client_tick = struct.unpack_from("<I", d27, 18)[0]
        # Ignore malformed/garbage ticks
        if client_tick > 0x0FFFFFFF:
            return None
        move_slots = d27[22:26]
        yaw_slots = d27[30:34]

        # The client sends a 4-tick input ring buffer (oldest -> newest). A slot whose move byte is 0x00
        # is empty (no input recorded yet). 0x80 is a real "stopped" input.
        ticks: list[tuple[int, int]] = []  # (move_byte, yaw_byte) per tick, oldest -> newest
        last_yaw = self.yaw_byte
        for mb, yb in zip(move_slots, yaw_slots):
            if mb == 0x00:
                continue
            # Heading 0x00 is a valid direction (north); only an empty slot means "no heading".
            last_yaw = yb
            ticks.append((mb, yb))
        if not ticks:
            return None

        now_wall = time.time()
        dt = 1
        if self.last_physics_tick >= 0:
            diff = client_tick - self.last_physics_tick
            if -500 < diff <= 0:
                # If the client stalled on a tick while waiting for an ACK, flush one after 0.8s
                # so it never deadlocks.
                if (now_wall - self.last_ack_wall) >= 0.8:
                    self.last_ack_tick = client_tick
                    self.last_ack_wall = now_wall
                    sub75 = build_physics_ack_75_sub_object(
                        seq_0340_05=self.next_physics_seq(),
                        client_tick=client_tick,
                        cell_id=self.cell_id,
                        x=self.pos_x,
                        y=self.pos_y,
                        z=self.pos_z,
                        yaw_byte=self.yaw_byte,
                        vx=0.0,
                        vy=0.0,
                    )
                    return pack_combat_sub_objects(session, [sub75])
                return None
            if 0 < diff <= 16:
                dt = diff
        self.last_physics_tick = client_tick

        # Integrate EVERY tick we haven't simulated yet using that tick's own input and heading.
        # (Using only the newest slot for all `dt` ticks made the server drift from the client whenever
        # the player turned, started or stopped between packets -> the snap/slide after stopping.)
        if dt <= len(ticks):
            sim_ticks = ticks[-dt:]
        else:
            sim_ticks = [ticks[0]] * (dt - len(ticks)) + ticks
        run_speed_mps = 6.93  # Live DDO run speed from `#05148`/`#05160`
        speed_per_tick = run_speed_mps / 10.0  # client physics runs at 10 ticks/sec (measured)
        moved = False
        for mb, yb in sim_ticks:
            f_in, s_in = decode_c2s_move_byte(mb)
            if f_in == 0.0 and s_in == 0.0:
                continue
            mag_in = math.hypot(f_in, s_in)
            nf = f_in / mag_in if mag_in > 1.0 else f_in
            ns = s_in / mag_in if mag_in > 1.0 else s_in
            theta = (yb / 256.0) * (2.0 * math.pi)
            # World displacement: Forward = (sin(theta), cos(theta)), Right = (cos(theta), -sin(theta))
            self.pos_x += (nf * math.sin(theta) + ns * math.cos(theta)) * speed_per_tick
            self.pos_y += (nf * math.cos(theta) - ns * math.sin(theta)) * speed_per_tick
            moved = True
        self.yaw_byte = last_yaw
        if moved:
            self.pos_z = sample_zone_ground_z(self.zone_slug, self.pos_x, self.pos_y, self.pos_z)

        # Velocity reported in the ACK reflects the NEWEST input only.
        fwd, strafe = decode_c2s_move_byte(ticks[-1][0])
        local_vx = 0.0
        local_vy = 0.0
        if fwd != 0.0 or strafe != 0.0:
            mag_in = math.hypot(fwd, strafe)
            local_vx = (strafe / mag_in if mag_in > 1.0 else strafe) * run_speed_mps
            local_vy = (fwd / mag_in if mag_in > 1.0 else fwd) * run_speed_mps

        # Throttle authoritative `03 40 05 ... 75` physics ACKs: every 6 ticks while moving, every 8 ticks
        # while idle (~0.8s, well inside DDO's ~29-tick unacked prediction window so standing still while
        # reading NPC dialogue NEVER fills the client buffer and locks movement!). Also send immediately
        # when the player stops so the client settles cleanly without drifting.
        is_moving = fwd != 0.0 or strafe != 0.0
        just_stopped = (not is_moving) and self.was_moving
        self.was_moving = is_moving
        min_gap = 6 if is_moving else 8
        if (
            not just_stopped
            and self.last_ack_tick >= 0
            and 0 <= (client_tick - self.last_ack_tick) < min_gap
        ):
            return None
        self.last_ack_tick = client_tick
        self.last_ack_wall = now_wall
        sub75 = build_physics_ack_75_sub_object(
            seq_0340_05=self.next_physics_seq(),
            client_tick=client_tick,
            cell_id=self.cell_id,
            x=self.pos_x,
            y=self.pos_y,
            z=self.pos_z,
            yaw_byte=self.yaw_byte,
            vx=local_vx,
            vy=local_vy,
        )
        return pack_combat_sub_objects(session, [sub75])

    def build_pending_physics_ack_if_stale(
        self,
        session: TurbineSession,
        now: float,
        stale_sec: float = 1.2,
    ) -> Optional[bytes]:
        """Proactively flush an authoritative `0x75` ACK if an unacked client tick has gone stale.

        Guarantees the client's ~30-tick prediction buffer can never stay starved even if it stops
        emitting `0x27` packets during dialogue or menus.
        """
        if self.last_physics_tick < 0:
            return None
        if self.last_ack_tick >= self.last_physics_tick:
            return None
        if (now - self.last_ack_wall) < stale_sec:
            return None
        self.last_ack_tick = self.last_physics_tick
        self.last_ack_wall = now
        sub75 = build_physics_ack_75_sub_object(
            seq_0340_05=self.next_physics_seq(),
            client_tick=self.last_physics_tick,
            cell_id=self.cell_id,
            x=self.pos_x,
            y=self.pos_y,
            z=self.pos_z,
            yaw_byte=self.yaw_byte,
            vx=0.0,
            vy=0.0,
        )
        return pack_combat_sub_objects(session, [sub75])

    def load_zone_spawns(self, db_path: Path = DEFAULT_DB_PATH) -> None:
        if not db_path.exists():
            return
        conn = sqlite3.connect(str(db_path))
        try:
            rows = conn.execute(
                "SELECT entity_iid, entity_did, name FROM zone_spawns WHERE zone_slug = ?",
                (self.zone_slug,),
            ).fetchall()
            for iid_hex, did, nm in rows:
                try:
                    iid_b = bytes.fromhex(iid_hex)
                except ValueError:
                    continue
                if len(iid_b) == 8:
                    self.spawn_names[iid_b] = (int(did), str(nm or ""))
        except sqlite3.Error:
            pass
        finally:
            conn.close()

    def _get_or_create_monster(self, target_iid: bytes) -> Optional[LiveMonster]:
        if target_iid in self.monsters:
            return self.monsters[target_iid]
        did, raw_name = self.spawn_names.get(target_iid, (0, ""))
        clean_name = raw_name.split("[")[0].strip() if raw_name else f"Foe ({target_iid[:2].hex().upper()})"
        low = clean_name.lower()
        # Do not attack friendly NPCs / doors / shrines!
        if any(w in low for w in _NON_HOSTILE_WORDS):
            return None
        # Assign authentic low-level DDO stats based on creature type
        if "boss" in low or "priestess" in low or "devourer" in low or "jacoby" in low:
            mhp, mac, matk, mdmg, mxp, mgold = 45, 14, 4, 6, 350, 25
        elif "sahuagin" in low or "skeleton" in low or "zombie" in low:
            mhp, mac, matk, mdmg, mxp, mgold = 22, 12, 3, 5, 125, 10
        elif "spider" in low or "rat" in low or "kobold" in low or "vermin" in low:
            mhp, mac, matk, mdmg, mxp, mgold = 14, 11, 2, 4, 75, 5
        else:
            mhp, mac, matk, mdmg, mxp, mgold = 20, 12, 3, 5, 100, 8
        mob = LiveMonster(
            iid=target_iid,
            entity_did=did,
            name=clean_name,
            max_hp=mhp,
            hp=mhp,
            ac=mac,
            attack_bonus=matk,
            damage_max=mdmg,
            xp_reward=mxp,
            gold_reward=mgold,
        )
        self.monsters[target_iid] = mob
        return mob

    def build_player_stats_sync_packet(self, session: TurbineSession) -> bytes:
        """Build a live `04 40 ... 5f` packet syncing the character's REAL abilities, HP, and SP!"""
        subs = [
            build_self_prop_sub_object(self.next_sub_seq(), PROP_STRENGTH, encode_signed_int32_wire(self.abilities["STR"])),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_DEXTERITY, encode_signed_int32_wire(self.abilities["DEX"])),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_CONSTITUTION, encode_signed_int32_wire(self.abilities["CON"])),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_INTELLIGENCE, encode_signed_int32_wire(self.abilities["INT"])),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_WISDOM, encode_signed_int32_wire(self.abilities["WIS"])),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_CHARISMA, encode_signed_int32_wire(self.abilities["CHA"])),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_MAX_HIT_POINTS, encode_signed_int32_wire(self.max_hp)),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_HIT_POINTS, encode_signed_int32_wire(self.hp)),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_MAX_SPELL_POINTS, encode_signed_int32_wire(self.max_sp)),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_SPELL_POINTS, encode_signed_int32_wire(self.sp)),
            build_self_prop_sub_object(self.next_sub_seq(), 0x000002AC, b"\x00"),  # Ensure Movement_Frozen = False!
            # The Grotto/Shipwreck Shore capture ends while the wake-up script still has the player in
            # combat mode (the live server clears it a few seconds later, packet #338 in shipwreck_shore).
            # Leaving it set kept the client in a scripted/combat UI state.
            build_self_prop_sub_object(self.next_sub_seq(), PROP_IN_COMBAT_MODE, b"\x00"),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_IN_COMBAT, b"\x00"),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_NOT_DETECTABLE, b"\x00"),
            build_server_chat_sub_object(
                self.next_chat_seq(),
                self.next_msg_seq(),
                f"[Offline] {self.player_name} ({self.class_name} Lv{self.level}) ready! "
                f"HP {self.hp}/{self.max_hp} | SP {self.sp}/{self.max_sp} | Commands: !tp <zone>, !rest, !stats",
            ),
        ]
        return pack_combat_sub_objects(session, subs)

    def build_rest_packets(self, session: TurbineSession) -> list[bytes]:
        """Restore player HP & SP to full and send live S->C property deltas + chat message."""
        self.hp = self.max_hp
        self.sp = self.max_sp
        subs = [
            build_self_prop_sub_object(self.next_sub_seq(), PROP_HIT_POINTS, encode_signed_int32_wire(self.hp)),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_SPELL_POINTS, encode_signed_int32_wire(self.sp)),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_IN_COMBAT, b"\x00"),
            build_server_chat_sub_object(
                self.next_chat_seq(),
                self.next_msg_seq(),
                f"[Shrine] Rested! HP restored to {self.hp}/{self.max_hp}, SP restored to {self.sp}/{self.max_sp}.",
            ),
        ]
        return [pack_combat_sub_objects(session, subs)]

    def handle_attack(
        self,
        session: TurbineSession,
        player_iid: bytes,
        target_iid: bytes,
        rng: Optional[random.Random] = None,
    ) -> list[bytes]:
        """Resolve a live 3D melee/ranged attack against `target_iid` and emit HP/death/combat-log packets."""
        if not target_iid or len(target_iid) != 8 or target_iid == b"\x00" * 8 or target_iid == player_iid:
            return []
        now = time.time()
        if (now - self.last_attack_ts) < 0.65 and rng is None:
            return []
        self.last_attack_ts = now

        mob = self._get_or_create_monster(target_iid)
        if mob is None or not mob.alive:
            return []

        r = rng or random
        d20 = r.randint(1, 20)
        total_atk = d20 + self.attack_bonus
        subs: list[bytes] = [
            build_self_prop_sub_object(self.next_sub_seq(), PROP_IN_COMBAT, b"\x01"),
            build_entity_prop_sub_object(self.next_sub_seq(), mob.iid, PROP_NPC_ENEMY, player_iid[:8]),
        ]

        if d20 == 1 or (d20 != 20 and total_atk < mob.ac):
            subs.append(
                build_server_chat_sub_object(
                    self.next_sub_seq(),
                    self.next_msg_seq(),
                    f"[Combat] You swing at {mob.name} (Roll {d20}+{self.attack_bonus}={total_atk} vs AC {mob.ac}): Miss!",
                )
            )
        else:
            crit = d20 >= 19
            base_dmg = r.randint(2, max(2, self.weapon_damage_max)) + max(0, (self.abilities["STR"] - 10) // 2)
            dmg = base_dmg * 2 if crit else base_dmg
            mob.hp = max(0, mob.hp - dmg)
            crit_tag = " CRITICAL HIT!" if crit else ""
            subs.append(
                build_entity_prop_sub_object(
                    self.next_sub_seq(),
                    mob.iid,
                    PROP_HIT_POINTS_SHARED,
                    encode_signed_int32_wire(mob.hp),
                )
            )
            subs.append(
                build_server_chat_sub_object(
                    self.next_sub_seq(),
                    self.next_msg_seq(),
                    f"[Combat] You hit {mob.name} for {dmg} damage!{crit_tag} "
                    f"(Roll {d20}+{self.attack_bonus}={total_atk}, HP {mob.hp}/{mob.max_hp})",
                )
            )
            if mob.hp <= 0:
                subs.extend(self._finish_monster_kill(mob))
                return [pack_combat_sub_objects(session, subs)]

        # Monster counter-attack if still alive!
        subs.extend(self._monster_counter_attack(mob, r))
        return [pack_combat_sub_objects(session, subs)]

    def handle_spell_cast(
        self,
        session: TurbineSession,
        player_iid: bytes,
        ability_did: int,
        target_iid: bytes,
        rng: Optional[random.Random] = None,
    ) -> list[bytes]:
        """Resolve a live 3D spell/feat activation (`0x8AE1`), deducting SP and applying heal or spell damage!"""
        r = rng or random
        sp_cost = 10 if self.max_sp > 0 else 0
        if sp_cost > 0 and self.sp < sp_cost:
            return [
                build_server_chat_packet(
                    session,
                    f"[Spell] Not enough Spell Points ({self.sp}/{self.max_sp})! Type !rest to restore SP.",
                    seq_u16=self.next_chat_seq(),
                    msg_counter=self.next_msg_seq(),
                )
            ]

        self.sp = max(0, self.sp - sp_cost)
        subs: list[bytes] = []
        if self.max_sp > 0:
            subs.append(
                build_self_prop_sub_object(
                    self.next_sub_seq(), PROP_SPELL_POINTS, encode_signed_int32_wire(self.sp)
                )
            )

        # If targeting a valid hostile monster, cast an offensive arcane/divine blast!
        mob = self._get_or_create_monster(target_iid) if (target_iid and len(target_iid) == 8 and target_iid != player_iid) else None
        if mob is not None and mob.alive:
            dmg = r.randint(6, 14) + max(0, (max(self.abilities["INT"], self.abilities["CHA"], self.abilities["WIS"]) - 10) // 2)
            mob.hp = max(0, mob.hp - dmg)
            subs.append(build_self_prop_sub_object(self.next_sub_seq(), PROP_IN_COMBAT, b"\x01"))
            subs.append(build_entity_prop_sub_object(self.next_sub_seq(), mob.iid, PROP_NPC_ENEMY, player_iid[:8]))
            subs.append(
                build_entity_prop_sub_object(
                    self.next_sub_seq(), mob.iid, PROP_HIT_POINTS_SHARED, encode_signed_int32_wire(mob.hp)
                )
            )
            subs.append(
                build_server_chat_sub_object(
                    self.next_sub_seq(),
                    self.next_msg_seq(),
                    f"[Spell] Cast ability 0x{ability_did:08X} on {mob.name} for {dmg} Force damage! "
                    f"(SP {self.sp}/{self.max_sp}, Foe HP {mob.hp}/{mob.max_hp})",
                )
            )
            if mob.hp <= 0:
                subs.extend(self._finish_monster_kill(mob))
            else:
                subs.extend(self._monster_counter_attack(mob, r))
            return [pack_combat_sub_objects(session, subs)]

        # Otherwise treat as self-heal / buff!
        heal = r.randint(8, 16)
        self.hp = min(self.max_hp, self.hp + heal)
        subs.append(build_self_prop_sub_object(self.next_sub_seq(), PROP_HIT_POINTS, encode_signed_int32_wire(self.hp)))
        subs.append(
            build_server_chat_sub_object(
                self.next_chat_seq(),
                self.next_msg_seq(),
                f"[Spell] Activated ability 0x{ability_did:08X}! Restored {heal} HP "
                f"(HP {self.hp}/{self.max_hp}, SP {self.sp}/{self.max_sp}).",
            )
        )
        return [pack_combat_sub_objects(session, subs)]

    def _finish_monster_kill(self, mob: LiveMonster) -> list[bytes]:
        mob.alive = False
        mob.hp = -10
        self.kills += 1
        self.xp += mob.xp_reward
        self.gold += mob.gold_reward
        lvl_msg = ""
        next_lvl_xp = self.level * 1000
        if self.xp >= next_lvl_xp and self.level < 20:
            self.level += 1
            self.max_hp += 10
            self.hp = self.max_hp
            if self.max_sp > 0:
                self.max_sp += 35
                self.sp = self.max_sp
            self.attack_bonus += 1
            lvl_msg = f" LEVEL UP! Now Level {self.level} (Max HP {self.max_hp}, Max SP {self.max_sp})!"

        out = [
            build_entity_prop_sub_object(self.next_sub_seq(), mob.iid, PROP_DEATH_LIFE_STATE, b"\x00\x03"),
            build_entity_prop_sub_object(self.next_sub_seq(), mob.iid, PROP_DEATH_LIFE_STATE, b"\x00\x02"),
            build_entity_prop_sub_object(
                self.next_sub_seq(), mob.iid, PROP_HIT_POINTS_SHARED, encode_signed_int32_wire(-10)
            ),
            build_entity_prop_sub_object(self.next_sub_seq(), mob.iid, PROP_NPC_ENEMY, b"\x00" * 8),
            build_self_prop_sub_object(self.next_sub_seq(), PROP_IN_COMBAT, b"\x00"),
            build_server_chat_sub_object(
                self.next_chat_seq(),
                self.next_msg_seq(),
                f"[Victory] You slew {mob.name}! +{mob.xp_reward} XP, +{mob.gold_reward} gp "
                f"(Total XP {self.xp}, Kills {self.kills}).{lvl_msg}",
            ),
        ]
        if lvl_msg:
            out.append(build_self_prop_sub_object(self.next_sub_seq(), PROP_MAX_HIT_POINTS, encode_signed_int32_wire(self.max_hp)))
            out.append(build_self_prop_sub_object(self.next_sub_seq(), PROP_HIT_POINTS, encode_signed_int32_wire(self.hp)))
            if self.max_sp > 0:
                out.append(build_self_prop_sub_object(self.next_sub_seq(), PROP_MAX_SPELL_POINTS, encode_signed_int32_wire(self.max_sp)))
                out.append(build_self_prop_sub_object(self.next_sub_seq(), PROP_SPELL_POINTS, encode_signed_int32_wire(self.sp)))
        return out

    def _monster_counter_attack(self, mob: LiveMonster, r: random.Random) -> list[bytes]:
        m_roll = r.randint(1, 20)
        m_tot = m_roll + mob.attack_bonus
        if m_roll == 1 or (m_roll != 20 and m_tot < self.player_ac):
            return []
        m_dmg = r.randint(1, max(1, mob.damage_max))
        self.hp -= m_dmg
        if self.hp <= 0:
            self.hp = self.max_hp
            self.sp = self.max_sp
            return [
                build_self_prop_sub_object(self.next_sub_seq(), PROP_HIT_POINTS, encode_signed_int32_wire(self.hp)),
                build_self_prop_sub_object(self.next_sub_seq(), PROP_SPELL_POINTS, encode_signed_int32_wire(self.sp)),
                build_server_chat_sub_object(
                    self.next_sub_seq(),
                    self.next_msg_seq(),
                    f"[Shrine] {mob.name} hit you for {m_dmg} — Spirit Binder revived you at full HP/SP!",
                ),
            ]
        return [
            build_self_prop_sub_object(self.next_sub_seq(), PROP_HIT_POINTS, encode_signed_int32_wire(self.hp)),
            build_server_chat_sub_object(
                self.next_chat_seq(),
                self.next_msg_seq(),
                f"[Combat] {mob.name} hits you for {m_dmg} damage! (HP {self.hp}/{self.max_hp})",
            ),
        ]

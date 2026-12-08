"""Native Buff / Effect Bar (`0x84FA`) encoder and decoder for DDO Offline.

Wire layout verified byte-for-byte against `captures/ddo_caster_gameplay.pcapng` and
`WLIB.bin` static-ifun dispatch (`0x84FA/0x41 -> fn_dfda8`, `0x84FA/0x3F -> fn_dfe0c`):
  - `S->C 0x84FA/0x41`: Add/express active effect icon on the player buff bar.
  - `S->C 0x84FA/0x3F`: Remove effect icon by `<u32 effect_id>`.
"""

from __future__ import annotations

import struct
from typing import Optional

from .wire_properties import encode_prop, read_packed_uint, read_prop_id, read_prop_value

IFACE_EFFECT_BAR = 0x84FA
METHOD_REMOVE_EFFECT = 0x3F
METHOD_ADD_EFFECT = 0x41

# Effect property IDs in 0x34000000
PROP_EFFECT_STACK_SIZE = 0x100054E5
PROP_EFFECT_ADR_REM = 0x10002DEC
PROP_EFFECT_ID = 0x1000090E
PROP_EFFECT_APP_TIMESTAMP = 0x1000091A
PROP_EFFECT_DURATION = 0x10000907
PROP_EFFECT_ARR_REM = 0x10002DEA
PROP_EFFECT_SUPPRESS_ALERT = 0x100042B7
PROP_EFFECT_IS_EXPRESSED = 0x10000991

EFFECT_PROP_SCHEMA: dict[int, tuple[str, str]] = {
    PROP_EFFECT_STACK_SIZE: ("Effect_StackSize", "Int32"),
    PROP_EFFECT_ADR_REM: ("Effect_AblativeDamageReductionRemaining", "Int32"),
    PROP_EFFECT_ID: ("Effect_ID", "Int32"),
    PROP_EFFECT_APP_TIMESTAMP: ("Effect_ApplicationTimestamp", "Timestamp"),
    PROP_EFFECT_DURATION: ("Effect_Duration", "Float"),
    PROP_EFFECT_ARR_REM: ("Effect_AblativeDamageResistanceRemaining", "Int32"),
    PROP_EFFECT_SUPPRESS_ALERT: ("Effect_SuppressExtraAlertFeedback", "Bool"),
    PROP_EFFECT_IS_EXPRESSED: ("Effect_IsExpressed", "Bool"),
}

EFFECT_DID_SNEAKING = 0x7002147C
EFFECT_DID_TAVERN_REGEN = 0x70003C50

# Verified 0x70xxxxxx Effect DIDs from client_gamelogic.dat (`Effect_Name` + `Effect_Icon`)
BUFF_EFFECT_DIDS: dict[str, int] = {
    "shield of faith": 0x700002C4,
    "bull's strength": 0x70000040,
    "bear's endurance": 0x70000041,
    "eagle's splendor": 0x70000044,
    "tavern regeneration": EFFECT_DID_TAVERN_REGEN,
    "divine favor": 0x70000395,
    "displacement": 0x70006522,
    "fox's cunning": 0x70000042,
    "owl's wisdom": 0x70000043,
    "nightshield": 0x7000807D,
    "cat's grace": 0x7000003F,
    "mage armor": 0x700002CC,
    "barkskin": 0x700002C1,
    "sneaking": EFFECT_DID_SNEAKING,
    "heroism": 0x700005E0,
    "shield": 0x700002DA,
    "prayer": 0x700002C6,
    "haste": 0x7000048C,
    "bless": 0x700002D9,
    "blur": 0x70006521,
    "aid": 0x700002C2,
}

# Match longer names first so e.g. "shield of faith" wins over "shield".
_BUFF_DIDS_ORDERED: tuple[tuple[str, int], ...] = tuple(
    sorted(BUFF_EFFECT_DIDS.items(), key=lambda kv: len(kv[0]), reverse=True)
)


def effect_did_for_buff(name: str) -> Optional[int]:
    """Return the verified Effect DID (`0x70xxxxxx`) for a buff or stance name, if known."""
    low = (name or "").lower()
    for needle, did in _BUFF_DIDS_ORDERED:
        if needle in low:
            return did
    return None


def build_add_effect_payload(
    effect_did: int,
    effect_id: int,
    *,
    duration_sec: float = -1.0,
    applied_at: float = 0.0,
    stack_size: int = 1,
    suppress_alert: bool = False,
    expressed: bool = True,
    obj_id0: int = 0x0019A91D,
    obj_id1: int = 0x00014491,
    obj_id2: int = 0x0019A921,
) -> bytes:
    """Build the 90-byte `0x84FA/0x41` payload (matches `ddo_caster_gameplay.pcapng` byte-for-byte)."""
    head = (
        b"\x03"
        + struct.pack("<III", obj_id0 & 0xFFFFFFFF, obj_id1 & 0xFFFFFFFF, obj_id2 & 0xFFFFFFFF)
        + b"\x00\x00\x00\x00\x8e\x01"
        + struct.pack("<II", obj_id1 & 0xFFFFFFFF, 1)
        + struct.pack("<II", obj_id2 & 0xFFFFFFFF, 1)
        + b"\x00\x00\x00\x20"
        + struct.pack("<I", effect_did & 0xFFFFFFFF)
        + b"\x00\x00\x00\x10\x6d\x00\x08"
    )
    props = (
        encode_prop(PROP_EFFECT_STACK_SIZE, "Int32", int(stack_size))
        + encode_prop(PROP_EFFECT_ADR_REM, "Int32", 0)
        + encode_prop(PROP_EFFECT_ID, "Int32", int(effect_id))
        + encode_prop(PROP_EFFECT_APP_TIMESTAMP, "Timestamp", float(applied_at))
        + encode_prop(PROP_EFFECT_DURATION, "Float", float(duration_sec))
        + encode_prop(PROP_EFFECT_ARR_REM, "Int32", 0)
        + encode_prop(PROP_EFFECT_SUPPRESS_ALERT, "Bool", bool(suppress_alert))
        + encode_prop(PROP_EFFECT_IS_EXPRESSED, "Bool", bool(expressed))
    )
    return head + props


def build_add_effect_sub(
    seq_u16: int,
    effect_did: int,
    effect_id: int,
    *,
    duration_sec: float = -1.0,
    applied_at: float = 0.0,
) -> bytes:
    """Encode an S->C `0x84FA/0x41` (`EffectBar.add_effect`) sub-object."""
    from .quest_rewards import build_rpc_sub_object

    payload = build_add_effect_payload(
        effect_did,
        effect_id,
        duration_sec=duration_sec,
        applied_at=applied_at,
    )
    return build_rpc_sub_object(seq_u16, IFACE_EFFECT_BAR, METHOD_ADD_EFFECT, payload)


def build_remove_effect_sub(seq_u16: int, effect_id: int) -> bytes:
    """Encode an S->C `0x84FA/0x3F` (`EffectBar.remove_effect`) sub-object."""
    from .quest_rewards import build_rpc_sub_object

    payload = struct.pack("<I", int(effect_id) & 0xFFFFFFFF)
    return build_rpc_sub_object(seq_u16, IFACE_EFFECT_BAR, METHOD_REMOVE_EFFECT, payload)


def parse_add_effect_payload(payload: bytes) -> Optional[dict[str, object]]:
    """Decode an S->C `0x84FA/0x41` payload into effect DID and inner properties."""
    if len(payload) < 50:
        return None
    effect_did = struct.unpack_from("<I", payload, 39)[0]
    pos = 49
    try:
        cnt, pos = read_packed_uint(payload, pos)
    except ValueError:
        return None
    out: dict[str, object] = {"effect_did": effect_did}
    for _ in range(cnt):
        if pos + 2 > len(payload):
            break
        pid, pos = read_prop_id(payload, pos)
        entry = EFFECT_PROP_SCHEMA.get(pid)
        if entry is None:
            break
        _, tname = entry
        try:
            val, pos = read_prop_value(payload, pos, tname, EFFECT_PROP_SCHEMA)
        except (IndexError, struct.error, ValueError):
            break
        if pid == PROP_EFFECT_ID:
            out["effect_id"] = int(val)
        elif pid == PROP_EFFECT_DURATION:
            out["duration"] = float(val)
        elif pid == PROP_EFFECT_APP_TIMESTAMP:
            out["applied_at"] = float(val)
        elif pid == PROP_EFFECT_STACK_SIZE:
            out["stack_size"] = int(val)
        elif pid == PROP_EFFECT_IS_EXPRESSED:
            out["expressed"] = bool(val)
    return out


def parse_remove_effect_payload(payload: bytes) -> Optional[int]:
    """Decode an S->C `0x84FA/0x3F` `<u32 effect_id>` payload."""
    if len(payload) != 4:
        return None
    return struct.unpack_from("<I", payload, 0)[0]

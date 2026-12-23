"""Native DDO UI / World RPC builders and parsers verified from live captures.

Every wire layout below is verified byte-for-byte against `ddo-captures/sessions/`
(`2026-12-02_1831_decode`, `2026-12-04_144844_live_e5ea6523`, and
`2026-12-06_150522_grotto-quest-playthrough_fcfc1e4f`):

- `S->C 0x839F/0x44`: Floating `+XP` popup (token `0x0E0C997E`, table `0x25000002`, var `0x05D4B5DE`).
- `S->C 0x8B26/0x0D`: Object description reply to `C->S 0x8B26/0x0B` (`u32(0) + u32(did)`).
- `S->C 0x86CB/0x04`: Hover tooltip reply to `C->S 0x86CB/0x05` (`u32(did)`).
- `S->C 0x83A1/0x07`: Banner / alert DID (`u32(did)`).
- `S->C 0x8412/0x25`: Open loot window (`u32(1) + chest_iid[8]`).
- `S->C 0x8412/0x24`: Remove item from loot window (`item_iid[8]`).
- `C->S 0x86AD/0x10`: Quest entrance confirmation (`6 x u32`: req, u1, u2, u3, diff_pid, quest_did).
"""

from __future__ import annotations

import struct
from typing import Optional

from .quest_rewards import build_rpc_sub_object
from .wire_properties import encode_packed_uint

IFACE_XP_POPUP = 0x839F
METHOD_XP_POPUP = 0x44

IFACE_BANNER = 0x83A1
METHOD_BANNER_DID = 0x07

IFACE_GAME_TEXT = 0x83A5
METHOD_NPC_SPEECH = 0x46

IFACE_CONTAINER = 0x8412
METHOD_LOOT_ITEM_REMOVED = 0x24
METHOD_OPEN_LOOT = 0x25

IFACE_TOOLTIP = 0x86CB
METHOD_TOOLTIP_REPLY = 0x04
METHOD_TOOLTIP_REQ = 0x05

IFACE_QUEST_ENTRANCE = 0x86AD
METHOD_ENTER_QUEST = 0x10

IFACE_AREA = 0x86AA
METHOD_CHOOSE_DIFFICULTY = 0x04

IFACE_DESCRIPTION = 0x8B26
METHOD_DESCRIPTION_REQ = 0x0B
METHOD_DESCRIPTION_REPLY = 0x0D

# Constant prefix inside live `S->C 0x839F/0x44` after `<0x01><u32 obj_id>`.
_XP_POPUP_MID = bytes.fromhex("000000107f00007e990c0e02000025010000000104deb5d40501")

# Live-verified `Dungeon_*Difficulty` property IDs observed in `C->S 0x86AD/0x10`.
DIFFICULTY_BY_PID: dict[int, str] = {
    0x10002C92: "solo",    # Dungeon_SoloDifficulty
    0x10001BC6: "casual",  # Dungeon_EasyDifficulty
    0x10001BC4: "normal",  # Dungeon_MediumDifficulty
    0x10001BC7: "hard",    # Dungeon_HardDifficulty
}

# Live-verified quest / dungeon goal DIDs observed in `C->S 0x86AD/0x10`.
QUEST_SLUG_BY_ENTRANCE_DID: dict[int, str] = {
    0x7000B56C: "the_grotto_dungeon",      # The Grotto
    0x70002CE5: "heyton_s_rest",           # Heyton's Rest
    0x70002CE3: "heyton_s_rest",           # Heyton's Rest (quest wrapper)
    0x70002CE4: "the_storehouse_s_secret", # The Storehouse's Secret
    0x70002CE2: "the_storehouse_s_secret", # The Storehouse's Secret (quest wrapper)
    0x70002934: "the_cannith_crystal",     # The Cannith Crystal
    0x70002935: "the_cannith_crystal",     # The Cannith Crystal (quest wrapper)
    0x70002925: "the_collaborator",        # The Collaborator
    0x7000B56E: "korthos_island",          # Korthos Island (wilderness)
    0x70002CF4: "stopping_the_sahuagin",   # Stopping the Sahuagin (Misery's Peak chain)
}


def build_xp_popup_payload(xp_amount: int, obj_id: int = 0x00148BBD) -> bytes:
    """Build exact live `S->C 0x839F/0x44` floating `+XP` popup payload."""
    return b"\x01" + struct.pack("<I", obj_id & 0xFFFFFFFF) + _XP_POPUP_MID + encode_packed_uint(max(1, int(xp_amount)))


def build_xp_popup_sub(seq_u16: int, xp_amount: int, obj_id: int = 0x00148BBD) -> bytes:
    """Encode an `S->C 0x839F/0x44` floating `+XP` popup sub-object."""
    return build_rpc_sub_object(seq_u16, IFACE_XP_POPUP, METHOD_XP_POPUP, build_xp_popup_payload(xp_amount, obj_id))


def build_description_reply_sub(seq_u16: int, did: int) -> bytes:
    """Encode `S->C 0x8B26/0x0D` (`Description.description_info`) reply."""
    return build_rpc_sub_object(seq_u16, IFACE_DESCRIPTION, METHOD_DESCRIPTION_REPLY, struct.pack("<II", 0, did & 0xFFFFFFFF))


def build_tooltip_reply_sub(seq_u16: int, did: int) -> bytes:
    """Encode `S->C 0x86CB/0x04` (`Tooltip.tooltip_info`) reply."""
    return build_rpc_sub_object(seq_u16, IFACE_TOOLTIP, METHOD_TOOLTIP_REPLY, struct.pack("<I", did & 0xFFFFFFFF))


def build_banner_did_sub(seq_u16: int, did: int) -> bytes:
    """Encode `S->C 0x83A1/0x07` (`Banner.show_banner_did`)."""
    return build_rpc_sub_object(seq_u16, IFACE_BANNER, METHOD_BANNER_DID, struct.pack("<I", did & 0xFFFFFFFF))


def build_npc_speech_payload(token: int, table: int, obj_id: int = 0x00094352) -> bytes:
    """Build exact live 25-byte `S->C 0x83A5/0x46` NPC / DM speech payload."""
    return (
        b"\x01"
        + struct.pack("<I", obj_id & 0xFFFFFFFF)
        + b"\x00\x00\x00\x10\x7f\x00\x00"
        + struct.pack("<II", int(token) & 0xFFFFFFFF, int(table) & 0xFFFFFFFF)
        + b"\x01\x00\x00\x00\x00"
    )


def build_npc_speech_sub(seq_u16: int, token: int, table: int, obj_id: int = 0x00094352) -> bytes:
    """Encode `S->C 0x83A5/0x46` (`GameText.npc_speech`) sub-object."""
    return build_rpc_sub_object(seq_u16, IFACE_GAME_TEXT, METHOD_NPC_SPEECH, build_npc_speech_payload(token, table, obj_id))


def build_open_loot_sub(seq_u16: int, chest_iid: bytes) -> bytes:
    """Encode `S->C 0x8412/0x25` (`Container.open_loot`)."""
    return build_rpc_sub_object(seq_u16, IFACE_CONTAINER, METHOD_OPEN_LOOT, struct.pack("<I", 1) + chest_iid[:8])


def build_loot_item_removed_sub(seq_u16: int, item_iid: bytes) -> bytes:
    """Encode `S->C 0x8412/0x24` (`Container.loot_item_removed`)."""
    return build_rpc_sub_object(seq_u16, IFACE_CONTAINER, METHOD_LOOT_ITEM_REMOVED, item_iid[:8])


def parse_quest_entrance_rpc(payload: bytes) -> Optional[dict]:
    """Parse 24-byte `C->S 0x86AD/0x10` (`QuestEntrance.enter_quest`) RPC payload.

    Returns `{req_id, difficulty_pid, difficulty, quest_did, zone_slug}` or None if malformed.
    """
    if len(payload) < 24:
        return None
    req_id, _u1, _u2, _u3, diff_pid, quest_did = struct.unpack_from("<6I", payload, 0)
    difficulty = DIFFICULTY_BY_PID.get(diff_pid, "normal")
    zone_slug = QUEST_SLUG_BY_ENTRANCE_DID.get(quest_did)
    if zone_slug is None and quest_did:
        from .quest_rewards import QUEST_BY_DID

        qspec = QUEST_BY_DID.get(quest_did)
        if qspec is not None:
            zone_slug = qspec.dungeon_slug
    if zone_slug is None and quest_did:
        try:
            from . import areas

            for a in areas.catalog():
                if a.did == quest_did:
                    zone_slug = a.slug
                    break
        except Exception:
            pass
    return {
        "req_id": req_id,
        "difficulty_pid": diff_pid,
        "difficulty": difficulty,
        "quest_did": quest_did,
        "zone_slug": zone_slug,
    }

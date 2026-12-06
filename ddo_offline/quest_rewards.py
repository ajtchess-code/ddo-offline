"""Quest bestowal, journal properties, and end-reward container flows (clean-room).

Implements the exact S->C and C->S wire layouts documented in `docs/SYSTEMS_STATUS.md`:
- `0x83B5/0x73` Quest state RPC: five little-endian u32s
  - Bestow:   `[1, 0, quest_did, 1, bestower_did]`
  - Complete: `[1, 1, quest_did, 0, bestower_did]`
- Quest journal property IDs (`Status` enum 0x23000011: 0=Invalid, 1=Underway, 2=Failed, 3=Completed;
  `Chapter`, `Goal`, `NumCompleted`).
- `0x86F6/0x01` QuestReward offer: creates reward container (template `0x7000416B`) + offered item
  objects, then sends `0x86F6/0x01` with `u32(0) + container_iid[8]`.
- C->S `0x8412/0x39` (`Container.select_item`): selects one offered `item_iid`.
- C->S `0x86F6/0x05` (`QuestReward.choose_reward`): submits `container_iid` to claim the selected item.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Optional

QUEST_STATUS_INVALID = 0
QUEST_STATUS_UNDERWAY = 1
QUEST_STATUS_FAILED = 2
QUEST_STATUS_COMPLETED = 3

REWARD_CONTAINER_TEMPLATE = 0x7000416B
IFACE_QUEST_STATE = 0x83B5
METHOD_QUEST_STATE = 0x73
IFACE_QUEST_REWARD = 0x86F6
METHOD_OFFER_REWARD = 0x01
METHOD_CLOSE_REWARD = 0x02
METHOD_CHOOSE_REWARD = 0x05
IFACE_CONTAINER = 0x8412
METHOD_SELECT_ITEM = 0x39


@dataclass(frozen=True)
class RewardChoice:
    item_did: int
    name: str
    price: int = 50


@dataclass(frozen=True)
class QuestSpec:
    quest_did: int
    name: str
    bestower_did: int
    bestower_name: str
    dungeon_slug: str
    reward_override_did: int
    status_prop: int
    chapter_prop: int
    goal_prop: int
    completed_prop: int
    fallback_rewards: tuple[RewardChoice, ...] = ()


KORTHOS_QUESTS: tuple[QuestSpec, ...] = (
    QuestSpec(
        quest_did=0x70002935,
        name="The Cannith Crystal",
        bestower_did=0x7000B6B1,
        bestower_name="Baldar the Bold",
        dungeon_slug="the_cannith_crystal",
        reward_override_did=0x7000B8E1,
        status_prop=0x10001C1C,
        chapter_prop=0x10001C1F,
        goal_prop=0x10001C10,
        completed_prop=0x10001C07,
        fallback_rewards=(
            RewardChoice(0x7000B7DB, "Axe Bane", 60),
            RewardChoice(0x7000B7DE, "Bracers of Assistance", 60),
            RewardChoice(0x7000B7D6, "Spear Bane", 60),
        ),
    ),
    QuestSpec(
        quest_did=0x70002CE2,
        name="The Storehouse's Secret",
        bestower_did=0x7000B6B2,
        bestower_name="Linus Weir",
        dungeon_slug="the_storehouses_secret",
        reward_override_did=0x7000B8DB,
        status_prop=0x10001DE1,
        chapter_prop=0x10001DE2,
        goal_prop=0x10001DDE,
        completed_prop=0x10001DDD,
        fallback_rewards=(
            RewardChoice(0x7000B7E1, "Moldy Quarterstaff", 50),
            RewardChoice(0x7000B7DE, "Bracers of Assistance", 60),
            RewardChoice(0x7000B7DB, "Axe Bane", 60),
        ),
    ),
    QuestSpec(
        quest_did=0x70002CE3,
        name="Heyton's Rest",
        bestower_did=0x7000B6B0,
        bestower_name="Kaja Bauerdatter",
        dungeon_slug="heytons_rest",
        reward_override_did=0x7000B8DD,
        status_prop=0x10001DE3,
        chapter_prop=0x10001DE0,
        goal_prop=0x10001DE4,
        completed_prop=0x10001DD7,
        fallback_rewards=(
            RewardChoice(0x7000B7D6, "Spear Bane", 60),
            RewardChoice(0x7000B7DE, "Bracers of Assistance", 60),
            RewardChoice(0x7000B7DB, "Axe Bane", 60),
        ),
    ),
)

QUEST_BY_DID: dict[int, QuestSpec] = {q.quest_did: q for q in KORTHOS_QUESTS}
QUEST_BY_BESTOWER: dict[int, QuestSpec] = {q.bestower_did: q for q in KORTHOS_QUESTS}
QUEST_BY_SLUG: dict[str, QuestSpec] = {q.dungeon_slug: q for q in KORTHOS_QUESTS}


@dataclass
class PendingRewardOffer:
    quest: QuestSpec
    container_iid: bytes
    offered_items: list[tuple[bytes, RewardChoice]] = field(default_factory=list)
    selected_item_iid: bytes = b""


def _parse_did(v) -> int:
    if isinstance(v, int):
        return v
    if isinstance(v, str):
        try:
            return int(v, 16)
        except ValueError:
            return 0
    return 0


def resolve_reward_choices(quest: QuestSpec) -> list[RewardChoice]:
    """Read reward items from the quest's DAT `Treasure_Array` override, falling back to verified defaults."""
    try:
        from . import templates

        props = templates.template_properties(quest.reward_override_did) or {}
        arr = props.get("Treasure_Array")
        resolved: list[RewardChoice] = []
        if isinstance(arr, list):
            for entry in arr:
                if not isinstance(entry, dict):
                    continue
                item_did = _parse_did(
                    entry.get("Treasure_Item")
                    or entry.get("Creation_Entity")
                    or entry.get("Item_Template")
                )
                if not item_did:
                    for val in entry.values():
                        cand = _parse_did(val)
                        if (cand >> 24) == 0x70:
                            item_did = cand
                            break
                if not item_did:
                    continue
                ip = templates.template_properties(item_did) or {}
                nm = templates.resolve_string(ip.get("Name")) or f"Reward 0x{item_did:08X}"
                val_gp = max(20, int(ip.get("Item_Value") or 60))
                resolved.append(RewardChoice(item_did=item_did, name=nm, price=val_gp))
        if resolved:
            return resolved
    except Exception:
        pass
    return list(quest.fallback_rewards)


def build_rpc_sub_object(seq_u16: int, interface: int, method: int, payload: bytes) -> bytes:
    """Encode an S->C `02 40 01 00 <seq> 80 bd <len> <00 method interface plen payload>` sub-object."""
    rpc = struct.pack("<BHHI", 0, method & 0xFFFF, interface & 0xFFFF, len(payload)) + payload
    n = len(rpc)
    if n < 0x80:
        ln = bytes([n, 0])
    else:
        ln = bytes([0x80 | ((n >> 8) & 0x7F), n & 0xFF])
    return b"\x02\x40\x01\x00" + struct.pack("<H", seq_u16 & 0xFFFF) + b"\x80\xbd" + ln + rpc


def build_quest_state_rpc(seq_u16: int, quest: QuestSpec, *, completed: bool) -> bytes:
    """Build `0x83B5/0x73` quest state update RPC (exact 5 x u32 layout)."""
    if completed:
        payload = struct.pack("<5I", 1, 1, quest.quest_did, 0, quest.bestower_did)
    else:
        payload = struct.pack("<5I", 1, 0, quest.quest_did, 1, quest.bestower_did)
    return build_rpc_sub_object(seq_u16, IFACE_QUEST_STATE, METHOD_QUEST_STATE, payload)


def build_quest_journal_subs(cs, quest: QuestSpec, status: int, completions: int = 0) -> list[bytes]:
    """Emit character journal property updates (`Status`, `NumCompleted`) for `quest`."""
    from .world_combat import build_self_prop_sub_object, encode_signed_int32_wire

    return [
        build_self_prop_sub_object(cs.next_sub_seq(), quest.status_prop, encode_signed_int32_wire(status)),
        build_self_prop_sub_object(cs.next_sub_seq(), quest.completed_prop, encode_signed_int32_wire(completions)),
    ]


def build_quest_bestow_subs(cs, quest: QuestSpec, completions: int = 0) -> list[bytes]:
    """Build S->C sub-objects bestowing `quest` (RPC + journal props + chat banner)."""
    from .world_combat import build_server_chat_sub_object

    return [
        build_quest_state_rpc(cs.next_chat_seq(), quest, completed=False),
        *build_quest_journal_subs(cs, quest, QUEST_STATUS_UNDERWAY, completions),
        build_server_chat_sub_object(
            cs.next_chat_seq(),
            cs.next_msg_seq(),
            f"[Quest] Bestowed: {quest.name} (from {quest.bestower_name}).",
        ),
    ]


def build_reward_offer(
    cs,
    quest: QuestSpec,
    owner_iid: bytes,
    game_time: float,
) -> tuple[PendingRewardOffer, list[bytes]]:
    """Build the end-reward container + offered items + `0x86F6/0x01` RPC sub-objects."""
    from .store_delivery import build_item_create_body, item_sub_object
    from .world_combat import build_server_chat_sub_object

    base_n = getattr(cs, "store_items_delivered", 0) + 1
    container_iid = struct.pack("<I", 0xB2F00000 + (base_n & 0xFFFFF)) + b"\x04\x00\x2a\x03"
    cs.store_items_delivered = base_n + 1

    choices = resolve_reward_choices(quest)
    subs: list[bytes] = []
    c_body = build_item_create_body(REWARD_CONTAINER_TEMPLATE, container_iid, owner_iid, game_time)
    if c_body is not None:
        subs.append(item_sub_object(cs.next_entity_seq(container_iid), container_iid, b"\x80\x83", c_body))

    offered: list[tuple[bytes, RewardChoice]] = []
    for idx, ch in enumerate(choices, 1):
        item_iid = struct.pack("<I", 0xB2F10000 + ((base_n * 16 + idx) & 0xFFFFF)) + b"\x04\x00\x2a\x03"
        ib = build_item_create_body(ch.item_did, item_iid, owner_iid, game_time)
        if ib is not None:
            subs.append(item_sub_object(cs.next_entity_seq(item_iid), item_iid, b"\x80\x83", ib))
        offered.append((item_iid, ch))

    offer = PendingRewardOffer(quest=quest, container_iid=container_iid, offered_items=offered)
    # `0x86F6/0x01`: 4 zero bytes + 8-byte container IID
    subs.append(
        build_rpc_sub_object(
            cs.next_chat_seq(),
            IFACE_QUEST_REWARD,
            METHOD_OFFER_REWARD,
            b"\x00\x00\x00\x00" + container_iid[:8],
        )
    )
    names = ", ".join(f"{i}. {ch.name}" for i, (_, ch) in enumerate(offered, 1))
    subs.append(
        build_server_chat_sub_object(
            cs.next_chat_seq(),
            cs.next_msg_seq(),
            f"[Quest Reward] {quest.name} complete! Choose a reward in the window or type !claim <#>: {names}",
        )
    )
    return offer, subs


def build_quest_complete_subs(
    cs, quest: QuestSpec, completions: int, container_iid: bytes = b""
) -> list[bytes]:
    """Build S->C completion RPC (`0x83B5/0x73`), optional reward modal close (`0x86F6/0x02`), + journal props."""
    subs = [
        build_quest_state_rpc(cs.next_chat_seq(), quest, completed=True),
        *build_quest_journal_subs(cs, quest, QUEST_STATUS_COMPLETED, completions),
    ]
    if container_iid and len(container_iid) >= 8:
        subs.append(build_rpc_sub_object(cs.next_chat_seq(), IFACE_QUEST_REWARD, METHOD_CLOSE_REWARD, container_iid[:8]))
    return subs

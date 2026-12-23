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
import json
from dataclasses import dataclass, field
from functools import lru_cache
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
        dungeon_slug="the_storehouse_s_secret",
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
        dungeon_slug="heyton_s_rest",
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

GROTTO_QUEST = QuestSpec(
    quest_did=0x7000B56C, name="The Grotto", bestower_did=0x7000B571,
    bestower_name="Cellimas Villuhne", dungeon_slug="the_grotto_dungeon", reward_override_did=0,
    status_prop=0x10003E24, chapter_prop=0, goal_prop=0, completed_prop=0x10003E2E,
    fallback_rewards=(
        RewardChoice(0x7000B7F0, "Ember Great Axe"), RewardChoice(0x7000B7EC, "Ember Heavy Mace"),
        RewardChoice(0x7000B7F1, "Ember Longsword"), RewardChoice(0x7000B7E5, "Ember Rapier"),
        RewardChoice(0x7001B21E, "Ember Sickle"), RewardChoice(0x7000B7EA, "Soren's Handwraps"),
        RewardChoice(0x7000B7C9, "Eternal Wand of Burning Hands"),
        RewardChoice(0x7000DA28, "Eternal Wand of Nimbus of Light"),
        RewardChoice(0x70014A4D, "Ember Repeating Light Crossbow"), RewardChoice(0x70018CB0, "Ember Longbow"),
    ),
)
QUEST_BY_DID[GROTTO_QUEST.quest_did] = GROTTO_QUEST


@dataclass
class PendingRewardOffer:
    quest: QuestSpec
    container_iid: bytes
    offered_items: list[tuple[bytes, RewardChoice]] = field(default_factory=list)
    selected_item_iid: bytes = b""


@lru_cache(maxsize=1)
def _grotto_reward_capture() -> dict:
    from .quest_script import DEFAULT_DATA_DIR

    path = DEFAULT_DATA_DIR / "reference" / "grotto_cellimas_reward.json"
    return json.loads(path.read_text(encoding="utf-8"))


def grotto_reward_offer(owner_iid: bytes) -> tuple[PendingRewardOffer, list[dict]]:
    """Restore the captured reward object creation and slots for this character."""
    capture = _grotto_reward_capture()
    offer = PendingRewardOffer(GROTTO_QUEST, bytes.fromhex(capture["container_iid"]))
    choices = {choice.item_did: choice for choice in GROTTO_QUEST.fallback_rewards}
    entries = []
    for header, body in capture["pieces"]:
        if header[28:32] == "8083":
            did = struct.unpack("<I", bytes.fromhex(body[18:26]))[0]
            if did in choices:
                offer.offered_items.append((bytes.fromhex(header[12:28]), choices[did]))
        entries.append({"kind": "data", "pieces": [
            [header, body.replace(capture["owner_placeholder"], owner_iid.hex())],
        ]})
    return offer, entries


def _parse_did(v) -> int:
    if isinstance(v, int):
        return v
    if isinstance(v, str):
        try:
            return int(v, 16)
        except ValueError:
            return 0
    return 0


def _reward_item_dids(entry: dict):
    nested = entry.get("Treasure_Entity_Array")
    if isinstance(nested, list):
        for child in nested:
            if isinstance(child, dict):
                did = _parse_did(child.get("Treasure_Entity"))
                if did >> 24 == 0x70:
                    yield did
        return
    for field in ("Treasure_Item", "Creation_Entity", "Item_Template"):
        did = _parse_did(entry.get(field))
        if did >> 24 == 0x70:
            yield did
            return
    for value in entry.values():
        did = _parse_did(value)
        if did >> 24 == 0x70:
            yield did
            return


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
                for item_did in _reward_item_dids(entry):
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

    out: list[bytes] = []
    if quest.status_prop:
        out.append(build_self_prop_sub_object(cs.next_sub_seq(), quest.status_prop, encode_signed_int32_wire(status)))
    if quest.completed_prop:
        out.append(build_self_prop_sub_object(cs.next_sub_seq(), quest.completed_prop, encode_signed_int32_wire(completions)))
    return out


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


DYNAMIC_QUEST_SPECS: dict[int, QuestSpec] = {}

REWARD_NAME_TO_DID: dict[str, int] = {
    "axe bane": 0x7000B7DB,
    "bracers of assistance": 0x7000B7DE,
    "spear bane": 0x7000B7D6,
    "moldy quarterstaff": 0x7000B7E1,
    "ember great axe": 0x7000B7F0,
    "ember heavy mace": 0x7000B7EC,
    "ember longsword": 0x7000B7F1,
    "ember rapier": 0x7000B7E5,
    "ember sickle": 0x7001B21E,
    "soren's handwraps": 0x7000B7EA,
    "eternal wand of burning hands": 0x7000B7C9,
    "eternal wand of nimbus of light": 0x7000DA28,
    "ember repeating light crossbow": 0x70014A4D,
    "ember longbow": 0x70018CB0,
    "potion of cure light wounds": 0x700033FA,
    "potion of cure moderate wounds": 0x700033FA,
}


def lookup_quest_spec(quest_did: int) -> Optional[QuestSpec]:
    """Resolve either a curated Korthos/Grotto quest or a dynamic reconstructed quest spec."""
    return QUEST_BY_DID.get(int(quest_did)) or DYNAMIC_QUEST_SPECS.get(int(quest_did))


def build_dynamic_quest_spec(recon_spec, *, db_path=None) -> QuestSpec:
    """Map any `quest_engine.ReconstructedQuestSpec` to a native `QuestSpec` with real `0x70xxxxxx` rewards."""
    import zlib
    from .live_rules import lookup_random_loot

    nm_low = (recon_spec.name or "").strip().lower()
    for q in (*KORTHOS_QUESTS, GROTTO_QUEST):
        if q.name.lower() == nm_low or q.dungeon_slug == recon_spec.zone_slug:
            return q

    quest_did = 0x70E00000 | (zlib.crc32(recon_spec.quest_key.encode("utf-8")) & 0xFFFFF)
    if quest_did in DYNAMIC_QUEST_SPECS:
        return DYNAMIC_QUEST_SPECS[quest_did]

    choices: list[RewardChoice] = []
    for rname in getattr(recon_spec, "reward_pool", ()):
        did = REWARD_NAME_TO_DID.get(str(rname).strip().lower(), 0x7000B7DE)
        choices.append(RewardChoice(item_did=did, name=str(rname), price=max(40, int(recon_spec.heroic_level) * 45)))
    if not choices:
        for item in lookup_random_loot(int(getattr(recon_spec, "heroic_level", 1)), count=3, db_path=db_path):
            choices.append(RewardChoice(item_did=int(item.get("did", 0x7000B7DE)), name=str(item["name"]), price=int(item.get("price", 60))))
    if not choices:
        choices = [RewardChoice(0x7000B7F1, "Ember Longsword", 60), RewardChoice(0x7000B7DE, "Bracers of Assistance", 60)]

    spec = QuestSpec(
        quest_did=quest_did,
        name=recon_spec.name,
        bestower_did=0x7000B6B1,
        bestower_name=recon_spec.giver_name,
        dungeon_slug=recon_spec.zone_slug,
        reward_override_did=0,
        status_prop=0,
        chapter_prop=0,
        goal_prop=0,
        completed_prop=0,
        fallback_rewards=tuple(choices),
    )
    DYNAMIC_QUEST_SPECS[quest_did] = spec
    return spec

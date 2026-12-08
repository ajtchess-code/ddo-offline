"""The UI/RPC channel (`80 bd`): interface + method calls between client and server.

Body: `00 <u16 method> <u16 interface> <u32 payload length> <payload>` (little endian). The
client's script library has one generated stub per client -> server method; each writes its
arguments in order as u32 (`2`), u64 object/data id (`4`), a property bundle (`5`) or a byte (`1`).
Server -> client messages use the same interfaces with their own method numbers (dialogue is
interface 0x8573 method 0x06, its close is 0x0a). See docs/RPC.md.

Names below are only the ones confirmed from captures; the rest stay numbered.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Optional

INTERFACE_NAMES: dict[int, str] = {
    0x8573: "Conversation",
    0x8412: "Container",
    0x83A9: "UseItem",
    0x8A3B: "Target",
    0x86CB: "Tooltip",
    0x8B26: "Description",
    0x879E: "TimedUse",
    0x86F6: "QuestReward",
    0x86AD: "QuestEntrance",
    0x86AA: "Area",  # method 02: you are here (position + area id), 06: current area id; client 04: difficulty
    0x895A: "Bank",
    0x875D: "AuctionHouse",
    0x85CC: "GuildAirship",
    0x88BE: "Hireling",
    0x88B4: "HirelingCommand",
    0x8A38: "ItemInspection",
    0x85AF: "SocialFeed",
    0x83A5: "GameText",
    0x83B5: "TargetStatus",
    0x84FA: "EffectBar",
    0x83A1: "Banner",
    0x8AE1: "Ability",
    0x83AB: "Fellowship",
    0x8518: "CombatFeedback",
    0x8653: "CursorHover",
    0x8648: "DungeonAlert",
    0x8AC5: "Trade",
}

METHOD_NAMES: dict[tuple[int, int], str] = {
    (0x8573, 0x01): "click_option",  # i32 option (-1 = continue), u32 dialogue id
    (0x8573, 0x06): "show_dialogue",
    (0x8573, 0x0A): "close_dialogue",
    (0x8412, 0x11): "move_item",
    (0x8412, 0x21): "close_loot",
    (0x8412, 0x24): "loot_item_removed",
    (0x8412, 0x25): "open_loot",
    (0x8412, 0x33): "take_item",
    (0x8412, 0x39): "select_item",
    (0x8412, 0x41): "sort_inventory",
    (0x895A, 0x01): "query_items",
    (0x895A, 0x06): "items_updated",
    (0x895A, 0x0B): "deposit_item",
    (0x895A, 0x0C): "withdraw_item",
    (0x895A, 0x10): "open_bank",
    (0x895A, 0x39): "tab_list",
    (0x895A, 0x3C): "request_tabs",
    (0x895A, 0x67): "query_page",
    (0x875D, 0x25): "search",
    (0x8A38, 0x1D): "request_proxy_item",
    (0x8A38, 0x1E): "proxy_item_info",
    (0x83A9, 0x21): "use",  # u32 count, u64 item
    (0x8A3B, 0x03): "set_target",
    (0x86CB, 0x04): "tooltip_info",
    (0x86CB, 0x05): "request_tooltip",
    (0x8B26, 0x0B): "request_description",
    (0x8B26, 0x0D): "description_info",
    (0x879E, 0x01): "set_item_locked",
    (0x879E, 0x09): "use_timed_object",
    (0x86F6, 0x01): "offer_reward",
    (0x86F6, 0x02): "close_reward",
    (0x86F6, 0x05): "choose_reward",
    (0x86AD, 0x10): "enter_quest",
    (0x86AA, 0x04): "choose_difficulty",
    (0x86AA, 0x02): "enter_area",
    (0x86AA, 0x06): "set_area",
    (0x86AA, 0x0C): "area_update",
    (0x83A5, 0x1B): "system_text",
    (0x83A5, 0x42): "area_info",
    (0x84FA, 0x3F): "remove_effect",
    (0x84FA, 0x41): "add_effect",
    (0x83A1, 0x07): "show_banner_did",
    (0x83A1, 0x09): "show_banner",
    (0x8653, 0x01): "hover_entity",
    (0x8AE1, 0x0B): "activate_ability",
    (0x8518, 0x10): "combat_update",
    (0x83AB, 0x8B): "controller_update",
    (0x83B5, 0x3E): "quest_list",
    (0x83B5, 0x41): "objectives",
    (0x83B5, 0x42): "quest_summary",
    (0x83B5, 0x4A): "set_quest_flags",
    (0x83B5, 0x4B): "clear_quest_flags",
    (0x83B5, 0x4C): "clear_target_prop_12d2",
    (0x83B5, 0x5E): "clear_target_decay_flag",
    (0x83B5, 0x62): "clear_target_reward_flag",
    (0x83B5, 0x73): "quest_state",
    (0x83B5, 0x8D): "clear_target_trap_feat_flags",
}


@dataclass(frozen=True)
class RpcCall:
    interface: int
    method: int
    payload: bytes

    @property
    def name(self) -> str:
        iface = INTERFACE_NAMES.get(self.interface, f"0x{self.interface:04X}")
        meth = METHOD_NAMES.get((self.interface, self.method), f"0x{self.method:02X}")
        return f"{iface}.{meth}"


def parse_rpc(body: bytes) -> Optional[RpcCall]:
    """Parse an `80 bd` body (starting at its version byte)."""
    if len(body) < 5 or body[0] != 0:
        return None
    method, iface = struct.unpack_from("<HH", body, 1)
    if not iface & 0x8000:
        return None
    payload = b""
    if len(body) >= 9:
        n = struct.unpack_from("<I", body, 5)[0]
        if 9 + n <= len(body):
            payload = body[9 : 9 + n]
    return RpcCall(iface, method, payload)


def used_object(call: RpcCall) -> Optional[bytes]:
    """The object a "use" call acts on, for calls that use an object (8-byte instance id)."""
    if (call.interface, call.method) == (0x879E, 0x09) and len(call.payload) >= 12:
        return call.payload[4:12]  # u32 object DID, u64 object, ...
    # UseItem.use (u32 count, u64 item) is already read from the message by the use handler.
    return None


def find_all_rpcs(sub_body: bytes) -> list[RpcCall]:
    """Find and parse every `80 bd` RPC call in a message buffer."""
    calls: list[RpcCall] = []
    i = sub_body.find(b"\x80\xbd")
    while i != -1:
        call = parse_rpc(sub_body[i + 4 :])
        if call is not None:
            calls.append(call)
            step = 13 + len(call.payload) if call.payload else 9
            i = sub_body.find(b"\x80\xbd", i + step)
        else:
            i = sub_body.find(b"\x80\xbd", i + 2)
    return calls


def find_rpc(sub_body: bytes) -> Optional[RpcCall]:
    """Find and parse the first `80 bd` call in a message (header bytes, then the body)."""
    calls = find_all_rpcs(sub_body)
    return calls[0] if calls else None

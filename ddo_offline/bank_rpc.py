"""Native ERS Bank Window (`0x895A`) protocol handler for DDO Offline.

Wire layout verified directly from live DDO capture (`2026-12-04_144844_live_e5ea6523`)
cross-referenced with `client_gamelogic.dat` DID `0x34000000` (`Bank_ERS_*` properties):
  - `S->C 0x895A/0x10` (0B): Open Bank UI window
  - `C->S 0x895A/0x3C` (12B): `<u32 tab_group><u64 char_iid>` request bank tabs
  - `S->C 0x895A/0x39` (23B): `<u32 0><u32 tab_group><u8 count><u64 tab_iid><u16 cap><u32 0>`
  - `C->S 0x895A/0x01` / `0x67` (85B): query/filter items (`Bank_ERS_TabIID`, search, sort, level range)
  - `S->C 0x895A/0x06`: item page response with a 39-byte empty form and larger item pages.
    This handler currently uses an empty body as a refresh acknowledgment.
  - `C->S 0x895A/0x0B` (24B): `<u32 flags><u32 tab_group><u64 item_iid><u64 char_iid>` deposit item
  - `C->S 0x895A/0x0C` (20B): `<u64 tab_iid><u32 dest_slot><u64 item_iid>` withdraw item
"""

from __future__ import annotations

import struct
from typing import TYPE_CHECKING

from .client_rpc import RpcCall

if TYPE_CHECKING:
    from .turbine_protocol import TurbineSession
    from .world_combat import LiveZoneCombatState

IFACE_BANK = 0x895A
METHOD_QUERY_ITEMS = 0x01
METHOD_ITEMS_UPDATED = 0x06
METHOD_DEPOSIT_ITEM = 0x0B
METHOD_WITHDRAW_ITEM = 0x0C
METHOD_OPEN_BANK = 0x10
METHOD_TAB_LIST = 0x39
METHOD_REQUEST_TABS = 0x3C
METHOD_QUERY_PAGE = 0x67

# Stable synthetic 8-byte tab IID per tab_group (matches 0x10000000000a14dd-style bank tab IIDs).
_BANK_TAB_BASE = 0x10000000000A14D0
# Stable synthetic 8-byte item IID for persisted SQLite bank rows (`<u32 row_id><04 00 2a 03>`).
_BANK_ITEM_SUFFIX = b"\x04\x00\x2a\x03"


def bank_row_iid(bank_row_id: int) -> bytes:
    """Deterministic 8-byte wire IID for a SQLite `character_bank` row."""
    return struct.pack("<I", 0xB0000000 | (int(bank_row_id) & 0x0FFFFFFF)) + _BANK_ITEM_SUFFIX


def build_open_bank_packet(session: "TurbineSession", combat_st: "LiveZoneCombatState") -> bytes:
    """Emit `S->C 0x895A/0x10` (0-byte payload) to open the native DDO Bank window."""
    from .quest_rewards import build_rpc_sub_object
    from .world_combat import pack_combat_sub_objects

    sub = build_rpc_sub_object(combat_st.next_chat_seq(), IFACE_BANK, METHOD_OPEN_BANK, b"")
    return pack_combat_sub_objects(session, [sub])


def build_bank_tab_list_sub(combat_st: "LiveZoneCombatState", tab_group: int, capacity: int = 40) -> bytes:
    """Encode `S->C 0x895A/0x39` (23B) declaring one Kundarak vault tab for `tab_group`."""
    from .quest_rewards import build_rpc_sub_object

    tab_iid = struct.pack("<Q", _BANK_TAB_BASE + (tab_group & 0xFF))
    payload = struct.pack("<IIB", 0, tab_group & 0xFFFFFFFF, 1) + tab_iid + struct.pack("<HI", capacity & 0xFFFF, 0)
    return build_rpc_sub_object(combat_st.next_chat_seq(), IFACE_BANK, METHOD_TAB_LIST, payload)


def build_bank_refresh_ack_sub(combat_st: "LiveZoneCombatState") -> bytes:
    """Encode `S->C 0x895A/0x06` (0B) acknowledging bank state update."""
    from .quest_rewards import build_rpc_sub_object

    return build_rpc_sub_object(combat_st.next_chat_seq(), IFACE_BANK, METHOD_ITEMS_UPDATED, b"")


def handle_bank_rpc(
    handler,
    session: "TurbineSession",
    combat_st: "LiveZoneCombatState",
    rpc: RpcCall,
) -> list[bytes]:
    """Handle incoming `C->S 0x895A` ERS Bank RPC calls backed by SQLite `character_bank`."""
    from .ddo_login_flow import add_bank_item, load_bank_items, remove_bank_item
    from .store_delivery import build_store_delivery, remove_item_sub_object
    from .turbine_protocol import turbine_server_time
    from .world_combat import build_server_chat_sub_object, pack_combat_sub_objects

    if session.zone_transfer is None:
        return []
    char_iid = session.zone_transfer.char_iid
    subs: list[bytes] = []
    extra_packets: list[bytes] = []

    if rpc.method == METHOD_REQUEST_TABS:
        tab_group = struct.unpack_from("<I", rpc.payload, 0)[0] if len(rpc.payload) >= 4 else 2
        subs.append(build_bank_tab_list_sub(combat_st, tab_group))

    elif rpc.method in (METHOD_QUERY_ITEMS, METHOD_QUERY_PAGE):
        subs.append(build_bank_refresh_ack_sub(combat_st))

    elif rpc.method == METHOD_DEPOSIT_ITEM and len(rpc.payload) >= 16:
        item_iid = rpc.payload[8:16]
        if item_iid in combat_st.locked_items:
            subs.append(
                build_server_chat_sub_object(
                    combat_st.next_chat_seq(),
                    combat_st.next_msg_seq(),
                    "[Kundarak Bank] Unlock that item before depositing it.",
                )
            )
        elif item_iid == combat_st.equipped_weapon_iid:
            subs.append(
                build_server_chat_sub_object(
                    combat_st.next_chat_seq(),
                    combat_st.next_msg_seq(),
                    "[Kundarak Bank] Unequip that item before depositing it.",
                )
            )
        elif item_iid in combat_st.registered_items:
            did, name = combat_st.registered_items[item_iid]
            price = combat_st.item_prices.get(item_iid, 10)
            row_id = add_bank_item(char_iid, did, name, price=price)
            if not row_id:
                error = build_server_chat_sub_object(
                    combat_st.next_chat_seq(),
                    combat_st.next_msg_seq(),
                    "[Kundarak Bank] Could not save the deposit. The item is still in your backpack.",
                )
                return [pack_combat_sub_objects(session, [error])]
            combat_st.registered_items.pop(item_iid)
            combat_st.item_prices.pop(item_iid, None)
            for sl, siid in list(combat_st.backpack_slots.items()):
                if siid == item_iid:
                    combat_st.backpack_slots.pop(sl, None)
            # Remember original wire IID -> SQLite bank row ID for immediate native withdraw in the same session.
            combat_st.__dict__.setdefault("bank_iid_to_row", {})[item_iid] = row_id
            handler._persist_inventory(session, combat_st)
            subs.append(remove_item_sub_object(combat_st, item_iid))
            subs.append(build_bank_refresh_ack_sub(combat_st))
            subs.append(
                build_server_chat_sub_object(
                    combat_st.next_chat_seq(),
                    combat_st.next_msg_seq(),
                    f"[Kundarak Bank] Deposited {name} into your vault.",
                )
            )
        else:
            subs.append(build_bank_refresh_ack_sub(combat_st))

    elif rpc.method == METHOD_WITHDRAW_ITEM and len(rpc.payload) >= 20:
        req_iid = rpc.payload[12:20]
        iid_map: dict[bytes, int] = combat_st.__dict__.setdefault("bank_iid_to_row", {})
        target_row_id = iid_map.pop(req_iid, None)
        rows = load_bank_items(char_iid)
        match = None
        if target_row_id is not None:
            match = next((r for r in rows if r["id"] == target_row_id), None)
        if match is None:
            match = next((r for r in rows if bank_row_iid(r["id"]) == req_iid), None)
        if match is not None:
            withdrawn = remove_bank_item(char_iid, match["id"])
            if withdrawn is not None:
                deliv_subs = build_store_delivery(
                    combat_st,
                    withdrawn["item_did"],
                    char_iid,
                    turbine_server_time(),
                    item_name=withdrawn["name"],
                    price=withdrawn["price"],
                )
                handler._persist_inventory(session, combat_st)
                subs.extend(deliv_subs)
                subs.append(build_bank_refresh_ack_sub(combat_st))
                subs.append(
                    build_server_chat_sub_object(
                        combat_st.next_chat_seq(),
                        combat_st.next_msg_seq(),
                        f"[Kundarak Bank] Withdrew {withdrawn['name']} to your backpack.",
                    )
                )
        else:
            subs.append(build_bank_refresh_ack_sub(combat_st))
    else:
        subs.append(build_bank_refresh_ack_sub(combat_st))

    out = list(extra_packets)
    if subs:
        out.append(pack_combat_sub_objects(session, subs))
    return out

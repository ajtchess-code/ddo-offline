"""Native ERS Bank Window (`0x895A`) protocol handler for DDO Offline.

Wire layout verified directly from live DDO capture (`2026-12-04_144844_live_e5ea6523`)
cross-referenced with `client_gamelogic.dat` DID `0x34000000` (`Bank_ERS_*` properties):
  - `S->C 0x895A/0x10` (0B): Open Bank UI window
  - `C->S 0x895A/0x3C` (12B): `<u32 tab_group><u64 char_iid>` request bank tabs
  - `S->C 0x895A/0x39` (23B): `<u32 0><u32 tab_group><u8 count><u64 tab_iid><u16 cap><u32 0>`
  - `C->S 0x895A/0x01` / `0x67` (85B): query/filter items (`Bank_ERS_TabIID`, search, sort, level range,
    ending with `<u32 tab_group><u64 char_iid>`)
  - `S->C 0x895A/0x06`: bank items updated (`6 x <u32>` header + object graph + `Bank_ERS_*` item entries,
    per live capture `2026-12-04_144844_live_e5ea6523` and WLIB `fn_df730`)
  - `C->S 0x895A/0x0B` (24B): `<u32 flags><u32 tab_group><u64 item_iid><u64 char_iid>` deposit item
  - `C->S 0x895A/0x0C` (20B): `<u64 tab_iid><u32 dest_slot/tab><u64 item_iid>` withdraw item
"""

from __future__ import annotations

import struct
import time
from typing import TYPE_CHECKING, Optional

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

# Live capacities observed in `2026-12-04_144844_live_e5ea6523`:
# 1 = Character Bank (80), 2 = Shared Bank (40), 3 = Crafting Storage (30), 4 = Reincarnation Cache (20).
BANK_TAB_CAPACITIES: dict[int, int] = {
    1: 80,
    2: 40,
    3: 30,
    4: 20,
}

# Verified `Bank_ERS_*` property IDs from `0x34000000` and live `0x895A/0x06`.
PROP_BANK_TAB_IID = 0x1000BFE3
PROP_BANK_ITEM_IID = 0x10004298
PROP_BANK_ITEM_DID = 0x100042B9
PROP_BANK_ITEM_LEVEL = 0x1000BF0A
PROP_BANK_QUANTITY = 0x100042FF
PROP_BANK_DATE_ADDED = 0x1000BFC9
PROP_BANK_ENCUMBRANCE = 0x1000429F
PROP_BANK_ITEM_MANAGER_IID = 0x100042E2
PROP_BANK_ITEM_SLOT = 0x1000BF26
PROP_BANK_TYPE = 0x1000AA2F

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


def build_bank_tab_list_sub(combat_st: "LiveZoneCombatState", tab_group: int, capacity: Optional[int] = None) -> bytes:
    """Encode `S->C 0x895A/0x39` (23B) declaring one Kundarak vault tab for `tab_group`."""
    from .quest_rewards import build_rpc_sub_object

    cap = capacity if capacity is not None else BANK_TAB_CAPACITIES.get(int(tab_group), 40)
    tab_iid = struct.pack("<Q", _BANK_TAB_BASE + (tab_group & 0xFF))
    payload = struct.pack("<IIB", 0, tab_group & 0xFFFFFFFF, 1) + tab_iid + struct.pack("<HI", cap & 0xFFFF, 0)
    return build_rpc_sub_object(combat_st.next_chat_seq(), IFACE_BANK, METHOD_TAB_LIST, payload)


def build_bank_refresh_ack_sub(combat_st: "LiveZoneCombatState") -> bytes:
    """Encode `S->C 0x895A/0x06` (28B: 6 uint32 header fields + 0 item count) per WLIB `fn_df730`."""
    from .quest_rewards import build_rpc_sub_object

    return build_rpc_sub_object(combat_st.next_chat_seq(), IFACE_BANK, METHOD_ITEMS_UPDATED, b"\x00" * 28)


def build_bank_items_updated_payload(
    items: list[dict],
    tab_group: int = 2,
    capacity: Optional[int] = None,
    *,
    now_ts: Optional[int] = None,
    obj_id_base: int = 0x000A52C2,
) -> bytes:
    """Build the live-verified `S->C 0x895A/0x06` payload rendering all bank items in `tab_group`."""
    from .wire_properties import encode_packed_uint, encode_prop

    cap = capacity if capacity is not None else BANK_TAB_CAPACITIES.get(int(tab_group), 40)
    used = len(items)
    ts = int(time.time()) if now_ts is None else int(now_ts)
    root_id = obj_id_base & 0xFFFFFFFF
    item_ids = [(root_id + 1 + i) & 0xFFFFFFFF for i in range(used)]

    out = bytearray()
    out.extend(struct.pack("<6I", cap, used, 1 if used else 0, 1 if used else 0, int(tab_group) & 0xFFFFFFFF, used))
    out.append(min(255, 1 + used))
    out.extend(struct.pack("<I", root_id))
    for oid in item_ids:
        out.extend(struct.pack("<I", oid))
    out.extend(b"\x00\x00\x00\x10\x72\x00")
    out.extend(struct.pack("<I", used))
    for oid in item_ids:
        out.extend(struct.pack("<I", oid))

    for row in items:
        row_id = int(row.get("id", 0))
        wire_iid = row.get("wire_iid") or bank_row_iid(row_id)
        item_iid_u64 = struct.unpack("<Q", wire_iid[:8])[0]
        item_did = int(row.get("item_did", 0))
        item_level = max(0, int(row.get("item_level", 1) or 1))
        quantity = max(1, int(row.get("quantity", 1) or 1))
        out.extend(b"\x00\x00\x00\x10\x47\x09")
        out.extend(encode_packed_uint(10))
        out.extend(encode_prop(PROP_BANK_TAB_IID, "InstanceID", 0))
        out.extend(encode_prop(PROP_BANK_ITEM_IID, "InstanceID", item_iid_u64))
        out.extend(encode_prop(PROP_BANK_ITEM_DID, "DataID", item_did))
        out.extend(encode_prop(PROP_BANK_ITEM_LEVEL, "Int32", item_level))
        out.extend(encode_prop(PROP_BANK_QUANTITY, "Int32", quantity))
        out.extend(encode_prop(PROP_BANK_DATE_ADDED, "Int64", ts))
        out.extend(encode_prop(PROP_BANK_ENCUMBRANCE, "Int32", 1))
        out.extend(encode_prop(PROP_BANK_ITEM_MANAGER_IID, "InstanceID", 0))
        out.extend(encode_prop(PROP_BANK_ITEM_SLOT, "Enum", 128))
        out.extend(encode_prop(PROP_BANK_TYPE, "Enum", int(tab_group)))
        out.append(0x00)
    return bytes(out)


def build_bank_items_updated_sub(
    combat_st: "LiveZoneCombatState",
    items: list[dict],
    tab_group: int = 2,
    capacity: Optional[int] = None,
) -> bytes:
    """Encode a populated `S->C 0x895A/0x06` (`Bank.items_updated`) sub-object."""
    from .quest_rewards import build_rpc_sub_object

    payload = build_bank_items_updated_payload(items, tab_group=tab_group, capacity=capacity)
    return build_rpc_sub_object(combat_st.next_chat_seq(), IFACE_BANK, METHOD_ITEMS_UPDATED, payload)


def _query_tab_group(payload: bytes, default: int = 2) -> int:
    if len(payload) >= 12:
        tab = struct.unpack_from("<I", payload, len(payload) - 12)[0]
        if 1 <= tab <= 10:
            return int(tab)
    return default


def deposit_backpack_item(
    session,
    combat_st,
    item_iid: bytes,
    did: int,
    name: str,
    price: int,
    *,
    tab_group: int = 1,
    quantity: int = 1,
    item_level: int = 1,
) -> int:
    from .ddo_login_flow import save_bank_transfer

    inventory = [
        item for item in combat_st.inventory_snapshot()
        if item["item_iid"] not in (item_iid, session.grotto_key_iid)
    ]
    row_id = save_bank_transfer(
        session.zone_transfer.char_iid,
        inventory,
        deposit=(did, name, price),
        tab_group=tab_group,
        quantity=quantity,
        item_level=item_level,
    )
    if row_id:
        combat_st.discard_backpack_item(item_iid)
    return row_id


def withdraw_bank_item(session, combat_st, bank_item: dict, *, tab_group: int = 1) -> list[bytes]:
    from .ddo_login_flow import save_bank_transfer
    from .store_delivery import build_store_delivery
    from .turbine_protocol import turbine_server_time

    char_iid = session.zone_transfer.char_iid
    inventory = [
        item for item in combat_st.inventory_snapshot()
        if item["item_iid"] != session.grotto_key_iid
    ]

    def commit_item(item: dict) -> bool:
        return bool(
            save_bank_transfer(
                char_iid, [*inventory, item], withdraw_id=bank_item["id"], tab_group=tab_group
            )
        )

    return build_store_delivery(
        combat_st, bank_item["item_did"], char_iid, turbine_server_time(),
        item_name=bank_item["name"], price=bank_item["price"], commit_item=commit_item,
    )


def handle_bank_rpc(
    session: "TurbineSession",
    combat_st: "LiveZoneCombatState",
    rpc: RpcCall,
) -> list[bytes]:
    """Handle incoming `C->S 0x895A` ERS Bank RPC calls backed by SQLite `character_bank`."""
    from .ddo_login_flow import load_bank_items
    from .store_delivery import remove_item_sub_object
    from .world_combat import build_server_chat_sub_object, pack_combat_sub_objects

    if session.zone_transfer is None:
        return []
    char_iid = session.zone_transfer.char_iid
    subs: list[bytes] = []
    extra_packets: list[bytes] = []
    last_tab = int(combat_st.__dict__.get("last_bank_tab", 1))

    if rpc.method == METHOD_REQUEST_TABS:
        tab_group = struct.unpack_from("<I", rpc.payload, 0)[0] if len(rpc.payload) >= 4 else 2
        combat_st.__dict__["last_bank_tab"] = tab_group
        subs.append(build_bank_tab_list_sub(combat_st, tab_group))

    elif rpc.method in (METHOD_QUERY_ITEMS, METHOD_QUERY_PAGE):
        tab_group = _query_tab_group(rpc.payload, default=last_tab)
        combat_st.__dict__["last_bank_tab"] = tab_group
        rows = load_bank_items(char_iid, tab_group=tab_group)
        subs.append(build_bank_items_updated_sub(combat_st, rows, tab_group=tab_group))

    elif rpc.method == METHOD_DEPOSIT_ITEM and len(rpc.payload) >= 16:
        tab_group = struct.unpack_from("<I", rpc.payload, 4)[0] or last_tab
        if tab_group not in BANK_TAB_CAPACITIES:
            tab_group = 1
        combat_st.__dict__["last_bank_tab"] = tab_group
        item_iid = rpc.payload[8:16]
        if item_iid in combat_st.locked_items:
            subs.append(
                build_server_chat_sub_object(
                    combat_st.next_chat_seq(),
                    combat_st.next_msg_seq(),
                    "[Kundarak Bank] Unlock that item before depositing it.",
                )
            )
        elif item_iid in (combat_st.equipped_weapon_iid, combat_st.equipped_ammo_iid):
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
            qty = max(1, int(getattr(combat_st, "item_stacks", {}).get(item_iid, 1)))
            row_id = deposit_backpack_item(
                session, combat_st, item_iid, did, name, price, tab_group=tab_group, quantity=qty
            )
            if not row_id:
                error = build_server_chat_sub_object(
                    combat_st.next_chat_seq(),
                    combat_st.next_msg_seq(),
                    "[Kundarak Bank] Could not save the deposit. The item is still in your backpack.",
                )
                return [pack_combat_sub_objects(session, [error])]
            # Remember original wire IID -> SQLite bank row ID for immediate native withdraw in the same session.
            combat_st.__dict__.setdefault("bank_iid_to_row", {})[item_iid] = row_id
            subs.append(remove_item_sub_object(combat_st, item_iid))
            rows = load_bank_items(char_iid, tab_group=tab_group)
            subs.append(build_bank_items_updated_sub(combat_st, rows, tab_group=tab_group))
            vault_label = "Shared Bank" if tab_group == 2 else "vault"
            subs.append(
                build_server_chat_sub_object(
                    combat_st.next_chat_seq(),
                    combat_st.next_msg_seq(),
                    f"[Kundarak Bank] Deposited {name} into your {vault_label}.",
                )
            )
        else:
            rows = load_bank_items(char_iid, tab_group=tab_group)
            subs.append(build_bank_items_updated_sub(combat_st, rows, tab_group=tab_group))

    elif rpc.method == METHOD_WITHDRAW_ITEM and len(rpc.payload) >= 20:
        tab_hint = struct.unpack_from("<I", rpc.payload, 8)[0]
        tab_group = tab_hint if tab_hint in BANK_TAB_CAPACITIES else last_tab
        req_iid = rpc.payload[12:20]
        iid_map: dict[bytes, int] = combat_st.__dict__.setdefault("bank_iid_to_row", {})
        target_row_id = iid_map.get(req_iid)
        rows = load_bank_items(char_iid, tab_group=tab_group)
        match = None
        if target_row_id is not None:
            match = next((r for r in rows if r["id"] == target_row_id), None)
        if match is None:
            match = next((r for r in rows if bank_row_iid(r["id"]) == req_iid), None)
        # Fallback: search all bank tabs (including Shared Bank) if not found in the hinted tab
        if match is None:
            all_rows = load_bank_items(char_iid, tab_group=None)
            if target_row_id is not None:
                match = next((r for r in all_rows if r["id"] == target_row_id), None)
            if match is None:
                match = next((r for r in all_rows if bank_row_iid(r["id"]) == req_iid), None)
            if match is not None:
                tab_group = int(match.get("tab_group", tab_group))
                rows = load_bank_items(char_iid, tab_group=tab_group)
        if match is not None:
            delivery = withdraw_bank_item(session, combat_st, match, tab_group=tab_group)
            if delivery:
                for iid, row_id in list(iid_map.items()):
                    if row_id == match["id"]:
                        iid_map.pop(iid)
                subs.extend(delivery)
                rows = load_bank_items(char_iid, tab_group=tab_group)
                message = f"[Kundarak Bank] Withdrew {match['name']} to your backpack."
            else:
                message = "[Kundarak Bank] Could not withdraw the item. It is still in your vault."
            subs.append(build_server_chat_sub_object(
                combat_st.next_chat_seq(), combat_st.next_msg_seq(), message,
            ))
        subs.append(build_bank_items_updated_sub(combat_st, rows, tab_group=tab_group))
    else:
        rows = load_bank_items(char_iid, tab_group=last_tab)
        subs.append(build_bank_items_updated_sub(combat_st, rows, tab_group=last_tab))

    out = list(extra_packets)
    if subs:
        out.append(pack_combat_sub_objects(session, subs))
    return out

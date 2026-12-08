"""Deliver Offline DDO Store purchases into the character's backpack as real items.

The live server creates an inventory item with one `04 00 02 00 <seq> <iid> 80 83` object (the item's
weenie DID plus its owner/binding properties), then puts it in a backpack slot (`Container_Slot`
0x07C7 = 0x80000000 | slot) and flags it as new (0x10004A25 = 1, the glow on new items).
`data/store_item_template.json` is that creation for a potion the recording character looted, with the
character, its guild and the chest removed; here it is filled in with the purchased item's DID.
"""

from __future__ import annotations

import json
import struct
from pathlib import Path
from typing import Callable, Optional

from .action_script import _last_time_double

TEMPLATE_PATH = Path(__file__).resolve().parent.parent / "data" / "store_item_template.json"

PROP_CONTAINER_SLOT = 0x000007C7
PROP_NEW_ITEM = 0x10004A25
SLOT_BACKPACK = 0x80000000
STORE_SLOT_FIRST = 30   # clear of the starting gear the recorded inventory uses
STORE_SLOT_LAST = 79

_TEMPLATE: Optional[bytes] = None
_SOURCE_DID: bytes = b""


def _template() -> Optional[bytes]:
    global _TEMPLATE, _SOURCE_DID
    if _TEMPLATE is None:
        try:
            data = json.loads(TEMPLATE_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        _TEMPLATE = bytes.fromhex(data["item_create"])
        _SOURCE_DID = struct.pack("<I", int(data["source_did"], 16))
    return _TEMPLATE


def store_item_iid(n: int) -> bytes:
    """Instance ids for delivered items: their own range, in the live item id format (`.. 04 00 2a 03`)."""
    return struct.pack("<I", 0xB1F00000 + (n & 0xFFFFF)) + b"\x04\x00\x2a\x03"


def build_item_create_body(item_did: int, item_iid: bytes, owner_iid: bytes, game_time: float) -> Optional[bytes]:
    t = _template()
    if t is None:
        return None
    zero = b"\x00" * 8
    filled = t.replace(_SOURCE_DID, struct.pack("<I", item_did), 1)
    filled = filled.replace(b"\x5e\xed" + zero, b"\x5e\xed" + owner_iid[:8])  # owner (bound to)
    filled = filled.replace(b"\x53\x37" + zero, b"\x53\x37" + owner_iid[:8])  # came from: the chest live
    filled = filled.replace(b"\x03\x9b" + zero, b"\x03\x9b" + item_iid[:8])  # created-item script
    b = bytearray(filled)
    k = _last_time_double(bytes(b))
    if k >= 0:
        struct.pack_into("<d", b, k, game_time)
    return bytes(b)


def _compact_len(prefix: bytes, n: int, *, is_2byte_op: bool = False) -> bytes:
    if n < 0x80:
        return prefix + (struct.pack("<H", n) if is_2byte_op else bytes([n]))
    hdr = prefix + bytes([0x80 | ((n >> 8) & 0x7F), n & 0xFF])
    return hdr + (b"\x00" if len(hdr) & 1 else b"")


def item_sub_object(seq: int, item_iid: bytes, op: bytes, body: bytes, *, channel: int = 2) -> bytes:
    prefix = b"\x04\x00" + bytes([channel & 0xFF, 0]) + struct.pack("<H", seq & 0xFFFF) + item_iid[:8] + op
    return _compact_len(prefix, len(body), is_2byte_op=(len(op) >= 2 and op[0] >= 0x80)) + body


def build_store_delivery(
    cs,
    item_did: int,
    owner_iid: bytes,
    game_time: float,
    effect: Optional[tuple[str, int, str]] = None,
    *,
    item_name: str = "",
    price: int = 0,
    slot_id: Optional[int] = None,
    commit_item: Optional[Callable[[dict], bool]] = None,
) -> list[bytes]:
    """Sub-objects that put a new `item_did` in `cs`'s backpack (cs: LiveZoneCombatState).

    `effect` = (effect, value, name) for items that do something when used from the inventory (tomes).
    When supplied, `commit_item` must accept the prepared item before inventory or packets change.
    """
    from .wire_properties import encode_prop_id

    n = getattr(cs, "store_items_delivered", 0)
    iid = store_item_iid(n)
    while commit_item is not None and iid in cs.registered_items:
        n += 1
        iid = store_item_iid(n)
    body = build_item_create_body(item_did, iid, owner_iid, game_time)
    if body is None:
        return []
    slots_map = getattr(cs, "backpack_slots", {})
    span = STORE_SLOT_LAST - STORE_SLOT_FIRST + 1
    full_slot: Optional[int] = None
    if slot_id is not None and (int(slot_id) & SLOT_BACKPACK):
        cand_slot = int(slot_id)
        if cand_slot not in slots_map or slots_map[cand_slot] == iid[:8]:
            full_slot = cand_slot
    if full_slot is None:
        base_off = n % span
        for k in range(span):
            cand = SLOT_BACKPACK | (STORE_SLOT_FIRST + ((base_off + k) % span))
            if cand not in slots_map:
                full_slot = cand
                break
    if full_slot is None:
        if commit_item is not None:
            # A bank withdrawal must fit without displacing an existing backpack item.
            return []
        if hasattr(cs, "_alloc_backpack_slot"):
            full_slot = cs._alloc_backpack_slot(iid)
        else:
            full_slot = SLOT_BACKPACK | (STORE_SLOT_FIRST + (n % span))
    display_name = item_name or (effect[2] if effect is not None else "")
    if commit_item is not None:
        if not commit_item({
            "item_iid": iid,
            "item_did": item_did,
            "name": display_name,
            "slot_id": full_slot,
            "price": price,
            "equipped_slot": "",
        }):
            return []
    cs.store_items_delivered = n + 1
    if hasattr(cs, "register_item"):
        cs.register_item(iid, item_did, display_name, slot_id=full_slot, price=price)
    else:
        cs.registered_items[iid] = (item_did, display_name)
    if hasattr(cs, "entity_channels"):
        cs.entity_channels[iid[:8]] = 2
    if effect is not None:
        if not hasattr(cs, "item_effects"):
            cs.item_effects = {}
        cs.item_effects[iid] = effect
    subs = [item_sub_object(cs.next_entity_seq(iid), iid, b"\x80\x83", body)]
    for prop, val in ((PROP_CONTAINER_SLOT, struct.pack("<I", full_slot)), (PROP_NEW_ITEM, b"\x01")):
        subs.append(item_sub_object(cs.next_entity_seq(iid), iid, b"\x5f", b"\x00" + encode_prop_id(prop) + val))
    return subs


def remove_item_sub_object(cs, item_iid: bytes) -> bytes:
    """Build the live `04 04 <ch> 00 <seq> <iid> 6c 01 00` inventory removal sub-object."""
    ch = cs.entity_channel_for(item_iid[:8]) if hasattr(cs, "entity_channel_for") else 2
    return (
        bytes([0x04, 0x04, ch & 0xFF, 0x00])
        + struct.pack("<H", cs.next_entity_seq(item_iid[:8]) & 0xFFFF)
        + item_iid[:8]
        + b"\x6c\x01\x00"
    )


def use_store_item(cs, item_iid: bytes) -> Optional[tuple[tuple[str, int, str], list[bytes]]]:
    """Use a delivered consumable: returns its (effect, value, name) and the sub-objects removing it."""
    effects = getattr(cs, "item_effects", {})
    effect = effects.pop(item_iid[:8], None)
    if effect is None:
        return None
    key = item_iid[:8]
    cs.registered_items.pop(key, None)
    if hasattr(cs, "item_prices"):
        cs.item_prices.pop(key, None)
    if hasattr(cs, "backpack_slots"):
        for slot, siid in list(cs.backpack_slots.items()):
            if siid == key:
                cs.backpack_slots.pop(slot, None)
    # live: `04 04 <channel> <seq> <iid> 6c 01 00` removes an object; items use channel 2
    return effect, [remove_item_sub_object(cs, key)]

"""Vendors from the game data: what an NPC sells, at what price, and what it buys back.

A vendor NPC's template (agent, script package 1177) carries:

- `Creation_Array`: its stock, entries `{Creation_Entity: item template, Creation_Quantity: n,
  Creation_Slot: 0x08000000, Creation_IsWorldPlacement: false}`;
- `Shop_Array`: shop tables (templates) with the prices: `Shop_Sell_Modifier` (what the vendor
  charges, times the item's `Item_Value`), `Shop_Buy_Modifier` (what it pays for your items),
  `Shop_Buy_MinValue` / `Shop_Buy_MaxValue`, `Shop_Buy_Categories` (item categories it takes),
  `Shop_Repair_Modifier` / `Shop_Repair_Categories`, and `Shop_Filter` (the items it lists);
- `Shop_Icon`, `Inventory_MaxShopSlots` (bankers).

Korthos's general vendor, for example, sells 50 Thieves' Tools (value 50, sell modifier 1.2: 60 gp)
and buys back at 0.1 of value.

The in-game shop window's messages aren't known yet (no recording of a purchase), so the server
offers the stock through chat commands (`!shop`, `!buy`) and delivers bought items like store items.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

Props = Optional[dict[str, Any]]


def _did(v: Any) -> int:
    if isinstance(v, int):
        return v
    try:
        return int(str(v), 16)
    except (TypeError, ValueError):
        return 0


def clean_name(v: Any, resolve: Optional[Callable[[Any], str]] = None) -> str:
    text = v.get("text", "") if isinstance(v, dict) else (v if isinstance(v, str) else "")
    if not text and resolve is not None and isinstance(v, dict):
        text = resolve(v)
    return re.sub(r"\[[^\]]*\]", "", text or "").strip()


@dataclass
class StockItem:
    template: int
    name: str
    quantity: int
    value: int
    price: int


@dataclass
class Vendor:
    template: int
    name: str
    stock: list[StockItem] = field(default_factory=list)
    sell_modifier: float = 1.0
    buy_modifier: float = 0.1
    buy_min: int = 0
    buy_max: int = 0
    repair_modifier: float = 0.0
    buy_categories: list[int] = field(default_factory=list)

    def buy_back_price(self, item_value: int) -> int:
        if item_value < self.buy_min or (self.buy_max and item_value > self.buy_max):
            return 0
        return int(math.floor(item_value * self.buy_modifier))

    def find(self, query: str) -> Optional[StockItem]:
        q = query.strip().lower()
        if q.isdigit() and 1 <= int(q) <= len(self.stock):
            return self.stock[int(q) - 1]
        for item in self.stock:
            if item.name.lower() == q:
                return item
        return next((item for item in self.stock if q and q in item.name.lower()), None)


def vendor_from_props(
    template: int, props: Props, lookup: Callable[[int], Props], resolve: Optional[Callable[[Any], str]] = None
) -> Optional[Vendor]:
    """A vendor built from `props` (its template's properties); `lookup(did)` reads other templates."""
    if not props or not props.get("Creation_Array") or not props.get("Shop_Array"):
        return None
    shop: dict[str, Any] = {}
    for table in props.get("Shop_Array") or []:
        t = lookup(_did(table)) or {}
        if "Shop_Sell_Modifier" in t:
            shop = t
            break
    sell = float(shop.get("Shop_Sell_Modifier", 1.0) or 1.0)
    vendor = Vendor(
        template=template,
        name=clean_name(props.get("Name"), resolve),
        sell_modifier=sell,
        buy_modifier=float(shop.get("Shop_Buy_Modifier", 0.1) or 0.0),
        buy_min=int(shop.get("Shop_Buy_MinValue", 0) or 0),
        buy_max=int(shop.get("Shop_Buy_MaxValue", 0) or 0),
        repair_modifier=float(shop.get("Shop_Repair_Modifier", 0.0) or 0.0),
        buy_categories=list(shop.get("Shop_Buy_Categories") or []),
    )
    for entry in props.get("Creation_Array") or []:
        if not isinstance(entry, dict) or entry.get("Creation_IsWorldPlacement"):
            continue
        did = _did(entry.get("Creation_Entity"))
        item = lookup(did) or {}
        value = int(item.get("Item_Value", 0) or 0)
        vendor.stock.append(
            StockItem(
                template=did,
                name=clean_name(item.get("Name"), resolve) or f"item 0x{did:08X}",
                quantity=int(entry.get("Creation_Quantity", 1) or 1),
                value=value,
                price=max(1, int(math.ceil(value * sell))) if value else 0,
            )
        )
    return vendor


def vendor_for(template: int) -> Optional[Vendor]:
    """The vendor whose NPC template is `template`, read from the player's game files."""
    from . import templates

    return vendor_from_props(
        template, templates.template_properties(template), templates.template_properties, templates.resolve_string
    )


def stock_lines(vendor: Vendor, limit: int = 15) -> list[str]:
    lines = [f"[Shop] {vendor.name or 'Vendor'} sells ({len(vendor.stock)} items; say !buy <number or name>):"]
    for k, item in enumerate(vendor.stock[:limit], 1):
        lines.append(f"  {k}. {item.name} - {item.price} gp" + (f" ({item.quantity} in stock)" if item.quantity > 1 else ""))
    if len(vendor.stock) > limit:
        lines.append(f"  ... and {len(vendor.stock) - limit} more")
    return lines

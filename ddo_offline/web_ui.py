"""Local Web Dashboard & Playable 1-to-1 Offline DDO Sandbox API + UI.

Mounted directly on LocalGLSServer (`http://127.0.0.1:8080/ui` and `/api/*`)
with zero external Python or frontend dependencies.
"""

from __future__ import annotations

import json
import sqlite3
import urllib.parse
from http import HTTPStatus
from pathlib import Path
from typing import Any, Callable, Optional

from .character_service import ABILITIES, CharacterService
from .combat_engine import KORTHOS_ENCOUNTERS, simulate_full_encounter
from .dat_icons import STORE_ITEM_ICON_DIDS, DatIconProvider
from .rules_db import OfflineRulesDB

OFFLINE_STORE_CATALOG: list[dict[str, object]] = [
    {
        "id": "supreme_tome_8",
        "item_did": 0x7002FECE,  # Tome of Supreme Ability (+8): one book, +8 to every ability when used
        "name": "+8 Tome of Supreme Ability",
        "category": "Character",
        "special": True,
        "sale": True,
        "featured": True,
        "limited": True,
        "art": "tome_red",
        "price_dp": 0,
        "orig_dp": 5995,
        "effect": "supreme_tome",
        "value": 8,
        "description": "One book that raises STR, DEX, CON, INT, WIS and CHA by +8 when you use it from your inventory.",
    },
    {
        "id": "tome_cha_8",
        "item_did": 0x7002FED2,  # real item delivered to the backpack
        "name": "+8 Tome of Charisma",
        "category": "Character",
        "special": True,
        "sale": True,
        "featured": False,
        "limited": False,
        "art": "tome_red",
        "price_dp": 0,
        "orig_dp": 2045,
        "effect": "tome_cha",
        "value": 8,
        "description": "Permanently increases your character's Charisma by +8 when you use it from your inventory.",
    },
    {
        "id": "tome_con_8",
        "item_did": 0x7002FED0,  # real item delivered to the backpack
        "name": "+8 Tome of Constitution",
        "category": "Character",
        "special": True,
        "sale": True,
        "featured": False,
        "limited": False,
        "art": "tome_green",
        "price_dp": 0,
        "orig_dp": 2045,
        "effect": "tome_con",
        "value": 8,
        "description": "Permanently increases your character's Constitution by +8 when you use it from your inventory.",
    },
    {
        "id": "tome_str_8",
        "item_did": 0x7002FECF,  # real item delivered to the backpack
        "name": "+8 Tome of Strength",
        "category": "Character",
        "special": True,
        "sale": True,
        "featured": False,
        "limited": False,
        "art": "tome_red",
        "price_dp": 0,
        "orig_dp": 2045,
        "effect": "tome_str",
        "value": 8,
        "description": "Permanently increases your character's Strength by +8 when you use it from your inventory.",
    },
    {
        "id": "tome_dex_8",
        "item_did": 0x7002FED6,  # real item delivered to the backpack
        "name": "+8 Tome of Dexterity",
        "category": "Character",
        "special": True,
        "sale": True,
        "featured": False,
        "limited": False,
        "art": "tome_green",
        "price_dp": 0,
        "orig_dp": 2045,
        "effect": "tome_dex",
        "value": 8,
        "description": "Permanently increases your character's Dexterity by +8 when you use it from your inventory.",
    },
    {
        "id": "tome_int_8",
        "item_did": 0x7002FED1,  # real item delivered to the backpack
        "name": "+8 Tome of Intelligence",
        "category": "Character",
        "special": True,
        "sale": True,
        "featured": False,
        "limited": False,
        "art": "tome_blue",
        "price_dp": 0,
        "orig_dp": 2045,
        "effect": "tome_int",
        "value": 8,
        "description": "Permanently increases your character's Intelligence by +8 when you use it from your inventory.",
    },
    {
        "id": "tome_wis_8",
        "item_did": 0x7002FED9,  # real item delivered to the backpack
        "name": "+8 Tome of Wisdom",
        "category": "Character",
        "special": True,
        "sale": True,
        "featured": False,
        "limited": False,
        "art": "tome_purple",
        "price_dp": 0,
        "orig_dp": 2045,
        "effect": "tome_wis",
        "value": 8,
        "description": "Permanently increases your character's Wisdom by +8 when you use it from your inventory.",
    },
    {
        "id": "astral_coffer",
        "name": "Superior Astral Traveler's Coffer",
        "category": "Limited Time Release",
        "special": True,
        "sale": True,
        "featured": True,
        "limited": True,
        "art": "coffer",
        "price_dp": 0,
        "orig_dp": 7995,
        "effect": "gold",
        "value": 25000,
        "description": "Grants 25,000 gold pieces and exclusive offline Patron Coffer rewards.",
    },
    {
        "id": "ottos_heroic_box",
        "name": "Otto's Irresistible Heroic Box",
        "category": "Limited Time Release",
        "special": True,
        "sale": True,
        "featured": True,
        "limited": True,
        "art": "coffer",
        "price_dp": 0,
        "orig_dp": 4995,
        "effect": "xp",
        "value": 10000,
        "description": "Contains an Irresistible Stone of Experience granting +10,000 XP immediately.",
    },
    {
        "id": "sovereign_xp_elixir",
        "name": "Sovereign II Experience Elixir",
        "category": "Xp & Loot Boosts",
        "special": True,
        "sale": True,
        "featured": True,
        "limited": False,
        "art": "elixir_gold",
        "price_dp": 0,
        "orig_dp": 1495,
        "effect": "xp",
        "value": 2500,
        "description": "Instantly grants +2,500 Experience Points and triggers level-ups live in-game.",
    },
    {
        "id": "greater_xp_elixir",
        "item_did": 0x7000C28D,  # real item delivered to the backpack
        "name": "Greater Experience Elixir",
        "category": "Xp & Loot Boosts",
        "special": False,
        "sale": True,
        "featured": False,
        "limited": False,
        "art": "elixir_gold",
        "price_dp": 0,
        "orig_dp": 695,
        "effect": "xp",
        "value": 1000,
        "description": "Instantly grants +1,000 Experience Points to your active character.",
    },
    {
        "id": "rest_eladrin",
        "item_did": 0x7000CD4A,  # real item delivered to the backpack
        "name": "Rest of the Eladrin",
        "category": "Healing & Magic",
        "special": False,
        "sale": True,
        "featured": True,
        "limited": False,
        "art": "magic",
        "price_dp": 0,
        "orig_dp": 350,
        "effect": "rest",
        "value": 100,
        "description": "Instantly restores 100% Hit Points and Spell Points as if resting at a Shrine.",
    },
    {
        "id": "major_mnemonic",
        "item_did": 0x70003E8E,  # real item delivered to the backpack
        "name": "Major Mnemonic Enhancer (x5)",
        "category": "Healing & Magic",
        "special": False,
        "sale": True,
        "featured": False,
        "limited": False,
        "art": "magic",
        "price_dp": 0,
        "orig_dp": 295,
        "effect": "rest",
        "value": 100,
        "description": "Restores your Spell Points and Hit Points to maximum immediately.",
    },
    {
        "id": "tp_harbor",
        "name": "Stormreach Harbor Charter",
        "category": "Travel & Teleports",
        "special": False,
        "sale": False,
        "featured": True,
        "limited": False,
        "art": "compass",
        "price_dp": 0,
        "orig_dp": 250,
        "effect": "tp_the_harbor",
        "value": 1,
        "description": "Immediately teleports your active character via live Zone Handoff to The Harbor.",
    },
    {
        "id": "tp_marketplace",
        "name": "Bracelet of Friends: Marketplace",
        "category": "Travel & Teleports",
        "special": False,
        "sale": False,
        "featured": False,
        "limited": False,
        "art": "compass",
        "price_dp": 0,
        "orig_dp": 250,
        "effect": "tp_the_marketplace",
        "value": 1,
        "description": "Immediately teleports your character to Stormreach's Marketplace hub.",
    },
    {
        "id": "tp_korthos",
        "name": "Korthos Passage Charter",
        "category": "Travel & Teleports",
        "special": False,
        "sale": False,
        "featured": False,
        "limited": False,
        "art": "compass",
        "price_dp": 0,
        "orig_dp": 250,
        "effect": "tp_korthos_village",
        "value": 1,
        "description": "Immediately teleports your character to Korthos Village.",
    },
    {
        "id": "tp_hall_of_heroes",
        "name": "Hall of Heroes Passport",
        "category": "Travel & Teleports",
        "special": False,
        "sale": True,
        "featured": False,
        "limited": False,
        "art": "compass",
        "price_dp": 0,
        "orig_dp": 495,
        "effect": "tp_hall_of_heroes_eberron",
        "value": 1,
        "description": "Immediately teleports your character to the Hall of Heroes (Eberron).",
    },
    {
        "id": "tp_jorasco",
        "name": "House Jorasco Enclave Pass",
        "category": "Travel & Teleports",
        "special": False,
        "sale": False,
        "featured": False,
        "limited": False,
        "art": "compass",
        "price_dp": 0,
        "orig_dp": 250,
        "effect": "tp_house_jorasco_enclave",
        "value": 1,
        "description": "Immediately teleports your character to House Jorasco Enclave.",
    },
    {
        "id": "tp_cannith",
        "name": "House Cannith Enclave Pass",
        "category": "Travel & Teleports",
        "special": False,
        "sale": False,
        "featured": False,
        "limited": False,
        "art": "compass",
        "price_dp": 0,
        "orig_dp": 250,
        "effect": "tp_house_cannith_enclave",
        "value": 1,
        "description": "Immediately teleports your character to House Cannith Enclave.",
    },
    {
        "id": "tp_grotto",
        "name": "Grotto Dungeon Portal Stone",
        "category": "Travel & Teleports",
        "special": False,
        "sale": False,
        "featured": False,
        "limited": False,
        "art": "compass",
        "price_dp": 0,
        "orig_dp": 250,
        "effect": "tp_the_grotto_dungeon",
        "value": 1,
        "description": "Immediately teleports your character inside The Grotto starter dungeon.",
    },
    {
        "id": "true_heart_wood",
        "item_did": 0x7000D8D2,  # real item delivered to the backpack
        "name": "True Druidic Heart of Wood",
        "category": "Character",
        "special": False,
        "sale": True,
        "featured": False,
        "limited": False,
        "art": "heart",
        "price_dp": 0,
        "orig_dp": 1295,
        "effect": "item",
        "value": 1,
        "description": "Grants a Heroic True Reincarnation Heart of Wood in your offline vault.",
    },
    {
        "id": "lesser_heart_20",
        "item_did": 0x7000D8D6,  # real item delivered to the backpack
        "name": "Lesser Heart of Wood +20",
        "category": "Character",
        "special": False,
        "sale": False,
        "featured": False,
        "limited": False,
        "art": "heart",
        "price_dp": 0,
        "orig_dp": 3295,
        "effect": "item",
        "value": 1,
        "description": "Grants a +20 Lesser Reincarnation Heart of Wood in your offline vault.",
    },
    {
        "id": "bag_ingredients",
        "item_did": 0x70013E98,  # real item delivered to the backpack
        "name": "Colossal Ingredients Bag",
        "category": "Account",
        "special": False,
        "sale": True,
        "featured": False,
        "limited": False,
        "art": "bag",
        "price_dp": 0,
        "orig_dp": 2495,
        "effect": "item",
        "value": 1,
        "description": "Records a 250-slot Colossal Ingredients Bag to your offline vault.",
    },
    {
        "id": "shared_bank_upgrade",
        "name": "Shared Bank: +20 Slots",
        "category": "Account",
        "special": False,
        "sale": True,
        "featured": False,
        "limited": False,
        "art": "bag",
        "price_dp": 0,
        "orig_dp": 995,
        "effect": "item",
        "value": 1,
        "description": "Expands your offline Shared Bank storage capacity.",
    },
    {
        "id": "gold_chest_10k",
        "name": "Vault of Kundarak Gold Pouch",
        "category": "Xp & Loot Boosts",
        "special": False,
        "sale": False,
        "featured": False,
        "limited": False,
        "art": "coffer",
        "price_dp": 0,
        "orig_dp": 995,
        "effect": "gold",
        "value": 10000,
        "description": "Delivers 10,000 gold pieces directly to your active offline character.",
    },
    {
        "id": "account_all_unlocked",
        "name": "VIP + All 507 Unlocks (Owned)",
        "category": "Account",
        "special": False,
        "sale": False,
        "featured": True,
        "limited": False,
        "art": "gem",
        "price_dp": 0,
        "orig_dp": 0,
        "effect": "item",
        "value": 1,
        "description": "All 15 Classes, 10 Archetypes, Iconics, 32-Pt Builds, 50 Slots, VIP & Expansions are permanently unlocked!",
    },
]


def _ensure_store_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS offline_store_purchases (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            item_id TEXT NOT NULL,
            item_name TEXT NOT NULL,
            category TEXT NOT NULL DEFAULT '',
            price_dp INTEGER NOT NULL DEFAULT 0,
            purchased_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )


class OfflineWebRouter:
    """Routes `/ui` and `/api/*` requests against SQLite and live UDP server state."""

    def __init__(
        self,
        db_path: Path,
        world_name: str,
        session_provider: Optional[Callable[[], list[dict[str, object]]]] = None,
        teleport_handler: Optional[Callable[[str], dict[str, object]]] = None,
        store_grant_handler: Optional[Callable[[dict[str, object]], dict[str, object]]] = None,
        ddo_install_dir: Optional[Path] = None,
        panel_account: str = "DDO_OFFLINE_SUB",
        udp_handler: Optional[object] = None,
    ) -> None:
        self.db_path = db_path
        # The account the PANEL edits: the player at this PC (their `-a` subscription name).
        self.panel_account = panel_account
        self.world_name = world_name
        self.session_provider = session_provider
        self.teleport_handler = teleport_handler
        self.store_grant_handler = store_grant_handler
        self.udp_handler = udp_handler
        self.icon_provider = DatIconProvider(ddo_install_dir=ddo_install_dir)
        self.ddo_install_dir = ddo_install_dir

    def handle_get(self, raw_path: str) -> Optional[tuple[int, str, str | bytes]]:
        parsed = urllib.parse.urlsplit(raw_path)
        path = parsed.path.rstrip("/") or "/"
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/store" or path.startswith("/store/"):
            return HTTPStatus.OK, "text/html; charset=utf-8", OFFLINE_STORE_HTML

        if path in ("/", "/ui"):
            return HTTPStatus.OK, "text/html; charset=utf-8", DASHBOARD_HTML

        if path == "/ui/research":
            from .research_page import RESEARCH_HTML

            return HTTPStatus.OK, "text/html; charset=utf-8", RESEARCH_HTML

        if path == "/panel":
            from .panel import PANEL_HTML

            return HTTPStatus.OK, "text/html; charset=utf-8", PANEL_HTML

        if path.startswith("/api/panel"):
            from .panel import handle_panel_api

            return handle_panel_api("GET", path, {}, self.panel_account, self.db_path, self.ddo_install_dir)

        if path.startswith("/panel/theme/"):
            from .panel import theme_asset

            asset = theme_asset(self.ddo_install_dir, path.rsplit("/", 1)[-1])
            if asset is None:
                return HTTPStatus.NOT_FOUND, "text/plain; charset=utf-8", "Not found"
            return HTTPStatus.OK, asset[0], asset[1]

        if path.startswith("/api/store/icon/"):
            slug = path.rsplit("/", 1)[-1]
            if slug.lower().endswith(".png"):
                slug = slug[:-4]
            try:
                did = int(slug, 16)
            except ValueError:
                return HTTPStatus.NOT_FOUND, "text/plain; charset=utf-8", "Invalid icon ID"
            png = self.icon_provider.get_icon_png(did)
            if png is None:
                return HTTPStatus.NOT_FOUND, "text/plain; charset=utf-8", "Icon not found"
            return HTTPStatus.OK, "image/png", png

        if not path.startswith("/api/"):
            return None

        try:
            with OfflineRulesDB(self.db_path) as db:
                svc = CharacterService(db)

                if path == "/api/status":
                    payload = {
                        "world_name": self.world_name,
                        "sessions": self.session_provider() if self.session_provider else [],
                        "stats": {
                            "entities": db.category_counts(),
                            "entities_total": sum(db.category_counts().values()),
                            "ddo_properties": db.property_count(),
                            "ddo_enums": db.enum_count(),
                            "localized_strings": db.string_count(),
                            "characters": len(db.list_characters()),
                        },
                    }
                    return HTTPStatus.OK, "application/json", json.dumps(payload)

                if path == "/api/store/catalog":
                    q = (qs.get("q") or [""])[0].strip().lower()
                    cat = (qs.get("category") or [""])[0].strip()
                    items = []
                    for base_it in OFFLINE_STORE_CATALOG:
                        row_it = dict(base_it)
                        ico_did = STORE_ITEM_ICON_DIDS.get(str(row_it["id"]))
                        if ico_did:
                            row_it["icon_did"] = f"{ico_did:08x}"
                        items.append(row_it)
                    counts = {
                        "Specials": sum(1 for i in items if i.get("special")),
                        "Sales": sum(1 for i in items if i.get("sale")),
                        "Featured Items": sum(1 for i in items if i.get("featured")),
                        "Limited Time Release": sum(1 for i in items if i.get("limited") or i.get("category") == "Limited Time Release"),
                        "Account": sum(1 for i in items if i.get("category") == "Account"),
                        "Character": sum(1 for i in items if i.get("category") == "Character"),
                        "Xp & Loot Boosts": sum(1 for i in items if i.get("category") == "Xp & Loot Boosts"),
                        "Healing & Magic": sum(1 for i in items if i.get("category") == "Healing & Magic"),
                        "Travel & Teleports": sum(1 for i in items if i.get("category") == "Travel & Teleports"),
                    }
                    if cat and cat != "All":
                        if cat == "Specials":
                            items = [i for i in items if i.get("special")]
                        elif cat == "Sales":
                            items = [i for i in items if i.get("sale")]
                        elif cat in ("Featured", "Featured Items"):
                            items = [i for i in items if i.get("featured")]
                        elif cat == "Limited Time Release":
                            items = [i for i in items if i.get("limited") or i.get("category") == "Limited Time Release"]
                        else:
                            items = [i for i in items if i.get("category") == cat]
                    if q:
                        items = [
                            i for i in items
                            if q in str(i["name"]).lower() or q in str(i["description"]).lower()
                        ]
                        for ent in db.search_entities(q, category="item", limit=24):
                            ent_icon = None
                            if ent.get("dat_did"):
                                ent_icon = self.icon_provider.resolve_entity_icon_did(int(ent["dat_did"]))
                            items.append(
                                {
                                    "id": f"dat_item_{ent['id']}",
                                    "name": ent["name"],
                                    "category": "Game Items",
                                    "special": False,
                                    "sale": False,
                                    "featured": False,
                                    "art": "gem",
                                    "icon_did": f"{ent_icon:08x}" if ent_icon else "",
                                    "item_did": int(ent.get("dat_did") or 0),
                                    "price_dp": 0,
                                    "orig_dp": 195,
                                    "effect": "item",
                                    "value": 1,
                                    "description": (ent.get("description") or "Real DDO item from local game database.")[:180],
                                }
                            )
                    return HTTPStatus.OK, "application/json", json.dumps(
                        {
                            "points_balance": 999999,
                            "vip_active": True,
                            "all_content_unlocked": True,
                            "counts": counts,
                            "items": items,
                        }
                    )

                if path == "/api/store/history":
                    conn = sqlite3.connect(str(self.db_path))
                    try:
                        _ensure_store_table(conn)
                        rows = conn.execute(
                            "SELECT id, item_id, item_name, category, price_dp, purchased_at "
                            "FROM offline_store_purchases ORDER BY id DESC LIMIT 40"
                        ).fetchall()
                        hist = [
                            {
                                "id": r[0],
                                "item_id": r[1],
                                "item_name": r[2],
                                "category": r[3],
                                "price_dp": r[4],
                                "purchased_at": r[5],
                            }
                            for r in rows
                        ]
                    finally:
                        conn.close()
                    return HTTPStatus.OK, "application/json", json.dumps(hist)

                if path == "/api/update/status":
                    from .updater import check_for_updates

                    chk = check_for_updates()
                    return HTTPStatus.OK, "application/json", json.dumps(chk.to_dict())

                if path == "/api/zones":
                    from .zone_importer import list_imported_zones

                    zones = [
                        {
                            "slug": z.slug,
                            "name": z.name,
                            "packet_count": z.packet_count,
                            "spawn_count": z.spawn_count,
                            "spawn_x": round(z.spawn_x, 1),
                            "spawn_y": round(z.spawn_y, 1),
                            "spawn_z": round(z.spawn_z, 1),
                        }
                        for z in list_imported_zones(self.db_path)
                    ]
                    return HTTPStatus.OK, "application/json", json.dumps(zones)

                if path == "/api/races":
                    return HTTPStatus.OK, "application/json", json.dumps(svc.list_races())

                if path == "/api/classes":
                    return HTTPStatus.OK, "application/json", json.dumps(svc.list_classes())

                if path == "/api/live/action":
                    act = str(data.get("action") or "").strip().lower()
                    sid = data.get("session_id")
                    target_sess = None
                    if self.udp_handler is not None:
                        for s in self.udp_handler.sessions_by_id.values():
                            if getattr(s, "combat_state", None) is None:
                                continue
                            if sid is None or s.session_id == int(sid):
                                target_sess = s
                                break
                    if target_sess is None:
                        return HTTPStatus.NOT_FOUND, "application/json", json.dumps({"error": "No active live UDP character session found."})
                    cs = target_sess.combat_state
                    ok, msg = False, f"Unknown action: {act}"
                    if act == "train_reaper":
                        ok, msg, _ = cs.train_reaper_node(target_sess, str(data.get("node") or ""))
                    elif act == "reset_reaper":
                        cs.reset_reaper_trees(target_sess)
                        ok, msg = True, "Reset all Reaper trees."
                    elif act == "train_enh":
                        ok, msg, _ = cs.train_enhancement_node(target_sess, str(data.get("tree") or ""), str(data.get("node") or ""))
                    elif act == "train_feat":
                        ok, msg, _ = cs.train_feat_validated(target_sess, str(data.get("feat") or ""))
                    elif act == "toggle_stance":
                        ok, msg, _ = cs.toggle_stance(target_sess, str(data.get("stance") or ""))
                    elif act == "slot_augment":
                        ok, msg, _ = cs.slot_augment(target_sess, str(data.get("slot") or "weapon1"), str(data.get("augment") or ""))
                    elif act == "slot_filigree":
                        ok, msg, _ = cs.slot_filigree(target_sess, str(data.get("filigree") or ""), rare=bool(data.get("rare")))
                    elif act == "craft_item":
                        ok, msg, _ = cs.craft_cannith_gear(
                            target_sess,
                            str(data.get("slot") or "ring1"),
                            int(data.get("ml") or 1),
                            str(data.get("prefix") or "strength"),
                            str(data.get("suffix") or ""),
                            str(data.get("extra") or ""),
                        )
                    elif act == "levelup":
                        ok = cs.check_level_ups(target_class=data.get("class_name") or None)
                        msg = cs.level_up_summary()
                    elif act == "reincarnate":
                        ok, msg, _ = cs.perform_reincarnation(target_sess, kind=str(data.get("kind") or "heroic"))
                    elif act == "summon_hireling":
                        from .hireling import summon_hireling

                        h = summon_hireling(str(data.get("query") or "healer"))
                        cs.active_hireling = h
                        ok, msg = True, f"Summoned {h.name} (Lv{h.level} {h.class_name})."
                    elif act == "prepare_spell":
                        ok, msg, _ = cs.prepare_spell(
                            target_sess,
                            str(data.get("spell") or ""),
                            class_name=data.get("class_name") or None,
                            force=bool(data.get("force")),
                        )
                    elif act == "unprepare_spell":
                        ok, msg, _ = cs.unprepare_spell(
                            target_sess,
                            str(data.get("spell") or ""),
                            class_name=data.get("class_name") or None,
                            force=bool(data.get("force")),
                        )
                    elif act == "scribe_scroll":
                        ok, msg, _ = cs.scribe_scroll(
                            target_sess,
                            str(data.get("spell") or ""),
                            class_name=data.get("class_name") or None,
                        )
                    elif act == "set_difficulty":
                        from .live_rules import parse_difficulty

                        d = parse_difficulty(str(data.get("difficulty") or "normal"))
                        cs.difficulty = d.key
                        ok, msg = True, f"Difficulty set to {d.label}."
                    if ok and hasattr(self.udp_handler, "_persist_character_meta"):
                        self.udp_handler._persist_character_meta(target_sess, cs)
                    return HTTPStatus.OK, "application/json", json.dumps({"ok": ok, "message": msg, "sheet": cs.character_sheet_dict()})

                if path == "/api/characters":
                    sheets = [s.to_dict() for s in svc.list_character_sheets()]
                    return HTTPStatus.OK, "application/json", json.dumps(sheets)

                if path == "/api/encounters":
                    enc = [
                        {
                            "id": e.id,
                            "name": e.name,
                            "cr": e.cr,
                            "max_hp": e.max_hp,
                            "ac": e.ac,
                            "zone": e.zone,
                            "xp_reward": e.xp_reward,
                            "plat_reward": e.plat_reward,
                        }
                        for e in KORTHOS_ENCOUNTERS.values()
                    ]
                    return HTTPStatus.OK, "application/json", json.dumps(enc)

                if path == "/api/live/overview":
                    sheets = []
                    if self.udp_handler is not None and hasattr(self.udp_handler, "get_live_character_sheets"):
                        sheets = self.udp_handler.get_live_character_sheets()
                    return HTTPStatus.OK, "application/json", json.dumps({"characters": sheets, "count": len(sheets)})

                if path == "/api/spellbook":
                    from .spellbook_engine import load_class_spellbook

                    cls_q = (qs.get("class") or ["Wizard"])[0]
                    lvl_raw = (qs.get("level") or [""])[0]
                    lvl_filter = int(lvl_raw) if lvl_raw.isdigit() else None
                    schema = load_class_spellbook(cls_q, db_path=self.db_path)
                    if schema is None:
                        return HTTPStatus.NOT_FOUND, "application/json", json.dumps({"error": f"No spellbook for {cls_q}"})
                    spells = [
                        {
                            "name": s.name,
                            "level": s.spell_level,
                            "sp_cost": s.sp_cost,
                            "max_caster_level": s.max_caster_level,
                            "auto_granted": s.auto_granted,
                            "school": s.school,
                        }
                        for s in schema.spells
                        if lvl_filter is None or s.spell_level == lvl_filter
                    ]
                    return HTTPStatus.OK, "application/json", json.dumps({
                        "class_name": schema.class_name,
                        "casting_stat": schema.casting_stat,
                        "spells": spells,
                    })

                if path == "/api/trees":
                    from .enhancement_engine import REAPER_TREES, list_epic_destinies, load_enhancement_trees

                    all_trees = load_enhancement_trees(self.db_path)
                    destinies = list_epic_destinies(self.db_path)
                    return HTTPStatus.OK, "application/json", json.dumps({
                        "enhancement_trees": sorted(t for t in all_trees if t not in destinies),
                        "epic_destinies": destinies,
                        "reaper_trees": {
                            t: [
                                {"key": n.key, "name": n.name, "tier": n.tier, "min_spent": n.min_tree_spent, "max_ranks": n.max_ranks, "description": n.description}
                                for n in nodes
                            ]
                            for t, nodes in REAPER_TREES.items()
                        },
                    })

                if path == "/api/search":
                    kind = (qs.get("type") or ["entities"])[0]
                    q = (qs.get("q") or [""])[0]
                    cat = (qs.get("category") or [None])[0] or None
                    limit = max(1, min(100, int((qs.get("limit") or ["30"])[0])))
                    if kind == "props":
                        res = db.search_properties(q, limit=limit)
                    elif kind == "enums":
                        res = db.search_enums(q, limit=limit)
                    elif kind == "strings":
                        res = db.search_strings(q, limit=limit)
                    else:
                        res = db.search_entities(q, category=cat, limit=limit)
                    return HTTPStatus.OK, "application/json", json.dumps(res)

            return HTTPStatus.NOT_FOUND, "application/json", json.dumps({"error": f"Unknown API endpoint: {path}"})
        except Exception as exc:
            return HTTPStatus.INTERNAL_SERVER_ERROR, "application/json", json.dumps({"error": str(exc)})

    def handle_post(self, raw_path: str, body: bytes) -> Optional[tuple[int, str, str]]:
        parsed = urllib.parse.urlsplit(raw_path)
        path = parsed.path.rstrip("/")
        # If DDO's embedded Store browser POSTs an SSO form to `/store/*`, render the Offline Store UI!
        if path == "/store" or path.startswith("/store/"):
            return HTTPStatus.OK, "text/html; charset=utf-8", OFFLINE_STORE_HTML
        if not path.startswith("/api/"):
            return None

        try:
            data = json.loads(body.decode("utf-8")) if body else {}
        except Exception:
            return HTTPStatus.BAD_REQUEST, "application/json", json.dumps({"error": "Invalid JSON body"})
        if not isinstance(data, dict):
            return HTTPStatus.BAD_REQUEST, "application/json", json.dumps({"error": "Invalid JSON body"})

        if path.startswith("/api/panel"):
            from .panel import handle_panel_api

            return handle_panel_api("POST", path, data, self.panel_account, self.db_path, self.ddo_install_dir)

        try:
            with OfflineRulesDB(self.db_path) as db:
                svc = CharacterService(db)

                if path == "/api/store/buy":
                    item_id = str(data.get("item_id", "")).strip()
                    item = next((i for i in OFFLINE_STORE_CATALOG if i["id"] == item_id), None)
                    if item is None:
                        item = {
                            "id": item_id or "custom_item",
                            "name": str(data.get("name", "Offline Store Item")),
                            "category": str(data.get("category", "Game Items (.dat)")),
                            "price_dp": 0,
                            "effect": str(data.get("effect", "item")),
                            "value": int(data.get("value", 1) or 1),
                            "item_did": int(data.get("item_did", 0) or 0),
                        }
                    # PANEL: DDO Points are only charged when the player switched store charging on.
                    from .server_settings import spend_points

                    cost = int(item.get("orig_dp", 0) or 0)
                    paid, balance = spend_points(self.panel_account, cost, self.db_path)
                    if not paid:
                        return HTTPStatus.PAYMENT_REQUIRED, "application/json", json.dumps(
                            {"ok": False, "error": f"Not enough DDO Points ({balance:,} of {cost:,}). Add more in the launcher's PANEL.",
                             "points_balance": balance}
                        )
                    from .server_settings import get_settings

                    charged = cost if get_settings(self.panel_account, self.db_path).get("store_charges_points") else 0
                    conn = sqlite3.connect(str(self.db_path))
                    try:
                        _ensure_store_table(conn)
                        conn.execute(
                            "INSERT INTO offline_store_purchases (item_id, item_name, category, price_dp) "
                            "VALUES (?, ?, ?, ?)",
                            (str(item["id"]), str(item["name"]), str(item.get("category", "")), charged),
                        )
                        conn.commit()
                    finally:
                        conn.close()
                    delivery = (
                        self.store_grant_handler(item)
                        if self.store_grant_handler is not None
                        else {"delivered_live": False, "queued": False, "item_name": str(item["name"])}
                    )
                    return HTTPStatus.OK, "application/json", json.dumps(
                        {
                            "ok": True,
                            "points_balance": balance if charged else 999999,
                            "item": item,
                            "delivery": delivery,
                        }
                    )

                if path == "/api/update/apply":
                    from .updater import perform_update

                    res = perform_update(force=bool(data.get("force", False)))
                    return HTTPStatus.OK, "application/json", json.dumps(res)

                if path == "/api/zones/teleport":
                    slug = str(data.get("slug", "")).strip().lower()
                    if not slug:
                        return HTTPStatus.BAD_REQUEST, "application/json", json.dumps({"error": "Missing zone slug"})
                    if self.teleport_handler is None:
                        return HTTPStatus.OK, "application/json", json.dumps(
                            {"target_zone": slug, "live_teleport_queued": False, "start_zone_updated": False}
                        )
                    res = self.teleport_handler(slug)
                    return HTTPStatus.OK, "application/json", json.dumps(res)

                if path == "/api/live/action":
                    act = str(data.get("action") or "").strip().lower()
                    sid = data.get("session_id")
                    target_sess = None
                    if self.udp_handler is not None:
                        for s in self.udp_handler.sessions_by_id.values():
                            if getattr(s, "combat_state", None) is None:
                                continue
                            if sid is None or s.session_id == int(sid):
                                target_sess = s
                                break
                    if target_sess is None:
                        return HTTPStatus.NOT_FOUND, "application/json", json.dumps({"error": "No active live UDP character session found."})
                    cs = target_sess.combat_state
                    ok, msg = False, f"Unknown action: {act}"
                    if act == "train_reaper":
                        ok, msg, _ = cs.train_reaper_node(target_sess, str(data.get("node") or ""))
                    elif act == "reset_reaper":
                        cs.reset_reaper_trees(target_sess)
                        ok, msg = True, "Reset all Reaper trees."
                    elif act == "train_enh":
                        ok, msg, _ = cs.train_enhancement_node(target_sess, str(data.get("tree") or ""), str(data.get("node") or ""))
                    elif act == "train_feat":
                        ok, msg, _ = cs.train_feat_validated(target_sess, str(data.get("feat") or ""))
                    elif act == "toggle_stance":
                        ok, msg, _ = cs.toggle_stance(target_sess, str(data.get("stance") or ""))
                    elif act == "slot_augment":
                        ok, msg, _ = cs.slot_augment(target_sess, str(data.get("slot") or "weapon1"), str(data.get("augment") or ""))
                    elif act == "slot_filigree":
                        ok, msg, _ = cs.slot_filigree(target_sess, str(data.get("filigree") or ""), rare=bool(data.get("rare")))
                    elif act == "craft_item":
                        ok, msg, _ = cs.craft_cannith_gear(
                            target_sess,
                            str(data.get("slot") or "ring1"),
                            int(data.get("ml") or 1),
                            str(data.get("prefix") or "strength"),
                            str(data.get("suffix") or ""),
                            str(data.get("extra") or ""),
                        )
                    elif act == "levelup":
                        ok = cs.check_level_ups(target_class=data.get("class_name") or None)
                        msg = cs.level_up_summary()
                    elif act == "reincarnate":
                        ok, msg, _ = cs.perform_reincarnation(target_sess, kind=str(data.get("kind") or "heroic"))
                    elif act == "summon_hireling":
                        from .hireling import summon_hireling

                        h = summon_hireling(str(data.get("query") or "healer"))
                        cs.active_hireling = h
                        ok, msg = True, f"Summoned {h.name} (Lv{h.level} {h.class_name})."
                    elif act == "prepare_spell":
                        ok, msg, _ = cs.prepare_spell(
                            target_sess,
                            str(data.get("spell") or ""),
                            class_name=data.get("class_name") or None,
                            force=bool(data.get("force")),
                        )
                    elif act == "unprepare_spell":
                        ok, msg, _ = cs.unprepare_spell(
                            target_sess,
                            str(data.get("spell") or ""),
                            class_name=data.get("class_name") or None,
                            force=bool(data.get("force")),
                        )
                    elif act == "scribe_scroll":
                        ok, msg, _ = cs.scribe_scroll(
                            target_sess,
                            str(data.get("spell") or ""),
                            class_name=data.get("class_name") or None,
                        )
                    elif act == "set_difficulty":
                        from .live_rules import parse_difficulty

                        d = parse_difficulty(str(data.get("difficulty") or "normal"))
                        cs.difficulty = d.key
                        ok, msg = True, f"Difficulty set to {d.label}."
                    if ok and hasattr(self.udp_handler, "_persist_character_meta"):
                        self.udp_handler._persist_character_meta(target_sess, cs)
                    return HTTPStatus.OK, "application/json", json.dumps({"ok": ok, "message": msg, "sheet": cs.character_sheet_dict()})

                if path == "/api/characters":
                    sheet = svc.create_character(
                        name=str(data.get("name", "")),
                        race=str(data.get("race", "Human")),
                        primary_class=str(data.get("primary_class", "Fighter")),
                        base_abilities=data.get("base_abilities"),
                    )
                    return HTTPStatus.CREATED, "application/json", json.dumps(sheet.to_dict())

                if path == "/api/combat/run":
                    char_id = int(data["character_id"])
                    enemy_id = str(data.get("enemy_id", "sahuagin_warrior"))
                    spell_name = data.get("spell_name") or None
                    sheet = svc.get_character_sheet(char_id)
                    if sheet is None:
                        return HTTPStatus.NOT_FOUND, "application/json", json.dumps({"error": "Character not found"})
                    result = simulate_full_encounter(db, sheet, enemy_id=enemy_id, spell_name=spell_name)
                    if result["victory"]:
                        sheet = svc.award_xp(
                            char_id,
                            xp_gain=int(result["xp_awarded"]),
                            platinum_gain=int(result["platinum_awarded"]),
                            quest_name=result["enemy"]["zone"],
                        )
                    assert sheet is not None
                    result["character"] = sheet.to_dict()
                    return HTTPStatus.OK, "application/json", json.dumps(result)

                parts = path.split("/")
                # /api/characters/<id>/<action>
                if len(parts) == 5 and parts[1] == "api" and parts[2] == "characters":
                    char_id = int(parts[3])
                    action = parts[4]
                    if action == "levelup":
                        sheet = svc.level_up(char_id)
                    elif action == "rest":
                        sheet = svc.rest_at_shrine(char_id)
                    elif action == "equip":
                        sheet = svc.equip_item(char_id, str(data.get("item_name", "")))
                    elif action == "delete":
                        ok = svc.delete_character(char_id)
                        return HTTPStatus.OK, "application/json", json.dumps({"deleted": ok})
                    else:
                        return HTTPStatus.NOT_FOUND, "application/json", json.dumps({"error": f"Unknown action: {action}"})
                    if sheet is None:
                        return HTTPStatus.NOT_FOUND, "application/json", json.dumps({"error": "Character not found"})
                    return HTTPStatus.OK, "application/json", json.dumps(sheet.to_dict())

            return HTTPStatus.NOT_FOUND, "application/json", json.dumps({"error": f"Unknown API endpoint: {path}"})
        except ValueError as exc:
            return HTTPStatus.BAD_REQUEST, "application/json", json.dumps({"error": str(exc)})
        except Exception as exc:
            return HTTPStatus.INTERNAL_SERVER_ERROR, "application/json", json.dumps({"error": str(exc)})


DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>DDO Offline — Local Server &amp; 1-to-1 Eberron Sandbox</title>
<style>
  :root {
    --bg: #0f1116; --panel: #171b24; --border: #2c3345;
    --gold: #d9a441; --gold-soft: #f0c973; --text: #e6e9f0;
    --muted: #93a0b8; --accent: #4c8bf5; --ok: #38c172; --bad: #e3342f;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; background: var(--bg); color: var(--text); }
  header { background: linear-gradient(90deg, #161925, #211d16); border-bottom: 1px solid var(--border); padding: 14px 24px; display: flex; justify-content: space-between; align-items: center; }
  header h1 { margin: 0; font-size: 19px; color: var(--gold-soft); letter-spacing: 0.4px; }
  .badge { background: #1f2a1f; color: var(--ok); border: 1px solid #2d5a36; padding: 4px 10px; border-radius: 999px; font-size: 12px; font-weight: 600; }
  nav { display: flex; gap: 6px; padding: 10px 24px; background: #13161f; border-bottom: 1px solid var(--border); }
  nav button { background: transparent; border: 1px solid transparent; color: var(--muted); padding: 8px 14px; border-radius: 6px; cursor: pointer; font-weight: 600; }
  nav button.active { background: var(--panel); border-color: var(--gold); color: var(--gold-soft); }
  main { max-width: 1280px; margin: 20px auto; padding: 0 20px 40px; }
  .tab { display: none; }
  .tab.active { display: block; }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 14px; margin-bottom: 18px; }
  .card { background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 16px; }
  .card h2, .card h3 { margin: 0 0 10px; color: var(--gold-soft); font-size: 15px; }
  .metric { font-size: 26px; font-weight: 700; color: #fff; }
  .sub { font-size: 12px; color: var(--muted); }
  .row { display: flex; gap: 14px; flex-wrap: wrap; }
  .col { flex: 1; min-width: 300px; }
  label { display: block; font-size: 12px; color: var(--muted); margin: 8px 0 4px; }
  input, select { width: 100%; background: #0d1017; color: var(--text); border: 1px solid var(--border); border-radius: 6px; padding: 8px 10px; font-size: 13px; }
  button.primary { background: var(--gold); color: #111; border: none; border-radius: 6px; padding: 9px 14px; font-weight: 700; cursor: pointer; margin-top: 10px; }
  button.secondary { background: #242b3b; color: var(--text); border: 1px solid var(--border); border-radius: 6px; padding: 6px 11px; cursor: pointer; font-size: 12px; }
  button.danger { background: #3b1c20; color: #ff8c8c; border: 1px solid #6b2b32; border-radius: 6px; padding: 6px 11px; cursor: pointer; font-size: 12px; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th, td { text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--border); }
  th { color: var(--gold-soft); font-weight: 600; }
  .stat-pill { display: inline-block; background: #10141e; border: 1px solid var(--border); border-radius: 6px; padding: 4px 8px; margin: 3px 4px 3px 0; font-size: 12px; }
  pre.log { background: #090b10; border: 1px solid var(--border); border-radius: 8px; padding: 12px; font-size: 12px; line-height: 1.5; max-height: 360px; overflow: auto; white-space: pre-wrap; color: #cfd8ec; }
  .ability-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; }
  .char-item { border: 1px solid var(--border); border-radius: 8px; padding: 12px; margin-bottom: 10px; cursor: pointer; background: #121620; }
  .char-item.selected { border-color: var(--gold); background: #1c1a16; }
</style>
</head>
<body>
<header>
  <h1>DDO Offline &mdash; Local Server &amp; 1-to-1 Eberron Engine</h1>
  <span class="badge" id="srv-badge">127.0.0.1 ONLINE</span>
</header>
<nav>
  <button class="active" onclick="showTab('status', this)">Server &amp; UDP</button>
  <button onclick="showTab('characters', this)">Character Select &amp; Creator</button>
  <button onclick="showTab('combat', this)">Korthos &amp; Combat</button>
  <button onclick="showTab('build', this)">Build &amp; Live Sheet</button>
  <button onclick="showTab('explorer', this)">Rules &amp; .dat Explorer</button>
  <button onclick="window.location.href='/ui/research'">Research</button>
  <button id="upd-btn" onclick="checkOrApplyUpdate()" style="margin-left:auto;border-color:var(--border);color:var(--text);">Check Updates</button>
  <button onclick="window.location.href='/store/'" style="border-color:var(--gold);color:var(--gold-soft);">DDO Store (0 DP)</button>
</nav>
<main>
  <!-- STATUS TAB -->
  <section id="tab-status" class="tab active">
    <div class="grid" id="stats-grid"></div>
    <div class="card">
      <h2>Live Turbine v2 UDP Sessions (dndclient64.exe)</h2>
      <table>
        <thead><tr><th>Channel</th><th>SID</th><th>Endpoint</th><th>Account</th><th>Client Version</th><th>Server Seq / Confirmed</th><th>Uptime</th><th>RX / TX</th></tr></thead>
        <tbody id="sessions-body"><tr><td colspan="8" class="sub">No active UDP client sessions yet. Run <code>python -m ddo_offline launch</code>.</td></tr></tbody>
      </table>
    </div>
    <div class="card" style="margin-top:16px;">
      <h2>Imported Stormreach Zones &amp; Live Teleport <span class="sub" id="tp-msg"></span></h2>
      <div class="sub" style="margin-bottom:10px;">Click <strong>Teleport / Set Start</strong> to switch your start zone or send a live <code>00000802</code> Zone Handoff while in-game (you can also type <code>!tp harbor</code> or <code>!tp marketplace</code> in local Say chat!).</div>
      <table>
        <thead><tr><th>Zone Name</th><th>Slug</th><th>Packets</th><th>Entity Spawns</th><th>Action</th></tr></thead>
        <tbody id="zones-body"><tr><td colspan="5" class="sub">Loading imported zones...</td></tr></tbody>
      </table>
    </div>
  </section>

  <!-- CHARACTERS TAB -->
  <section id="tab-characters" class="tab">
    <div class="row">
      <div class="col card">
        <h2>Character Select</h2>
        <div id="char-list"></div>
      </div>
      <div class="col card">
        <h2>Create New Character (32-pt Buy)</h2>
        <label>Character Name</label>
        <input id="c-name" placeholder="e.g. Talion, Coyle, Jeets">
        <label>Race (30 real DDO races)</label>
        <select id="c-race"></select>
        <label>Class (28 real DDO classes &amp; archetypes)</label>
        <select id="c-class"></select>
        <label>Base Ability Scores (<span id="pt-cost">12</span> / 32 pts)</label>
        <div class="ability-grid" id="ab-inputs"></div>
        <button class="primary" onclick="createChar()">Create Character</button>
        <div id="c-err" class="sub" style="color:var(--bad);margin-top:8px;"></div>
      </div>
    </div>
    <div class="card" id="sheet-card" style="margin-top:16px;display:none;">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;">
        <h2 id="sheet-title" style="margin:0;">Character Sheet</h2>
        <div>
          <button class="secondary" onclick="levelUpSelected()">+ Level Up</button>
          <button class="secondary" onclick="restSelected()">Rest at Shrine</button>
          <button class="danger" onclick="deleteSelected()">Delete</button>
        </div>
      </div>
      <div id="sheet-body" style="margin-top:12px;"></div>
      <div style="margin-top:12px;display:flex;gap:8px;max-width:460px;">
        <input id="equip-input" placeholder="Equip any DDO weapon by name (e.g. Carnifex, Vorpal)">
        <button class="secondary" onclick="equipSelected()">Equip</button>
      </div>
    </div>
  </section>

  <!-- COMBAT TAB -->
  <section id="tab-combat" class="tab">
    <div class="row">
      <div class="col card">
        <h2>Launch Korthos / Stormreach Encounter</h2>
        <label>Active Character</label>
        <select id="combat-char"></select>
        <label>Encounter Target</label>
        <select id="combat-enemy"></select>
        <label>Optional Spell to Cast (leave blank for equipped weapon attacks)</label>
        <input id="combat-spell" placeholder="e.g. Fireball, Magic Missile, Burning Hands">
        <button class="primary" onclick="runEncounter()">Enter Combat!</button>
      </div>
      <div class="col card">
        <h2>Combat Log (D&amp;D 3.5e / DDO d20 Engine)</h2>
        <pre class="log" id="combat-log">Select a character and click "Enter Combat!" to roll d20 attacks and spells.</pre>
      </div>
    </div>
  </section>

  <!-- BUILD & LIVE SHEET TAB -->
  <section id="tab-build" class="tab">
    <div class="row">
      <div class="col card">
        <h2>Live Character Sheet &amp; Party</h2>
        <div id="live-sheet-view" class="sub">Enter the world in-game to inspect and manage your live character, multiclass split, gear sets, augments, filigrees, favors, and party.</div>
        <button class="secondary" style="margin-top:10px;" onclick="loadLiveBuild()">Refresh Live Sheet</button>
      </div>
      <div class="col card">
        <h2>Quick Build Controls</h2>
        <label>Reaper Node (e.g. reapers_defense, reapers_resilience, reapers_arcanum)</label>
        <div class="row" style="gap:8px;"><input id="bld-reaper" placeholder="reapers_defense"><button class="secondary" onclick="liveAct('train_reaper',{node:document.getElementById('bld-reaper').value})">Train RP</button></div>
        <label>Feat / Combat Stance</label>
        <div class="row" style="gap:8px;"><input id="bld-feat" placeholder="Toughness / Dodge / Improved Critical"><button class="secondary" onclick="liveAct('train_feat',{feat:document.getElementById('bld-feat').value})">Train Feat</button></div>
        <div class="row" style="gap:8px;margin-top:6px;"><input id="bld-stance" placeholder="Combat Expertise / Rage / Defensive Stance"><button class="secondary" onclick="liveAct('toggle_stance',{stance:document.getElementById('bld-stance').value})">Toggle Stance</button></div>
        <label>Augment / Sentient Filigree</label>
        <div class="row" style="gap:8px;"><input id="bld-aug" placeholder="Adamantine"><button class="secondary" onclick="liveAct('slot_augment',{slot:'weapon1',augment:document.getElementById('bld-aug').value})">Slot Augment</button></div>
        <div class="row" style="gap:8px;margin-top:6px;"><input id="bld-fil" placeholder="Angelic Wings: +1 Charisma"><button class="secondary" onclick="liveAct('slot_filigree',{filigree:document.getElementById('bld-fil').value,rare:false})">Slot Filigree</button></div>
        <label>Cannith Crafting (slot / ML / prefix / suffix)</label>
        <div class="row" style="gap:6px;"><input id="bld-cslot" value="ring1" style="max-width:90px;"><input id="bld-cml" type="number" value="10" style="max-width:70px;"><input id="bld-cpfx" value="strength"><input id="bld-csfx" value="sheltering"></div>
        <button class="primary" onclick="liveAct('craft_item',{slot:document.getElementById('bld-cslot').value,ml:parseInt(document.getElementById('bld-cml').value,10),prefix:document.getElementById('bld-cpfx').value,suffix:document.getElementById('bld-csfx').value})">Craft &amp; Equip</button>
        <label style="margin-top:8px;">Spellbook (Prepare / Unprepare / Scribe Scroll)</label>
        <div class="row" style="gap:6px;"><input id="bld-spell" placeholder="Magic Missile / Fireball / Cure Light Wounds"><button class="secondary" onclick="liveAct('prepare_spell',{spell:document.getElementById('bld-spell').value})">Prepare</button><button class="secondary" onclick="liveAct('unprepare_spell',{spell:document.getElementById('bld-spell').value})">Unprepare</button><button class="secondary" onclick="liveAct('scribe_scroll',{spell:document.getElementById('bld-spell').value})">Scribe</button></div>
        <div id="bld-msg" class="sub" style="margin-top:8px;"></div>
      </div>
    </div>
  </section>

  <!-- EXPLORER TAB -->
  <section id="tab-explorer" class="tab">
    <div class="card">
      <h2>Live Search Across 228,000+ Imported DDO Records</h2>
      <div class="row">
        <div style="flex:0 0 200px;">
          <select id="exp-type">
            <option value="entities">DDOBuilderV2 Entities (16,990)</option>
            <option value="props">Binary Properties (51,035)</option>
            <option value="enums">Engine Enums (50,855)</option>
            <option value="strings">Localized Strings (109,364)</option>
          </select>
        </div>
        <div style="flex:0 0 160px;">
          <select id="exp-cat">
            <option value="">All Categories</option>
            <option value="item">Items</option>
            <option value="spell">Spells</option>
            <option value="quest">Quests</option>
            <option value="feat">Feats</option>
            <option value="enhancement">Enhancements</option>
            <option value="class">Classes</option>
            <option value="race">Races</option>
          </select>
        </div>
        <div style="flex:1;"><input id="exp-q" placeholder="Search Fireball, Korthos, CharSelect, Longsword, 0x100041BB..." onkeydown="if(event.key==='Enter')runSearch()"></div>
        <div><button class="primary" style="margin:0;" onclick="runSearch()">Search</button></div>
      </div>
      <div id="exp-results" style="margin-top:14px;"></div>
    </div>
  </section>
</main>
<script>
function esc(v) {
  return String(v ?? '').replace(/[&<>"'`]/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;','`':'&#96;'}[ch]));
}
const ABILITIES = ["Strength","Dexterity","Constitution","Intelligence","Wisdom","Charisma"];
let selectedCharId = null;
let charCache = [];

function showTab(id, btn) {
  document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
  document.querySelectorAll('nav button').forEach(b => b.classList.remove('active'));
  document.getElementById('tab-' + id).classList.add('active');
  btn.classList.add('active');
  if (id === 'characters' || id === 'combat') loadCharacters();
  if (id === 'build') loadLiveBuild();
}

async function loadLiveBuild() {
  const el = document.getElementById('live-sheet-view');
  if (!el) return;
  const data = await fetch('/api/live/overview').then(r => r.json());
  if (!data.characters || !data.characters.length) {
    el.innerHTML = '<div class="sub">No active in-world UDP session. Launch the client and enter a zone to manage your live character here.</div>';
    return;
  }
  el.innerHTML = data.characters.map(c => `
    <div style="margin-bottom:12px;">
      <strong>${esc(c.name)}</strong> &mdash; Lv${esc(c.level)} ${esc(c.class_split)} (${esc(c.zone)}, ${esc(c.difficulty)})<br>
      <span class="stat-pill">HP ${esc(c.hp)}/${esc(c.max_hp)}</span>
      <span class="stat-pill">SP ${esc(c.sp)}/${esc(c.max_sp)}</span>
      <span class="stat-pill">AC ${esc(c.ac)}</span>
      <span class="stat-pill">PRR ${esc(c.prr)}</span>
      <span class="stat-pill">MRR ${esc(c.mrr)}</span>
      <span class="stat-pill">Fort ${esc(c.fortification)}%</span>
      <span class="stat-pill">SpellPow ${esc(c.spell_power)}</span><br>
      <span class="sub">Sets: ${esc((c.named_sets || []).concat(c.filigree_sets || []).join(', ') || 'none')} | Stances: ${esc((c.stances || []).join(', ') || 'none')} | Hireling: ${esc(c.hireling ? c.hireling.name : 'none')}</span>
      ${c.spellbook && c.spellbook.has_caster ? `<br><span class="sub">Spellbook (${c.can_swap_spells ? 'Swap Ready' : 'Rest to Swap'}): ${esc(Object.entries(c.spellbook.classes).map(([k,v]) => k + ' [' + (v.prepared_spells || []).join(', ') + ']').join(' | '))}</span>` : ''}
    </div>`).join('');
}

async function liveAct(action, payload) {
  const res = await fetch('/api/live/action', {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(Object.assign({action}, payload || {})),
  }).then(r => r.json());
  const m = document.getElementById('bld-msg');
  if (m) m.textContent = res.message || res.error || '';
  loadLiveBuild();
}

function calcCost() {
  let total = 0;
  for (const ab of ABILITIES) {
    const v = parseInt(document.getElementById('ab-' + ab).value || '8', 10);
    for (let s = 9; s <= v; s++) total += (s <= 14 ? 1 : (s <= 16 ? 2 : 3));
  }
  document.getElementById('pt-cost').textContent = total;
}

async function initCreator() {
  const abDiv = document.getElementById('ab-inputs');
  abDiv.innerHTML = ABILITIES.map(ab => `<div><label>${ab.slice(0,3).toUpperCase()}</label><input id="ab-${ab}" type="number" min="8" max="18" value="12" oninput="calcCost()"></div>`).join('');
  calcCost();
  const [races, classes, encs] = await Promise.all([
    fetch('/api/races').then(r => r.json()),
    fetch('/api/classes').then(r => r.json()),
    fetch('/api/encounters').then(r => r.json()),
  ]);
  document.getElementById('c-race').innerHTML = races.map(r => `<option value="${esc(r.name)}">${esc(r.name)}</option>`).join('');
  document.getElementById('c-class').innerHTML = classes.map(c => `<option value="${esc(c.name)}">${esc(c.name)} (d${c.hit_die})</option>`).join('');
  document.getElementById('combat-enemy').innerHTML = encs.map(e => `<option value="${e.id}">${esc(e.name)} (CR ${e.cr}, ${e.max_hp} HP, AC ${e.ac}) &mdash; ${esc(e.zone)}</option>`).join('');
}

async function refreshStatus() {
  try {
    const data = await fetch('/api/status').then(r => r.json());
    const st = data.stats;
    document.getElementById('stats-grid').innerHTML = [
      ['World Name', data.world_name, 'Local 127.0.0.1'],
      ['Rules Entities', st.entities_total.toLocaleString(), 'Items, Spells, Quests, Feats'],
      ['Binary Properties', st.ddo_properties.toLocaleString(), 'DID 0x34000000 (51,033 typed)'],
      ['Engine Enums', st.ddo_enums.toLocaleString(), 'client_general.dat (548 tables)'],
      ['Localized Strings', st.localized_strings.toLocaleString(), 'client_local_English.dat'],
      ['Offline Characters', st.characters.toLocaleString(), 'Persistent SQLite Roster'],
    ].map(([k,v,s]) => `<div class="card"><div class="sub">${k}</div><div class="metric">${v}</div><div class="sub">${s}</div></div>`).join('');
    const tb = document.getElementById('sessions-body');
    if (!data.sessions.length) {
      tb.innerHTML = '<tr><td colspan="8" class="sub">No active UDP sessions. Launch dndclient64.exe via <code>python -m ddo_offline launch</code>.</td></tr>';
    } else {
      tb.innerHTML = data.sessions.map(s => `<tr><td>${esc(s.channel.toUpperCase())}</td><td>${esc(s.session_id)}</td><td>${esc(s.endpoint)}</td><td>${esc(s.subscription)}</td><td>${esc(s.client_version)}</td><td>${s.seq_server} / ${s.last_confirmed_server_seq}</td><td>${s.client_uptime_sec}s</td><td>${s.packets_rx} / ${s.packets_tx}</td></tr>`).join('');
    }
  } catch (e) {}
}

async function loadCharacters() {
  charCache = await fetch('/api/characters').then(r => r.json());
  const list = document.getElementById('char-list');
  const sel = document.getElementById('combat-char');
  if (!charCache.length) {
    list.innerHTML = '<div class="sub">No offline characters yet. Create one on the right!</div>';
    sel.innerHTML = '<option value="">Create a character first</option>';
    document.getElementById('sheet-card').style.display = 'none';
    return;
  }
  if (!selectedCharId || !charCache.find(c => c.id === selectedCharId)) selectedCharId = charCache[0].id;
  list.innerHTML = charCache.map(c => `<div class="char-item ${c.id===selectedCharId?'selected':''}" onclick="selectChar(${c.id})"><strong>${esc(c.name)}</strong> &mdash; L${c.level} ${esc(c.race)} ${esc(c.primary_class)}<div class="sub">${esc(c.zone_name)} &bull; HP ${c.current_hp}/${c.max_hp} &bull; SP ${c.current_sp}/${c.max_sp} &bull; XP ${c.xp.toLocaleString()}</div></div>`).join('');
  sel.innerHTML = charCache.map(c => `<option value="${c.id}" ${c.id===selectedCharId?'selected':''}>${esc(c.name)} (L${c.level} ${esc(c.race)} ${esc(c.primary_class)})</option>`).join('');
  renderSheet();
}

function selectChar(id) { selectedCharId = id; loadCharacters(); }

function renderSheet() {
  const c = charCache.find(x => x.id === selectedCharId);
  const card = document.getElementById('sheet-card');
  if (!c) { card.style.display = 'none'; return; }
  card.style.display = 'block';
  document.getElementById('sheet-title').textContent = `${c.name} — Level ${c.level} ${c.race} ${c.primary_class} (${c.zone_name})`;
  const abs = ABILITIES.map(a => `<span class="stat-pill"><strong>${a.slice(0,3).toUpperCase()}</strong> ${c.abilities[a]} (${c.ability_mods[a]>=0?'+':''}${c.ability_mods[a]})</span>`).join('');
  const w = c.equipped_weapon ? `${esc(c.equipped_weapon.name)} (${c.equipped_weapon.w_mult}[${c.equipped_weapon.dice_num}d${c.equipped_weapon.dice_sides}] +${c.equipped_weapon.enhancement}, crit x${c.equipped_weapon.crit_mult})` : 'Unarmed';
  const spells = c.spells.length ? c.spells.slice(0, 12).map(s => `<span class="stat-pill">${esc(s.name)} (L${s.level}, ${s.cost} SP)</span>`).join('') : '<span class="sub">None (non-caster)</span>';
  const feats = c.feats.slice(0, 14).map(f => `<span class="stat-pill">${esc(f)}</span>`).join('');
  document.getElementById('sheet-body').innerHTML = `
    <div>${abs}</div>
    <div style="margin-top:8px;">
      <span class="stat-pill">HP <strong>${c.current_hp}/${c.max_hp}</strong></span>
      <span class="stat-pill">SP <strong>${c.current_sp}/${c.max_sp}</strong></span>
      <span class="stat-pill">BAB <strong>+${c.bab}</strong></span>
      <span class="stat-pill">AC <strong>${c.ac}</strong></span>
      <span class="stat-pill">Fort <strong>+${c.fortitude}</strong></span>
      <span class="stat-pill">Ref <strong>+${c.reflex}</strong></span>
      <span class="stat-pill">Will <strong>+${c.will}</strong></span>
      <span class="stat-pill">XP <strong>${c.xp.toLocaleString()} / ${c.next_level_xp.toLocaleString()}</strong></span>
      <span class="stat-pill">Plat <strong>${c.platinum}</strong></span>
    </div>
    <div style="margin-top:10px;"><strong>Equipped Weapon:</strong> ${w}</div>
    <div style="margin-top:8px;"><strong>Feats:</strong> ${feats}</div>
    <div style="margin-top:8px;"><strong>Spells:</strong> ${spells}</div>
  `;
}

async function createChar() {
  document.getElementById('c-err').textContent = '';
  const base_abilities = {};
  for (const ab of ABILITIES) base_abilities[ab] = parseInt(document.getElementById('ab-' + ab).value, 10);
  const resp = await fetch('/api/characters', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({
      name: document.getElementById('c-name').value,
      race: document.getElementById('c-race').value,
      primary_class: document.getElementById('c-class').value,
      base_abilities,
    }),
  });
  const data = await resp.json();
  if (!resp.ok) { document.getElementById('c-err').textContent = data.error || 'Error'; return; }
  selectedCharId = data.id;
  document.getElementById('c-name').value = '';
  await loadCharacters();
  await refreshStatus();
}

async function levelUpSelected() { if (!selectedCharId) return; await fetch(`/api/characters/${selectedCharId}/levelup`, {method:'POST'}); loadCharacters(); }
async function restSelected() { if (!selectedCharId) return; await fetch(`/api/characters/${selectedCharId}/rest`, {method:'POST'}); loadCharacters(); }
async function deleteSelected() { if (!selectedCharId) return; await fetch(`/api/characters/${selectedCharId}/delete`, {method:'POST'}); selectedCharId = null; loadCharacters(); refreshStatus(); }
async function equipSelected() {
  const nm = document.getElementById('equip-input').value.trim();
  if (!selectedCharId || !nm) return;
  await fetch(`/api/characters/${selectedCharId}/equip`, {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({item_name: nm})});
  document.getElementById('equip-input').value = '';
  loadCharacters();
}

async function runEncounter() {
  const cid = document.getElementById('combat-char').value;
  if (!cid) { alert('Create a character first!'); return; }
  const resp = await fetch('/api/combat/run', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({
      character_id: parseInt(cid, 10),
      enemy_id: document.getElementById('combat-enemy').value,
      spell_name: document.getElementById('combat-spell').value.trim() || null,
    }),
  });
  const data = await resp.json();
  document.getElementById('combat-log').textContent = (data.logs || [data.error]).join('\\n');
  loadCharacters();
}

async function runSearch() {
  const t = document.getElementById('exp-type').value;
  const cat = document.getElementById('exp-cat').value;
  const q = document.getElementById('exp-q').value;
  const rows = await fetch(`/api/search?type=${encodeURIComponent(t)}&category=${encodeURIComponent(cat)}&q=${encodeURIComponent(q)}&limit=35`).then(r => r.json());
  const box = document.getElementById('exp-results');
  if (!rows.length) { box.innerHTML = '<div class="sub">No matches found.</div>'; return; }
  if (t === 'props') {
    box.innerHTML = '<table><thead><tr><th>Prop ID</th><th>Type</th><th>Name</th><th>Enum DID</th></tr></thead><tbody>' +
      rows.map(r => `<tr><td>0x${r.prop_id.toString(16).toUpperCase().padStart(8,'0')}</td><td>${esc(r.type_name)}</td><td>${esc(r.name)}</td><td>${r.enum_did ? '0x'+r.enum_did.toString(16).toUpperCase().padStart(8,'0') : ''}</td></tr>`).join('') + '</tbody></table>';
  } else if (t === 'enums') {
    box.innerHTML = '<table><thead><tr><th>Enum Table</th><th>Value ID</th><th>Name</th></tr></thead><tbody>' +
      rows.map(r => `<tr><td>0x${r.enum_did.toString(16).toUpperCase().padStart(8,'0')}</td><td>${r.value_id}</td><td>${esc(r.name)}</td></tr>`).join('') + '</tbody></table>';
  } else if (t === 'strings') {
    box.innerHTML = '<table><thead><tr><th>Table : Token</th><th>Localized English Text</th></tr></thead><tbody>' +
      rows.map(r => `<tr><td>0x${r.table_did.toString(16).toUpperCase().padStart(8,'0')}:0x${r.token_id.toString(16).toUpperCase().padStart(8,'0')}</td><td>${esc(r.text)}</td></tr>`).join('') + '</tbody></table>';
  } else {
    box.innerHTML = '<table><thead><tr><th>Category</th><th>Name</th><th>Description</th></tr></thead><tbody>' +
      rows.map(r => `<tr><td>${esc(r.category)}</td><td><strong>${esc(r.name)}</strong></td><td>${esc((r.description||'').slice(0,140))}</td></tr>`).join('') + '</tbody></table>';
  }
}

async function checkOrApplyUpdate() {
  const btn = document.getElementById('upd-btn');
  if (!btn) return;
  if (btn.dataset.ready === '1') {
    btn.textContent = 'Updating...';
    const res = await fetch('/api/update/apply', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({})}).then(r => r.json());
    if (res.ok && res.updated) {
      btn.textContent = 'Updated! Restart Server';
      btn.dataset.ready = '0';
      alert('Updated to v' + res.version + ' (' + (res.commit_sha || '').slice(0, 7) + '). Restart DDO Offline to apply!');
    } else {
      btn.textContent = res.message || res.error || 'Up to Date';
      btn.dataset.ready = '0';
    }
    return;
  }
  btn.textContent = 'Checking GitHub...';
  try {
    const chk = await fetch('/api/update/status').then(r => r.json());
    if (!chk.ok) { btn.textContent = 'Offline'; return; }
    if (chk.update_available) {
      btn.textContent = 'Install Update (' + (chk.remote_commit || '').slice(0, 7) + ')';
      btn.style.borderColor = '#38c172';
      btn.style.color = '#7ef2a6';
      btn.dataset.ready = '1';
    } else {
      btn.textContent = 'Up to Date (v' + chk.local_version + ')';
    }
  } catch (e) { btn.textContent = 'Check Updates'; }
}

async function loadZones() {
  const rows = await fetch('/api/zones').then(r => r.json());
  const tb = document.getElementById('zones-body');
  if (!tb) return;
  if (!rows.length) {
    tb.innerHTML = '<tr><td colspan="5" class="sub">No imported zones yet. Run <code>python -m ddo_offline import-zone &lt;capture.pcapng&gt;</code>.</td></tr>';
    return;
  }
  tb.innerHTML = rows.map(z => `<tr>
    <td><strong>${esc(z.name)}</strong></td>
    <td><code>${esc(z.slug)}</code></td>
    <td>${z.packet_count}</td>
    <td>${z.spawn_count}</td>
    <td><button class="secondary" onclick="teleportZone(${esc(JSON.stringify(z.slug))})">Teleport / Set Start</button></td>
  </tr>`).join('');
}

async function teleportZone(slug) {
  const resp = await fetch('/api/zones/teleport', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({slug}),
  });
  const data = await resp.json();
  const msg = document.getElementById('tp-msg');
  if (msg) {
    msg.textContent = data.live_teleport_queued
      ? ` — Live teleport queued to ${slug}!`
      : ` — Start zone set to ${slug} (will spawn here on Enter World).`;
  }
}

initCreator();
refreshStatus();
loadCharacters();
loadZones();
setInterval(refreshStatus, 3000);
</script>
</body>
</html>
"""

OFFLINE_STORE_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>DDO Store</title>
<style>
  :root {
    --bg: #08080a; --panel-line: #7a7386; --panel-bg: #0a0a0d;
    --card-top: #37344b; --card-bot: #29273a; --card-line: #9390a6;
    --red-hi: #ea1d1d; --red-lo: #b40c0c; --gold-txt: #e6ae4c;
    --btn-gold-hi: #fde056; --btn-gold-lo: #e5af14;
    --text: #f0eff5; --muted: #b4b0c2;
  }
  * { box-sizing: border-box; }
  html, body { height: 100%; margin: 0; background: var(--bg); color: var(--text); font-family: "Segoe UI", Tahoma, Arial, sans-serif; font-size: 13px; overflow: hidden; }
  button, select, input { font-family: inherit; }

  .frame { height: 100vh; display: flex; flex-direction: column; padding: 8px 10px 6px; gap: 7px; background: var(--bg); }

  /* Row 1: Exact DDO Store Top Bar (Account dropdown | Become a VIP | History | Wishlist | Coin + Buy DDO Points) */
  .topbar { display: flex; align-items: center; gap: 8px; height: 34px; flex-shrink: 0; }
  .acct-box { width: 222px; height: 32px; background: #0c0c10; border: 1px solid var(--panel-line); border-radius: 6px; padding: 0 10px; display: flex; align-items: center; justify-content: space-between; color: #eceaf4; font-size: 12.5px; cursor: pointer; }
  .red-btn { height: 32px; padding: 0 16px; border: 1px solid #ff5c5c; border-radius: 6px; background: linear-gradient(180deg, var(--red-hi) 0%, var(--red-lo) 100%); color: #fff; font-weight: 700; font-size: 13px; cursor: pointer; box-shadow: inset 0 1px 0 rgba(255,255,255,0.28); }
  .red-btn:hover { filter: brightness(1.1); }
  .sq-btn { width: 32px; height: 32px; background: #101016; border: 1px solid var(--panel-line); border-radius: 6px; color: #ddd9ea; display: inline-flex; align-items: center; justify-content: center; cursor: pointer; }
  .sq-btn:hover { border-color: var(--gold-txt); color: var(--gold-txt); }
  .sq-btn.active { background: #5a1212; border-color: #e28c2b; color: #fff; }
  .top-right { margin-left: auto; display: flex; align-items: center; gap: 10px; }
  .dp-readout { display: inline-flex; align-items: center; gap: 7px; font-weight: 700; font-size: 15px; color: #fff; }

  /* Row 2: Two-Panel Rounded Body (Left Sidebar + Right Main Pane) */
  .body-row { flex: 1; min-height: 0; display: flex; gap: 8px; }

  /* Left Sidebar */
  .sidebar { width: 222px; flex-shrink: 0; border: 1px solid var(--panel-line); border-radius: 8px; background: #09090d; padding: 8px; display: flex; flex-direction: column; overflow: hidden; }
  .search-wrap { position: relative; margin-bottom: 8px; }
  .search-wrap input { width: 100%; height: 30px; background: #0c0c10; border: 1px solid var(--panel-line); border-radius: 6px; color: #fff; padding: 0 28px 0 10px; font-size: 12.5px; }
  .search-wrap input:focus { outline: none; border-color: var(--gold-txt); }
  .search-ico { position: absolute; right: 8px; top: 7px; color: #b7b3c4; cursor: pointer; }
  .cat-scroll { flex: 1; overflow-y: auto; padding-right: 2px; }
  .cat-scroll::-webkit-scrollbar { width: 5px; }
  .cat-scroll::-webkit-scrollbar-thumb { background: #3b374a; border-radius: 3px; }
  .cat-item { width: 100%; height: 38px; border: 1px solid transparent; border-radius: 19px; background: transparent; color: #ece9f3; padding: 0 12px 0 6px; margin-bottom: 4px; display: flex; align-items: center; gap: 9px; cursor: pointer; font-size: 13px; text-align: left; }
  .cat-item.special-txt { color: #e9c27a; }
  .cat-item:hover { background: #1a1824; }
  .cat-item.active { background: linear-gradient(90deg, #5c0c0c 0%, #8c1515 65%, #5b0d0d 100%); border-color: #e6922c; color: #fff; font-weight: 600; box-shadow: inset 0 1px 0 rgba(255,210,120,0.25); }
  .cat-ico { width: 26px; height: 26px; border-radius: 50%; border: 1.5px solid #9d96ab; background: radial-gradient(circle at 35% 30%, #413d54, #171521); display: inline-flex; align-items: center; justify-content: center; flex-shrink: 0; }
  .cat-item.active .cat-ico { border-color: #f4b74d; }
  .cat-lbl { flex: 1; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .cat-cnt { font-size: 12px; color: #d6d2e2; font-weight: 600; }
  .cat-divider { height: 1px; background: #2c2838; margin: 7px 4px; }

  /* Right Main Panel */
  .main-pane { flex: 1; min-width: 0; border: 1px solid var(--panel-line); border-radius: 8px; background: #0a0a0e; padding: 10px 14px; display: flex; flex-direction: column; overflow: hidden; }
  .pane-hdr { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 6px; flex-wrap: wrap; }
  .pane-title-wrap { display: flex; align-items: center; gap: 10px; }
  .pane-title { margin: 0; font-family: Georgia, "Times New Roman", serif; font-size: 26px; font-weight: 400; color: var(--gold-txt); letter-spacing: 0.3px; }
  .count-pill { background: #3f181a; color: #e8cfd0; border: 1px solid #6b292d; border-radius: 12px; padding: 2px 9px; font-size: 11.5px; font-weight: 600; }
  .hdr-controls { display: flex; align-items: center; gap: 12px; }
  .toggle-wrap { display: inline-flex; align-items: center; gap: 7px; font-size: 12px; color: #e5e2ee; cursor: pointer; user-select: none; }
  .switch { width: 36px; height: 19px; border-radius: 10px; background: #343242; border: 1px solid #8a8396; position: relative; transition: background .15s; }
  .switch.on { background: #9c1616; border-color: #d94c4c; }
  .switch::after { content: ""; position: absolute; top: 2px; left: 2px; width: 13px; height: 13px; border-radius: 50%; background: #d6d3de; transition: left .15s; }
  .switch.on::after { left: 19px; }
  .sort-sel { height: 30px; min-width: 155px; background: #0c0c10; color: #fff; border: 1px solid var(--panel-line); border-radius: 6px; padding: 0 10px; font-size: 12.5px; cursor: pointer; }

  .promo-block { margin-bottom: 8px; }
  .promo-link { font-family: Georgia, serif; font-size: 18px; color: #ece9f5; text-decoration: underline; margin: 0 0 2px; display: inline-block; cursor: pointer; }
  .promo-sub { font-size: 12.5px; color: #d7d3e3; margin: 0; }

  /* Card Grid (Exact DDO Store Slate-Indigo Cards with Red Sale Ribbon & Yellow Coin Button!) */
  .cards-scroll { flex: 1; overflow-y: auto; padding: 4px 4px 10px 0; }
  .cards-scroll::-webkit-scrollbar { width: 7px; }
  .cards-scroll::-webkit-scrollbar-thumb { background: #4a455a; border-radius: 4px; }
  .cards-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(228px, 1fr)); gap: 12px; }
  .scard { position: relative; background: linear-gradient(180deg, var(--card-top) 0%, var(--card-bot) 100%); border: 1px solid var(--card-line); border-radius: 8px; padding: 42px 14px 14px; display: flex; flex-direction: column; align-items: center; text-align: center; min-height: 262px; justify-content: space-between; box-shadow: inset 0 1px 0 rgba(255,255,255,0.12); transition: border-color .15s, box-shadow .15s; }
  .scard:hover { border-color: #d8a24a; box-shadow: 0 0 12px rgba(216,162,74,0.22); }
  .sale-ribbon { position: absolute; top: 0; left: 0; background: linear-gradient(180deg, #ef1f1f 0%, #bf0e0e 100%); color: #fff; font-size: 12px; font-weight: 700; padding: 5px 12px 5px 10px; border-radius: 7px 0 8px 0; display: inline-flex; align-items: center; gap: 6px; box-shadow: 0 2px 6px rgba(0,0,0,0.45); }
  .sale-time { font-weight: 400; color: #ffe2b3; font-size: 11.5px; }
  .wish-star { position: absolute; top: 8px; right: 10px; background: transparent; border: none; color: #cbc6da; cursor: pointer; font-size: 16px; padding: 2px; line-height: 1; }
  .wish-star:hover, .wish-star.saved { color: #fcd34d; }

  .plaque { width: 92px; height: 92px; border-radius: 7px; border: 2px solid #d7cf9e; background: radial-gradient(circle at 50% 45%, #f6f4ec 0%, #cfc9be 100%); display: flex; align-items: center; justify-content: center; box-shadow: 0 0 22px rgba(255,244,214,0.28), inset 0 0 6px rgba(0,0,0,0.25); margin-bottom: 10px; overflow: hidden; }
  .plaque img { width: 100%; height: 100%; object-fit: cover; display: block; image-rendering: auto; }
  .item-link { color: #e4e1ef; text-decoration: underline; font-size: 14px; font-weight: 500; margin: 0 0 4px; cursor: pointer; line-height: 1.3; }
  .scard:hover .item-link { color: #f4ad42; }
  .item-sub { font-size: 11px; color: #b5b0c7; margin: 0 0 8px; line-height: 1.35; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
  .disc-row { display: flex; align-items: center; justify-content: center; gap: 6px; margin-bottom: 6px; min-height: 18px; }
  .disc-badge { background: #b53a3a; color: #fff; font-size: 10.5px; font-weight: 700; padding: 1px 6px; border-radius: 8px; }
  .orig-dp { font-size: 11.5px; color: #b8b3c7; text-decoration: line-through; }
  .coin-btn { min-width: 96px; height: 30px; padding: 0 14px; border-radius: 5px; border: 1px solid #fff0a8; background: linear-gradient(180deg, var(--btn-gold-hi) 0%, var(--btn-gold-lo) 100%); color: #1b1303; font-weight: 800; font-size: 14px; cursor: pointer; display: inline-flex; align-items: center; justify-content: center; gap: 6px; box-shadow: 0 2px 5px rgba(0,0,0,0.45), inset 0 1px 0 rgba(255,255,255,0.6); }
  .coin-btn:hover { filter: brightness(1.08); }

  /* Row 3: Exact Bottom Bar (Redeem Code + Gift Button | Policy Links) */
  .bottom-bar { height: 30px; flex-shrink: 0; display: flex; align-items: center; justify-content: space-between; gap: 10px; }
  .redeem-wrap { width: 222px; height: 28px; display: flex; }
  .redeem-wrap input { flex: 1; min-width: 0; background: #0c0c10; border: 1px solid var(--panel-line); border-right: none; border-radius: 5px 0 0 5px; color: #fff; padding: 0 9px; font-size: 12px; }
  .redeem-wrap button { width: 32px; background: linear-gradient(180deg, var(--red-hi), var(--red-lo)); border: 1px solid #ff5c5c; border-radius: 0 5px 5px 0; color: #fff; cursor: pointer; display: inline-flex; align-items: center; justify-content: center; }
  .footer-links { display: flex; align-items: center; gap: 14px; font-size: 11.5px; }
  .footer-links a { color: #d8d4e5; text-decoration: underline; cursor: pointer; }
  .footer-links a:hover { color: var(--gold-txt); }

  /* Modal & Toast */
  .modal-bg { position: fixed; inset: 0; background: rgba(0,0,0,0.75); display: none; align-items: center; justify-content: center; z-index: 90; }
  .modal-bg.open { display: flex; }
  .modal { width: 520px; max-width: 92vw; background: #14131d; border: 1px solid var(--panel-line); border-radius: 8px; padding: 16px 18px; }
  .modal h3 { margin: 0 0 10px; font-family: Georgia, serif; color: var(--gold-txt); font-size: 20px; border-bottom: 1px solid #2c2838; padding-bottom: 6px; }
  table { width: 100%; border-collapse: collapse; font-size: 12px; }
  th, td { text-align: left; padding: 6px; border-bottom: 1px solid #282534; }
  th { color: var(--gold-txt); }
  .toast { position: fixed; bottom: 42px; right: 18px; background: #1b2c1f; border: 1px solid #59d988; color: #e7ffef; padding: 9px 15px; border-radius: 6px; font-size: 12.5px; display: none; z-index: 100; box-shadow: 0 6px 22px rgba(0,0,0,0.7); }
</style>
</head>
<body>
<div class="frame">
  <!-- TOP BAR -->
  <div class="topbar">
    <div class="acct-box" onclick="openHistoryModal()">
      <span style="display:inline-flex;align-items:center;gap:7px;">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="#9f9ab0"><circle cx="12" cy="8" r="4"/><path d="M4 20c0-4 3.6-7 8-7s8 3 8 7"/></svg>
        <span id="acct-name">DDO_OFFLINE_SUB</span>
      </span>
      <span style="color:#9f9ab0;font-size:10px;">&#9660;</span>
    </div>
    <button class="red-btn" onclick="showToast('VIP Active! All 507 races, classes, iconics, slots & packs are unlocked!')">VIP Active</button>
    <button class="sq-btn" title="Purchase History" onclick="openHistoryModal()">
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>
    </button>
    <button class="sq-btn" id="wish-filter-btn" title="Wishlist" onclick="toggleWishlistFilter()">
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polygon points="12 2 15.1 8.3 22 9.3 17 14.1 18.2 21 12 17.8 5.8 21 7 14.1 2 9.3 8.9 8.3 12 2"/></svg>
    </button>
    <div class="top-right">
      <div class="dp-readout">
        <svg width="18" height="18" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10" fill="url(#cg)" stroke="#fff0a6" stroke-width="1.5"/><defs><radialGradient id="cg" cx="35%" cy="30%"><stop offset="0%" stop-color="#fff099"/><stop offset="100%" stop-color="#cc8d10"/></radialGradient></defs><text x="12" y="16" text-anchor="middle" font-size="10" font-weight="900" fill="#5e3a00">D</text></svg>
        <span id="dp-bal">999,999</span>
      </div>
      <button class="red-btn" onclick="addFreePoints()">Buy DDO Points</button>
    </div>
  </div>

  <!-- TWO-PANEL BODY -->
  <div class="body-row">
    <!-- LEFT SIDEBAR -->
    <div class="sidebar">
      <div class="search-wrap">
        <input id="store-q" placeholder="Search" onkeydown="if(event.key==='Enter')loadCatalog()">
        <span class="search-ico" onclick="loadCatalog()">
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><circle cx="11" cy="11" r="7"/><path d="M20 20l-4-4"/></svg>
        </span>
      </div>
      <div class="cat-scroll" id="cat-list">
        <button class="cat-item special-txt active" data-cat="Specials" onclick="selectCat('Specials', this)">
          <span class="cat-ico"><svg width="14" height="14" viewBox="0 0 24 24" fill="#f2c44e"><polygon points="12 2 15 9 22 9.5 16.5 14 18.2 21 12 17.2 5.8 21 7.5 14 2 9.5 9 9"/></svg></span>
          <span class="cat-lbl">Specials</span><span class="cat-cnt" id="cnt-Specials">10</span>
        </button>
        <button class="cat-item special-txt" data-cat="Sales" onclick="selectCat('Sales', this)">
          <span class="cat-ico"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#f2c44e" stroke-width="2"><path d="M20 12l-8 8-9-9V3h8l9 9z"/><circle cx="7.5" cy="7.5" r="1.5" fill="#f2c44e"/></svg></span>
          <span class="cat-lbl">Sales</span><span class="cat-cnt" id="cnt-Sales">15</span>
        </button>
        <button class="cat-item special-txt" data-cat="Featured Items" onclick="selectCat('Featured Items', this)">
          <span class="cat-ico"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#6cc9d6" stroke-width="2"><circle cx="12" cy="12" r="8"/><ellipse cx="12" cy="12" rx="11" ry="4" stroke="#f2c44e"/></svg></span>
          <span class="cat-lbl">Featured Items</span><span class="cat-cnt" id="cnt-Featured Items">6</span>
        </button>
        <div class="cat-divider"></div>
        <button class="cat-item" data-cat="Limited Time Release" onclick="selectCat('Limited Time Release', this)">
          <span class="cat-ico"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="#f05a5a" stroke-width="2"><path d="M6 2h12M6 22h12M7 2v5l5 5-5 5v5M17 2v5l-5 5 5 5v5"/></svg></span>
          <span class="cat-lbl">Limited Time Release</span><span class="cat-cnt" id="cnt-Limited Time Release">3</span>
        </button>
        <button class="cat-item" data-cat="Account" onclick="selectCat('Account', this)">
          <span class="cat-ico"><svg width="14" height="14" viewBox="0 0 24 24" fill="#52b6ff"><polygon points="12 3 21 9 12 21 3 9"/></svg></span>
          <span class="cat-lbl">Account</span><span class="cat-cnt" id="cnt-Account">3</span>
        </button>
        <button class="cat-item" data-cat="Character" onclick="selectCat('Character', this)">
          <span class="cat-ico"><svg width="14" height="14" viewBox="0 0 24 24" fill="#82d0ff"><circle cx="12" cy="7" r="3.5"/><path d="M5 21c0-4 3-7 7-7s7 3 7 7"/></svg></span>
          <span class="cat-lbl">Character</span><span class="cat-cnt" id="cnt-Character">9</span>
        </button>
        <button class="cat-item" data-cat="Xp & Loot Boosts" onclick="selectCat('Xp & Loot Boosts', this)">
          <span class="cat-ico"><svg width="14" height="14" viewBox="0 0 24 24" fill="#f5c94c"><path d="M9 3h6v4l4 8a3 3 0 0 1-2.7 4.5H7.7A3 3 0 0 1 5 15l4-8V3z"/></svg></span>
          <span class="cat-lbl">Xp &amp; Loot Boosts</span><span class="cat-cnt" id="cnt-Xp & Loot Boosts">3</span>
        </button>
        <button class="cat-item" data-cat="Healing & Magic" onclick="selectCat('Healing & Magic', this)">
          <span class="cat-ico"><svg width="14" height="14" viewBox="0 0 24 24" fill="#c77dff"><circle cx="12" cy="12" r="7"/></svg></span>
          <span class="cat-lbl">Healing &amp; Magic</span><span class="cat-cnt" id="cnt-Healing & Magic">2</span>
        </button>
        <button class="cat-item" data-cat="Travel & Teleports" onclick="selectCat('Travel & Teleports', this)">
          <span class="cat-ico"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#6ee7b7" stroke-width="2"><circle cx="12" cy="12" r="8"/><polygon points="15 9 13 13 9 15 11 11" fill="#6ee7b7"/></svg></span>
          <span class="cat-lbl">Travel &amp; Teleports</span><span class="cat-cnt" id="cnt-Travel & Teleports">7</span>
        </button>
        <button class="cat-item" data-cat="All" onclick="selectCat('All', this)">
          <span class="cat-ico"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#d8d4e5" stroke-width="2"><rect x="4" y="4" width="6" height="6"/><rect x="14" y="4" width="6" height="6"/><rect x="4" y="14" width="6" height="6"/><rect x="14" y="14" width="6" height="6"/></svg></span>
          <span class="cat-lbl">All Items</span><span class="cat-cnt" id="cnt-All">26</span>
        </button>
      </div>
    </div>

    <!-- RIGHT MAIN PANEL -->
    <div class="main-pane">
      <div class="pane-hdr">
        <div class="pane-title-wrap">
          <h2 class="pane-title" id="cat-heading">Specials</h2>
          <span class="count-pill" id="item-count">10 items</span>
        </div>
        <div class="hdr-controls">
          <div class="toggle-wrap" onclick="toggleUnsuitable()">
            <svg width="15" height="15" viewBox="0 0 24 24" fill="#f0ad2e"><polygon points="12 3 22 20 2 20"/><rect x="11" y="9" width="2" height="6" fill="#1a1204"/><rect x="11" y="16.5" width="2" height="2" fill="#1a1204"/></svg>
            <span>Show unsuitable items</span>
            <span class="switch on" id="unsuitable-sw"></span>
          </div>
          <select class="sort-sel" id="sort-sel" onchange="renderGrid()">
            <option value="popular">Most Popular</option>
            <option value="name">Name</option>
            <option value="low">Price: Low to High</option>
            <option value="high">Price: High to Low</option>
          </select>
        </div>
      </div>

      <div class="promo-block" id="promo-block">
        <div class="promo-link" onclick="selectCat('Specials', document.querySelector('[data-cat=Specials]'))">Offline Eberron Savings: 100% off!</div>
        <p class="promo-sub">All +8 Stat Tomes, Sovereign XP Elixirs, Coffers &amp; Live Teleports are FREE (0 DDO Points) and deliver live in-game!</p>
      </div>

      <div class="cards-scroll">
        <div class="cards-grid" id="store-grid"></div>
      </div>
    </div>
  </div>

  <!-- BOTTOM BAR -->
  <div class="bottom-bar">
    <div class="redeem-wrap">
      <input id="code-input" placeholder="Redeem Code" onkeydown="if(event.key==='Enter')redeemCode()">
      <button title="Redeem Code" onclick="redeemCode()">
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="8" width="18" height="4"/><rect x="5" y="12" width="14" height="9"/><path d="M12 8v13M12 8c-2.5 0-4-1.2-4-2.8C8 3.8 9.2 3 10.5 3c1.5 0 1.5 5 1.5 5zm0 0c2.5 0 4-1.2 4-2.8C16 3.8 14.8 3 13.5 3c-1.5 0-1.5 5-1.5 5z"/></svg>
      </button>
    </div>
    <div class="footer-links">
      <a href="/ui">Server Dashboard</a>
      <a onclick="openHistoryModal()">Order History</a>
      <a onclick="showToast('All DDO Offline items are 100% free & local!')">Offline Terms</a>
    </div>
  </div>
</div>

<!-- HISTORY MODAL -->
<div class="modal-bg" id="hist-modal" onclick="if(event.target===this)this.classList.remove('open')">
  <div class="modal">
    <h3>Purchase History</h3>
    <div style="max-height:320px;overflow:auto;">
      <table>
        <thead><tr><th>Item</th><th>Category</th><th>Cost</th><th>Time</th></tr></thead>
        <tbody id="hist-body"><tr><td colspan="4" style="color:var(--muted);">No purchases yet.</td></tr></tbody>
      </table>
    </div>
    <div style="text-align:right;margin-top:12px;">
      <button class="red-btn" onclick="document.getElementById('hist-modal').classList.remove('open')">Close</button>
    </div>
  </div>
</div>

<div class="toast" id="toast"></div>
<script>
function esc(v) {
  return String(v ?? '').replace(/[&<>"'`]/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;','`':'&#96;'}[ch]));
}
let currentCat = 'Specials';
let lastItems = [];
let dpBalance = 999999;
let wishlistOnly = false;
let wishlist = new Set();

function itemArtSvg(art) {
  if (art === 'tome_red' || art === 'tome_green' || art === 'tome_blue' || art === 'tome_purple') {
    const col = art === 'tome_green' ? ['#1f6e33','#12421e'] : art === 'tome_blue' ? ['#20508c','#112d52'] : art === 'tome_purple' ? ['#632787','#3b1454'] : ['#961c1c','#590d0d'];
    return `<svg width="64" height="64" viewBox="0 0 64 64">
      <polygon points="10,24 34,12 54,28 30,44" fill="${col[0]}" stroke="#2a1608" stroke-width="2"/>
      <polygon points="10,24 30,44 30,52 10,32" fill="${col[1]}" stroke="#2a1608" stroke-width="1.5"/>
      <polygon points="30,44 54,28 54,36 30,52" fill="#e8dfc8" stroke="#7d6e52" stroke-width="1.5"/>
      <polygon points="15,24 33,15 48,27 30,39" fill="none" stroke="#e8c35c" stroke-width="1.5"/>
      <circle cx="32" cy="27" r="5" fill="#f3d26b" stroke="#7c560d" stroke-width="1.5"/>
    </svg>`;
  }
  if (art === 'coffer') {
    return `<svg width="64" height="64" viewBox="0 0 64 64">
      <rect x="10" y="20" width="44" height="30" rx="4" fill="#6b3d1e" stroke="#2c1708" stroke-width="2"/>
      <rect x="10" y="20" width="44" height="10" rx="3" fill="#8c532a" stroke="#e2b44b" stroke-width="1.5"/>
      <rect x="27" y="26" width="10" height="12" rx="2" fill="#f5cc52" stroke="#6b4a06" stroke-width="1.5"/>
      <circle cx="32" cy="32" r="2.5" fill="#2b1905"/>
    </svg>`;
  }
  if (art === 'elixir_gold') {
    return `<svg width="64" height="64" viewBox="0 0 64 64">
      <rect x="27" y="8" width="10" height="7" rx="2" fill="#9c6a38" stroke="#3b240e" stroke-width="1.5"/>
      <path d="M26 15h12v8l11 19a9 9 0 0 1-7.8 13.5H22.8A9 9 0 0 1 15 42l11-19v-8z" fill="#f2ba2e" stroke="#593a05" stroke-width="2"/>
      <path d="M20 38h24l-5 11H25z" fill="#fff099" opacity="0.55"/>
    </svg>`;
  }
  if (art === 'magic') {
    return `<svg width="64" height="64" viewBox="0 0 64 64">
      <circle cx="32" cy="32" r="21" fill="url(#mg)" stroke="#5b1c8c" stroke-width="2"/>
      <defs><radialGradient id="mg" cx="38%" cy="32%"><stop offset="0%" stop-color="#f5d0ff"/><stop offset="55%" stop-color="#9b42e8"/><stop offset="100%" stop-color="#3c0f66"/></radialGradient></defs>
      <polygon points="32,16 36,28 48,32 36,36 32,48 28,36 16,32 28,28" fill="#fff7ff" opacity="0.85"/>
    </svg>`;
  }
  if (art === 'compass') {
    return `<svg width="64" height="64" viewBox="0 0 64 64">
      <circle cx="32" cy="32" r="22" fill="#1c273b" stroke="#d8a848" stroke-width="3"/>
      <polygon points="44,20 36,36 20,44 28,28" fill="#d92b2b" stroke="#fff0b8" stroke-width="1.5"/>
      <circle cx="32" cy="32" r="3.5" fill="#f7d66b"/>
    </svg>`;
  }
  if (art === 'heart') {
    return `<svg width="64" height="64" viewBox="0 0 64 64">
      <path d="M32 54 C14 40 10 28 14 18 C18 10 27 11 32 19 C37 11 46 10 50 18 C54 28 50 40 32 54 Z" fill="#3a8540" stroke="#1b421f" stroke-width="2.2"/>
      <path d="M32 20v28M23 30l9 6 9-6" stroke="#b5f08a" stroke-width="2" fill="none"/>
    </svg>`;
  }
  if (art === 'bag') {
    return `<svg width="64" height="64" viewBox="0 0 64 64">
      <path d="M22 18h20l6 30a6 6 0 0 1-6 6H22a6 6 0 0 1-6-6l6-30z" fill="#7a4b25" stroke="#301a09" stroke-width="2"/>
      <rect x="20" y="14" width="24" height="6" rx="2" fill="#e5b84e" stroke="#5c410a" stroke-width="1.5"/>
    </svg>`;
  }
  return `<svg width="64" height="64" viewBox="0 0 64 64">
    <polygon points="32,8 54,24 32,56 10,24" fill="#3298e6" stroke="#103d66" stroke-width="2"/>
    <polygon points="32,8 42,24 32,56 22,24" fill="#8bd3ff" opacity="0.55"/>
  </svg>`;
}

function showToast(msg) {
  const t = document.getElementById('toast');
  t.textContent = msg;
  t.style.display = 'block';
  clearTimeout(window._t);
  window._t = setTimeout(() => { t.style.display = 'none'; }, 3400);
}

function addFreePoints() {
  dpBalance += 10000;
  document.getElementById('dp-bal').textContent = dpBalance.toLocaleString();
  showToast('Added +10,000 Offline DDO Points!');
}

function toggleUnsuitable() {
  document.getElementById('unsuitable-sw').classList.toggle('on');
}

function toggleWishlistFilter() {
  wishlistOnly = !wishlistOnly;
  document.getElementById('wish-filter-btn').classList.toggle('active', wishlistOnly);
  renderGrid();
}

function toggleWish(id, ev) {
  ev.stopPropagation();
  if (wishlist.has(id)) wishlist.delete(id); else wishlist.add(id);
  renderGrid();
}

function selectCat(cat, btn) {
  currentCat = cat;
  wishlistOnly = false;
  document.getElementById('wish-filter-btn').classList.remove('active');
  document.getElementById('store-q').value = '';
  document.querySelectorAll('.cat-item').forEach(b => b.classList.remove('active'));
  if (btn) btn.classList.add('active');
  document.getElementById('cat-heading').textContent = cat === 'All' ? 'All Store Items' : cat;
  document.getElementById('promo-block').style.display = (cat === 'Specials' || cat === 'Sales') ? 'block' : 'none';
  loadCatalog();
}

async function loadCatalog() {
  const q = document.getElementById('store-q').value.trim();
  const cat = q ? 'All' : currentCat;
  if (q) {
    document.getElementById('cat-heading').textContent = 'Search: ' + q;
    document.getElementById('promo-block').style.display = 'none';
  }
  const data = await fetch('/api/store/catalog?category=' + encodeURIComponent(cat) + '&q=' + encodeURIComponent(q)).then(r => r.json());
  lastItems = data.items || [];
  if (data.counts) {
    for (const [k, v] of Object.entries(data.counts)) {
      const el = document.getElementById('cnt-' + k);
      if (el) el.textContent = v;
    }
  }
  renderGrid();
}

function renderGrid() {
  const sort = document.getElementById('sort-sel').value;
  let list = lastItems.slice();
  if (wishlistOnly) list = list.filter(i => wishlist.has(i.id));
  if (sort === 'name') list.sort((a, b) => a.name.localeCompare(b.name));
  else if (sort === 'low') list.sort((a, b) => (a.orig_dp || 0) - (b.orig_dp || 0));
  else if (sort === 'high') list.sort((a, b) => (b.orig_dp || 0) - (a.orig_dp || 0));

  document.getElementById('item-count').textContent = list.length + ' items';
  const grid = document.getElementById('store-grid');
  if (!list.length) {
    grid.innerHTML = '<div style="color:var(--muted);padding:12px;">No items in this view.</div>';
    return;
  }
  grid.innerHTML = list.map((it) => {
    const idx = lastItems.indexOf(it);
    const saved = wishlist.has(it.id);
    const saleTag = it.sale
      ? '<div class="sale-ribbon"><span>Sale!</span><span class="sale-time">Offline Free</span></div>'
      : '';
    const discHtml = it.orig_dp
      ? `<span class="disc-badge">-100%</span><span class="orig-dp">${it.orig_dp.toLocaleString()}</span>`
      : '';
    const plaqueInner = it.icon_did
      ? `<img src="/api/store/icon/${esc(it.icon_did)}.png" alt="" onerror="this.parentNode.innerHTML=itemArtSvg(${esc(JSON.stringify(it.art))})">`
      : itemArtSvg(it.art);
    return `
      <div class="scard">
        ${saleTag}
        <button class="wish-star ${saved ? 'saved' : ''}" onclick="toggleWish(${esc(JSON.stringify(it.id))}, event)">${saved ? '&#9733;' : '&#9734;'}</button>
        <div class="plaque">${plaqueInner}</div>
        <div class="item-link" onclick="buyNow(${idx})">${esc(it.name)}</div>
        <div class="item-sub">${esc(it.description)}</div>
        <div>
          <div class="disc-row">${discHtml}</div>
          <button class="coin-btn" onclick="buyNow(${idx})">
            <span>0</span>
            <svg width="16" height="16" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10" fill="#f2bc24" stroke="#8f6304" stroke-width="1.5"/><text x="12" y="16" text-anchor="middle" font-size="10" font-weight="900" fill="#5e3a00">D</text></svg>
          </button>
        </div>
      </div>
    `;
  }).join('');
}

async function deliverItem(it) {
  const resp = await fetch('/api/store/buy', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({
      item_id: it.id, name: it.name, category: it.category, effect: it.effect, value: it.value,
      item_did: it.item_did || 0,
    }),
  });
  return await resp.json();
}

async function buyNow(idx) {
  const it = lastItems[idx];
  if (!it) return;
  const res = await deliverItem(it);
  if (res.ok) {
    const live = res.delivery && res.delivery.delivered_live;
    showToast(live ? 'Delivered "' + it.name + '" LIVE to your character!' : 'Claimed "' + it.name + '" (0 DDO Points)!');
  }
}

async function redeemCode() {
  const inp = document.getElementById('code-input');
  const code = inp.value.trim().toUpperCase();
  inp.value = '';
  if (!code) return;
  if (code === 'FREEPOINTS') { addFreePoints(); return; }
  if (code === 'SUPREME8') { await deliverItem({id:'supreme_tome_8', name:'+8 Tome of Supreme Ability', category:'Character', effect:'supreme_tome', value:8, item_did:0x7002FECE}); showToast('+8 Tome of Supreme Ability sent to your backpack!'); return; }
  if (code === 'REST') { await deliverItem({id:'rest_eladrin', name:'Rest of the Eladrin', category:'Healing & Magic', effect:'rest', value:100}); showToast('Restored 100% HP & SP!'); return; }
  if (code === 'HARBOR') { await deliverItem({id:'tp_harbor', name:'Stormreach Harbor Charter', category:'Travel & Teleports', effect:'tp_the_harbor', value:1}); showToast('Teleporting to Stormreach Harbor!'); return; }
  showToast('Coupon "' + code + '" applied! Everything is 0 DDO Points.');
}

async function openHistoryModal() {
  const rows = await fetch('/api/store/history').then(r => r.json());
  const tb = document.getElementById('hist-body');
  tb.innerHTML = rows.length
    ? rows.map(r => `<tr><td><strong>${esc(r.item_name)}</strong></td><td>${esc(r.category)}</td><td style="color:var(--gold-txt);">0</td><td>${esc(r.purchased_at)}</td></tr>`).join('')
    : '<tr><td colspan="4" style="color:var(--muted);">No purchases yet.</td></tr>';
  document.getElementById('hist-modal').classList.add('open');
}

loadCatalog();
</script>
</body>
</html>
"""

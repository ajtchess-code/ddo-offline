"""Walk-Up World Doors & Quest Entrance Resolver Across Stormreach & Korthos.

Extends the 19 recorded `zone_portals` entries so clicking any named door, gate,
tavern entrance, house transition, or quest doorway in Korthos, The Harbor,
The Marketplace, or Stormreach Houses seamlessly transitions you into the target
zone or auto-populated dungeon without typing `!tp`.
"""

from __future__ import annotations

import re
from typing import Optional

from .ddo_world_flow import catalog_zone_slug, resolve_zone_alias
from .zone_importer import lookup_zone_portal

# Normalized keywords appearing on door / gate / quest entrance labels in-world.
_DOOR_LABEL_ALIASES: tuple[tuple[str, str], ...] = (
    ("cannith crystal", "the_cannith_crystal"),
    ("storehouse's secret", "the_storehouse_s_secret"),
    ("storehouse secret", "the_storehouse_s_secret"),
    ("heyton's rest", "heyton_s_rest"),
    ("heytons rest", "heyton_s_rest"),
    ("the grotto", "the_grotto_dungeon"),
    ("wavecrest tavern", "the_wavecrest_tavern"),
    ("korthos village", "korthos_village"),
    ("korthos island", "korthos_island"),
    ("stopping the sahuagin", "stopping_the_sahuagin"),
    ("misery's peak", "stopping_the_sahuagin"),
    ("collaborator", "the_collaborator"),
    ("redemption", "redemption"),
    ("sacrifices", "sacrifices"),
    ("necromancer's doom", "necromancers_doom"),
    ("the harbor", "the_harbor"),
    ("harbor", "the_harbor"),
    ("the marketplace", "the_marketplace"),
    ("marketplace", "the_marketplace"),
    ("house jorasco", "house_jorasco"),
    ("house kundarak", "house_kundarak"),
    ("house cannith", "house_cannith"),
    ("house deneith", "house_deneith"),
    ("house phiarlan", "house_phiarlan"),
    ("inspired quarter", "the_inspired_quarter"),
    ("gatekeepers grove", "the_gatekeepers_grove"),
    ("hall of heroes", "hall_of_heroes"),
    ("haverdasher", "haverdasher"),
    ("information is key", "information_is_key"),
    ("miller's debt", "the_millers_debt"),
    ("baudry", "protect_baudrys_interests"),
    ("waterworks", "waterworks"),
    ("durk's got a secret", "durks_got_a_secret"),
    ("shan-to-kor", "shan_to_kor"),
    ("shan to kor", "shan_to_kor"),
    ("catacombs", "catacombs"),
    ("delera's tomb", "deleras_tomb"),
    ("deleras tomb", "deleras_tomb"),
    ("tangleroot", "tangleroot"),
    ("splinterskull", "tangleroot"),
    ("three-barrel cove", "three_barrel_cove"),
    ("three barrel cove", "three_barrel_cove"),
    ("vault of night", "vault_of_night"),
    ("gianthold", "gianthold"),
    ("ravenloft", "ravenloft"),
    ("sharn", "sharn"),
)

_DOOR_WORDS: tuple[str, ...] = ("door", "gate", "entrance", "portal", "hatch", "exit", "stair", "passage", "crypt", "tavern")


def _strip_door_prefix(name: str) -> str:
    txt = re.sub(r"\[[^\]]*\]", "", name or "").strip()
    txt = re.sub(r"^(?:door|gate|entrance|portal|exit|stairs?)\s+(?:to|into)\s+", "", txt, flags=re.I)
    return txt.strip()


def resolve_world_door_destination(
    zone_slug: str,
    used_iid: bytes,
    object_name: str = "",
) -> Optional[tuple[str, str]]:
    """Resolve a clicked door/portal IID or label to `(dest_zone_slug, display_label)`."""
    zslug = catalog_zone_slug(zone_slug)
    if used_iid:
        recorded = lookup_zone_portal(zslug, used_iid.hex())
        if recorded:
            return recorded, object_name or recorded

    clean = _strip_door_prefix(object_name)
    low = clean.lower()
    if not low:
        return None

    for needle, target_key in _DOOR_LABEL_ALIASES:
        if needle in low:
            alias = resolve_zone_alias(target_key)
            if alias:
                return alias, clean
            return target_key, clean

    # Check if the door label matches any of the 880 areas in areas.catalog()
    is_doorish = any(w in (object_name or "").lower() for w in _DOOR_WORDS)
    if is_doorish:
        try:
            from . import areas

            area = areas.find_area(areas.catalog(), clean)
            if area is not None:
                prepared = areas.prepare_area_zone(area.name)
                if prepared is not None:
                    return prepared[0], area.name
                return area.slug, area.name
        except Exception:
            pass
    return None


def list_zone_doors(spawn_names: dict[bytes, tuple[int, str]], zone_slug: str) -> list[dict]:
    """List resolvable walk-up doors/entrances currently present in a zone."""
    doors: list[dict] = []
    for iid, (_did, raw_nm) in (spawn_names or {}).items():
        nm = (raw_nm or "").split("[")[0].strip()
        if not nm:
            continue
        if any(w in nm.lower() for w in _DOOR_WORDS):
            res = resolve_world_door_destination(zone_slug, iid, nm)
            if res is not None:
                doors.append({"iid": iid.hex(), "name": nm, "dest_slug": res[0], "label": res[1]})
    return doors

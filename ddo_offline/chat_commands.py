"""Modular in-game `/say` chat command dispatcher for DDO Offline.

Separated from the low-level Turbine UDP framing loop (`turbine_protocol.py`) so
gameplay commands (`!tp`, `!rest`, `!stats`, `!saves`, `!inv`, `!buffs`, `!bank`,
`!shop`, `!quest`, `!reward`, `!claim`, `!levelup`, `!resetap`, `!places`, `!help`)
are easy to maintain, extend, and unit test independently.
"""

from __future__ import annotations

from typing import Callable, Optional


def dispatch_say_command(
    handler,
    session,
    combat_st,
    say_text: str,
    *,
    trigger_zone_handoff: Optional[Callable[[str, str], None]] = None,
) -> list[bytes]:
    """Process a player's `/say` text (command dispatch or taboo-filtered Co-Op relay)."""
    from .ddo_login_flow import update_roster_progress
    from .ddo_world_flow import resolve_zone_alias
    from .turbine_protocol import turbine_server_time
    from .world_combat import build_server_chat_packet

    replies: list[bytes] = []
    low = say_text.strip().lower()

    def say(line: str) -> None:
        if combat_st is not None:
            replies.append(
                build_server_chat_packet(
                    session,
                    line,
                    seq_u16=combat_st.next_chat_seq(),
                    msg_counter=combat_st.next_msg_seq(),
                )
            )

    if not low.startswith(("!", "/")):
        from .coop_world import relay_say_chat

        filtered_say = handler._name_validator().filter_chat_text(say_text)
        handler.coop_outbound.extend(relay_say_chat(handler.sessions_by_id.values(), session, filtered_say))
        return replies

    if (low.startswith("!tp ") or low.startswith("/tp ")) and session.zone_transfer is not None:
        target_q = say_text.split(None, 1)[1].strip()
        resolved = resolve_zone_alias(target_q)
        area_label = ""
        if not resolved:
            from .areas import prepare_area_zone

            try:
                prepared = prepare_area_zone(target_q)
            except Exception as exc:
                prepared = None
                if not handler.quiet:
                    print(f"  [ZONE:AREA] Couldn't build {target_q!r}: {exc!r}")
            if prepared is not None:
                resolved, area_obj = prepared
                area_label = area_obj.name
        if resolved:
            if area_label:
                say(f"[Zone] Entering {area_label} (from the game data: its map-note NPCs are placed; monsters aren't).")
            if trigger_zone_handoff is not None:
                trigger_zone_handoff(resolved, f"In-game !tp {target_q!r}")
        else:
            say(f"[Zone] Unknown zone {target_q!r}. Try: harbor, marketplace, korthos, grotto, jorasco, cannith, hall")
        return replies

    if combat_st is None:
        return replies

    if low in ("!rest", "/rest", "!heal", "/heal"):
        replies.extend(combat_st.build_rest_packets(session))
    elif low in ("!stats", "/stats"):
        say(
            f"[Stats] {combat_st.player_name} Lv{combat_st.level} {combat_st.class_name} | "
            f"HP {combat_st.hp}/{combat_st.max_hp} SP {combat_st.sp}/{combat_st.max_sp} | "
            f"XP {combat_st.xp} Gold {combat_st.gold} Kills {combat_st.kills}"
        )
    elif low == "!mark" or low.startswith("!mark "):
        note = say_text[5:].strip() or "mark"
        if handler.marker_writer is not None:
            handler.marker_writer(note)
        if not handler.quiet:
            print(f"  [MARK] {note}")
        say(f"[Offline] Marked the capture log: {note}")
    elif low == "!shop" or low.startswith("!buy ") or low.startswith("!sell "):
        replies.extend(handler._vendor_command(session, combat_st, say_text))
    elif low in ("!bank", "/bank", "!bank open", "/bank open") or low.startswith(("!deposit ", "/deposit ", "!withdraw ", "/withdraw ")):
        replies.extend(handler._bank_command(session, combat_st, say_text))
    elif low in ("!reward", "/reward") and session.zone_transfer is not None:
        from .ddo_login_flow import load_character_quests
        from .quest_rewards import QUEST_BY_DID, QUEST_STATUS_COMPLETED, build_reward_offer
        from .world_combat import pack_combat_sub_objects

        opened = False
        for qdid, qrow in load_character_quests(session.zone_transfer.char_iid).items():
            if qrow["status"] == QUEST_STATUS_COMPLETED and not qrow["reward_claimed"]:
                qspec = QUEST_BY_DID.get(qdid)
                if qspec is not None:
                    offer, subs = build_reward_offer(
                        combat_st, qspec, session.zone_transfer.char_iid, turbine_server_time()
                    )
                    session.pending_reward_offer = offer
                    replies.append(pack_combat_sub_objects(session, subs))
                    opened = True
                    break
        if not opened:
            say("[Quest Reward] No unclaimed quest rewards pending.")
    elif low.startswith("!claim ") or low.startswith("/claim "):
        q_arg = say_text.split(None, 1)[1].strip()
        idx_val = int(q_arg) if q_arg.isdigit() else None
        replies.extend(handler._claim_pending_reward(session, combat_st, index_1based=idx_val))
    elif low in ("!resetap", "/resetap"):
        replies.extend(combat_st.build_reset_enhancements(session))
        handler._persist_enhancements(session, combat_st)
    elif low in ("!levelup", "/levelup"):
        advanced = combat_st.check_level_ups()
        if advanced and session.zone_transfer is not None:
            update_roster_progress(session.zone_transfer.char_iid, combat_st.level, combat_st.xp, combat_st.gold)
            replies.append(combat_st.build_player_stats_sync_packet(session))
        say(f"[Trainer] {combat_st.level_up_summary()}")
    elif low in ("!saves", "/saves"):
        ft = combat_st.saving_throw_bonus("fortitude")
        rf = combat_st.saving_throw_bonus("reflex")
        wl = combat_st.saving_throw_bonus("will")
        dc = combat_st.spell_dc(1)
        say(
            f"[Saves] Fortitude +{ft} | Reflex +{rf} | Will +{wl} | "
            f"Base Spell DC {dc} | Effective AC {combat_st.effective_ac()}"
        )
    elif low in ("!places", "/places", "!npcs", "/npcs"):
        from . import areas

        found_area = areas.find_area(areas.catalog(), combat_st.zone_slug.replace("_", " "))
        p_lines = areas.area_places_summary(found_area.did) if found_area is not None else []
        if not p_lines and combat_st.spawn_names:
            p_lines = [
                f"  {i}. {nm} (0x{did:08X})"
                for i, (_iid, (did, nm)) in enumerate(list(combat_st.spawn_names.items())[:12], 1)
                if nm
            ]
        if not p_lines:
            say(f"[Places] No named NPCs indexed for {combat_st.zone_slug}.")
        else:
            say(f"[Places] Landmarks & NPCs in {combat_st.zone_slug}:")
            for ln in p_lines:
                say(ln)
    elif low in ("!inv", "/inv", "!bag", "/bag"):
        for line in combat_st.inventory_lines():
            say(line)
    elif low in ("!buffs", "/buffs"):
        for line in combat_st.buff_lines():
            say(line)
    elif low in ("!quest", "/quest"):
        q_msg = (
            f"[Quest] {session.quest_runner.status()}"
            if session.quest_runner is not None
            else f"[Quest] No active scripted quest in {combat_st.zone_slug}."
        )
        say(q_msg)
    elif low in ("!sneak", "/sneak", "!stealth", "/stealth"):
        replies.extend(combat_st.toggle_stealth(session))
    elif low in ("!defensive", "/defensive"):
        replies.extend(combat_st.toggle_defensive_fighting(session))
    elif low in ("!search", "/search"):
        piid = session.zone_transfer.char_iid if session.zone_transfer is not None else b"\x00" * 8
        replies.extend(combat_st.perform_search(session, piid))
    elif low in ("!sort", "/sort"):
        from .world_combat import pack_combat_sub_objects

        sort_subs = combat_st.sort_backpack_items()
        if sort_subs:
            for i in range(0, len(sort_subs), 8):
                replies.append(pack_combat_sub_objects(session, sort_subs[i : i + 8]))
            handler._persist_inventory(session, combat_st)
        say("[Inventory] Backpack sorted alphabetically.")
    elif low in ("!help", "/help"):
        say(
            "[Offline] Character: !stats | !saves | !buffs | !sneak | !defensive | !search | !rest | !levelup | !resetap"
        )
        say(
            "[Offline] World & Gear: !inv | !sort | !bank [open] | !deposit | !withdraw | !shop | !buy | !sell | !quest | !reward | !claim | !places | !tp <zone> | !zones"
        )
    elif low in ("!zones", "/zones"):
        say(
            "[Zones] !tp shore | grotto | korthos | harbor | marketplace | jorasco | kundarak | "
            "cannith | deneith | phiarlan | inspired | gatekeepers | hall"
        )
    return replies

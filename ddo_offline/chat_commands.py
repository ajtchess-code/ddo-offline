"""Modular in-game `/say` chat command dispatcher for DDO Offline.

Separated from the low-level Turbine UDP framing loop (`turbine_protocol.py`) so
gameplay commands (`!tp`, `!rest`, `!stats`, `!saves`, `!char`, `!difficulty`,
`!pa`, `!precision`, `!block`, `!meta`, `!cleave`, `!trip`, `!sunder`, `!stun`,
`!equip`, `!unequip`, `!skills`, `!trainskill`, `!feats`, `!trainfeat`, `!iconic`,
`!inv`, `!buffs`, `!bank`, `!sharedbank`, `!shop`, `!repair`, `!quest`, `!startquest`,
`!questlog`, `!favor`, `!reaper`, `!reward`, `!claim`, `!levelup`, `!resetap`,
`!loot`, `!bind`, `!spawn`, `!places`, `!help`) are clean and testable independently.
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
                say(f"[Zone] Entering {area_label} (from game data: NPCs placed; use !spawn to summon foes).")
            if trigger_zone_handoff is not None:
                trigger_zone_handoff(resolved, f"In-game !tp {target_q!r}")
        else:
            say(f"[Zone] Unknown zone {target_q!r}. Try: harbor, marketplace, korthos, grotto, crystal, sahuagin, hall")
        return replies

    if combat_st is None:
        return replies

    if low in ("!rest", "/rest", "!heal", "/heal"):
        replies.extend(combat_st.build_rest_packets(session))
    elif low in ("!stats", "/stats"):
        say(
            f"[Stats] {combat_st.player_name} Lv{combat_st.level} {combat_st.class_name} | "
            f"HP {combat_st.hp}/{combat_st.max_hp} SP {combat_st.sp}/{combat_st.max_sp} | "
            f"XP {combat_st.xp} Gold {combat_st.gold} Kills {combat_st.kills} Diff {combat_st.difficulty.title()}"
        )
    elif low in ("!char", "/char", "!sheet", "/sheet"):
        from .enhancement_engine import epic_destiny_points, reaper_points_spent
        from .live_rules import parse_difficulty, patron_unlocked_tiers

        diff = parse_difficulty(combat_st.difficulty)
        ab_str = " ".join(f"{k}:{combat_st.effective_ability(k)}" for k in ("STR", "DEX", "CON", "INT", "WIS", "CHA"))
        eq_str = ", ".join(f"{sl}={nm}" for sl, (_i, _d, nm) in combat_st.equipped_slots.items()) or combat_st.weapon_name
        total_fav = sum(combat_st.patron_favor.values())
        tiers_n = len(patron_unlocked_tiers(combat_st.patron_favor))
        pl_n = sum(combat_st.past_lives.values())
        rp_spent = reaper_points_spent(combat_st.trained_reaper_nodes)
        say(
            f"[Sheet] {combat_st.player_name} | Lv{combat_st.level} {combat_st.class_split_display()} | "
            f"HP {combat_st.hp}/{combat_st.max_hp} SP {combat_st.sp}/{combat_st.max_sp} AC {combat_st.effective_ac()} "
            f"PRR {combat_st.effective_prr()} MRR {combat_st.effective_mrr()} Fort {combat_st.effective_fortification()}%"
        )
        say(
            f"[Sheet] {ab_str} | Fort +{combat_st.saving_throw_bonus('fortitude')} "
            f"Ref +{combat_st.saving_throw_bonus('reflex')} Will +{combat_st.saving_throw_bonus('will')} | "
            f"SpellPow {combat_st.effective_spell_power()}"
        )
        say(
            f"[Sheet] Gear: {eq_str} | Diff: {diff.label} | Reaper: {combat_st.reaper_xp} XP ({rp_spent}/{combat_st.reaper_points} pts) | "
            f"Favor: {total_fav} ({tiers_n} tiers) | PastLives: {pl_n} | Enh: {len(combat_st.trained_enh_nodes)} | DP: {epic_destiny_points(combat_st.level)}"
        )
    elif low == "!difficulty" or low.startswith(("!difficulty ", "/difficulty ")):
        from .live_rules import parse_difficulty

        parts = say_text.split(None, 1)
        if len(parts) < 2:
            d = parse_difficulty(combat_st.difficulty)
            say(f"[Difficulty] Current: {d.label} (HP x{d.hp_mult}, DMG x{d.dmg_mult}, XP x{d.xp_mult}, Favor x{d.favor_mult}). Set with !difficulty solo|casual|normal|hard|elite|r1..r10")
        else:
            d = parse_difficulty(parts[1])
            combat_st.difficulty = d.key
            if session.zone_transfer is not None:
                session.zone_transfer.difficulty = d.key
            handler._persist_character_meta(session, combat_st)
            say(f"[Difficulty] Set to {d.label} (HP x{d.hp_mult}, DMG x{d.dmg_mult}, XP x{d.xp_mult}, Favor x{d.favor_mult}).")
    elif low in ("!pa", "/pa", "!powerattack", "/powerattack"):
        replies.extend(combat_st.toggle_power_attack(session))
    elif low in ("!precision", "/precision"):
        replies.extend(combat_st.toggle_precision(session))
    elif low in ("!block", "/block"):
        replies.extend(combat_st.toggle_blocking(session))
    elif low == "!meta" or low.startswith(("!meta ", "/meta ")):
        parts = say_text.split(None, 1)
        replies.extend(combat_st.toggle_metamagic(session, parts[1] if len(parts) > 1 else ""))
    elif low in ("!cleave", "/cleave", "!trip", "/trip", "!sunder", "/sunder", "!stun", "/stun"):
        piid = session.zone_transfer.char_iid if session.zone_transfer is not None else b"\x00" * 8
        replies.extend(combat_st.perform_tactical_attack(session, piid, low[1:], session.active_target_iid))
    elif low.startswith(("!equip ", "/equip ")):
        piid = session.zone_transfer.char_iid if session.zone_transfer is not None else b"\x00" * 8
        replies.extend(combat_st.equip_backpack_item(session, piid, say_text.split(None, 1)[1].strip()))
        handler._persist_inventory(session, combat_st)
    elif low.startswith(("!unequip ", "/unequip ")):
        piid = session.zone_transfer.char_iid if session.zone_transfer is not None else b"\x00" * 8
        replies.extend(combat_st.unequip_slot(session, piid, say_text.split(None, 1)[1].strip()))
        handler._persist_inventory(session, combat_st)
    elif low in ("!skills", "/skills"):
        from .skills import ALL_SKILLS, compute_skill_bonus

        parts = []
        for sk, (lbl, ab, _un) in ALL_SKILLS.items():
            bon = compute_skill_bonus(
                sk, combat_st.class_name, combat_st.level, combat_st.effective_ability(ab),
                custom_ranks=combat_st.trained_skills or None,
            )
            if bon is not None:
                parts.append(f"{lbl}:+{bon}")
        say("[Skills] " + " | ".join(parts))
    elif low.startswith(("!trainskill ", "/trainskill ")):
        from .skills import ALL_SKILLS, normalize_skill_key

        sk = normalize_skill_key(say_text.split(None, 1)[1].strip())
        if sk is None:
            say("[Skills] Unknown skill. Try: disable device, open lock, search, spot, tumble, haggle, umd.")
        else:
            cur = int(combat_st.trained_skills.get(sk, 0))
            cap = combat_st.level + 3
            combat_st.trained_skills[sk] = min(cap, cur + 1)
            handler._persist_character_meta(session, combat_st)
            say(f"[Skills] Trained {ALL_SKILLS[sk][0]} to rank {combat_st.trained_skills[sk]}/{cap}.")
    elif low in ("!feats", "/feats"):
        fstr = ", ".join(combat_st.trained_feats) or "none (use !trainfeat <name>)"
        say(f"[Feats] {fstr}")
    elif low.startswith(("!trainfeat ", "/trainfeat ")):
        fname = say_text.split(None, 1)[1].strip()
        ok, msg, pkts = combat_st.train_feat_validated(session, fname)
        if pkts:
            replies.extend(pkts)
        else:
            say(msg)
        if ok:
            handler._persist_character_meta(session, combat_st)
    elif low == "!stance" or low.startswith(("!stance ", "/stance ")):
        from .feat_stance_engine import CURATED_STANCES

        parts = say_text.split(None, 1)
        if len(parts) < 2:
            active = ", ".join(sorted(combat_st.active_stances)) or "none"
            say(f"[Stance] Active: {active} | Available: {', '.join(CURATED_STANCES)}")
        else:
            ok, msg, pkts = combat_st.toggle_stance(session, parts[1].strip())
            replies.extend(pkts) if pkts else say(msg)
            if ok:
                handler._persist_character_meta(session, combat_st)
    elif low == "!filigree" or low.startswith(("!filigree ", "/filigree ")):
        parts = say_text.split(None, 1)
        arg = parts[1].strip() if len(parts) > 1 else "list"
        if arg.lower() == "list":
            from .gear_sets_engine import compute_filigree_bonuses

            _bon, sets = compute_filigree_bonuses(combat_st.sentient_filigrees)
            fstr = ", ".join(f"{'Rare ' if r else ''}{n}" for n, r in combat_st.sentient_filigrees) or "none"
            say(f"[Filigree] ({len(combat_st.sentient_filigrees)}/10) {fstr} | Sets: {', '.join(sets) or 'none'}")
        elif arg.lower() == "clear":
            combat_st.sentient_filigrees.clear()
            combat_st.recalculate_vitals()
            handler._persist_character_meta(session, combat_st)
            say("[Filigree] Cleared all sentient filigrees.")
        else:
            is_rare = arg.lower().startswith("rare ")
            fq = arg[5:].strip() if is_rare else arg
            ok, msg, pkts = combat_st.slot_filigree(session, fq, rare=is_rare)
            replies.extend(pkts) if pkts else say(msg)
            if ok:
                handler._persist_character_meta(session, combat_st)
    elif low in ("!sets", "/sets"):
        from .gear_sets_engine import compute_filigree_bonuses, compute_named_set_bonuses

        eq_names = [nm for _i, _d, nm in combat_st.equipped_slots.values() if nm]
        _nb, nsets = compute_named_set_bonuses(eq_names) if eq_names else ([], [])
        _fb, fsets = compute_filigree_bonuses(combat_st.sentient_filigrees) if combat_st.sentient_filigrees else ({}, [])
        say(f"[Sets] Gear Sets: {', '.join(nsets) or 'none'} | Filigree Sets: {', '.join(fsets) or 'none'}")
    elif low.startswith(("!craft ", "/craft ")):
        toks = say_text.split()[1:]
        if len(toks) < 3 or not toks[1].isdigit():
            say("[Cannith Crafting] Usage: !craft <slot> <ml> <prefix> [suffix] [extra]")
        else:
            slot_k, ml_v = toks[0], int(toks[1])
            pfx = toks[2]
            sfx = toks[3] if len(toks) > 3 else ""
            ext = toks[4] if len(toks) > 4 else ""
            ok, msg, pkts = combat_st.craft_cannith_gear(session, slot_k, ml_v, pfx, sfx, ext)
            replies.extend(pkts) if pkts else say(msg)
            if ok:
                handler._persist_character_meta(session, combat_st)
                handler._persist_inventory(session, combat_st)
    elif low in ("!doors", "/doors"):
        from .world_portals import list_zone_doors

        doors = list_zone_doors(combat_st.spawn_names, combat_st.zone_slug)
        if not doors:
            say(f"[Doors] No walk-up doors indexed in {combat_st.zone_slug}.")
        else:
            say("[Doors] " + " | ".join(f"{d['name']} -> {d['dest_slug']}" for d in doors[:10]))
    elif low in ("!iconic", "/iconic"):
        from .live_rules import EPIC_XP_TABLE, ICONIC_RACES

        if combat_st.level < 15:
            combat_st.xp = max(combat_st.xp, EPIC_XP_TABLE[14])
            combat_st.check_level_ups()
            combat_st.gold += 5000
            if session.zone_transfer is not None:
                update_roster_progress(session.zone_transfer.char_iid, combat_st.level, combat_st.xp, combat_st.gold)
            replies.append(combat_st.build_player_stats_sync_packet(session))
            say(f"[Iconic] Advanced to Level {combat_st.level} with +5000 gp starter grant! Iconic races: {', '.join(sorted(ICONIC_RACES)[:5])}...")
        else:
            say(f"[Iconic] Already Level {combat_st.level}.")
    elif low == "!reaper" or low.startswith(("!reaper ", "/reaper ")):
        from .enhancement_engine import REAPER_TREES, reaper_points_spent
        from .live_rules import reaper_hp_bonus

        arg = say_text.split(None, 1)[1].strip() if len(say_text.split(None, 1)) > 1 else ""
        alow = arg.lower()
        if alow == "trees":
            for tname, nodes in REAPER_TREES.items():
                say(f"[Reaper:{tname}] " + ", ".join(f"{n.key} ({n.description})" for n in nodes))
        elif alow.startswith("train "):
            ok, _msg, pkts = combat_st.train_reaper_node(session, arg[6:].strip())
            if pkts:
                replies.extend(pkts)
            else:
                say(_msg)
            if ok:
                handler._persist_character_meta(session, combat_st)
        elif alow == "reset":
            replies.extend(combat_st.reset_reaper_trees(session))
            handler._persist_character_meta(session, combat_st)
        else:
            spent = reaper_points_spent(combat_st.trained_reaper_nodes)
            say(
                f"[Reaper] {combat_st.reaper_xp} RXP | {spent}/{combat_st.reaper_points} Reaper Point(s) spent | "
                f"+{reaper_hp_bonus(combat_st.reaper_points)} Reaper HP bonus | Use !reaper trees | !reaper train <node> | !reaper reset"
            )
    elif low in ("!enh", "/enh", "!destiny", "/destiny") or low.startswith(("!enh ", "/enh ", "!destiny ", "/destiny ")):
        from .enhancement_engine import list_epic_destinies, list_trees_for_class, load_enhancement_trees

        parts = say_text.split(None, 1)
        is_dest = low.startswith(("!destiny", "/destiny"))
        arg = parts[1].strip() if len(parts) > 1 else ""
        alow = arg.lower()
        if not arg or alow == "trees":
            trees = list_epic_destinies() if is_dest else list_trees_for_class(combat_st.class_name, include_destinies=False)
            label = "Epic Destinies" if is_dest else "Enhancements"
            say(f"[{label}] {', '.join(trees[:14]) or 'No trees found.'} | Use !enh train <tree> | <node>")
        elif alow.startswith("train "):
            spec = arg[6:].strip()
            if "|" in spec:
                t_q, n_q = (p.strip() for p in spec.split("|", 1))
            else:
                t_q, n_q = "", spec
            ok, msg, pkts = combat_st.train_enhancement_node(session, t_q, n_q)
            if pkts:
                replies.extend(pkts)
            else:
                say(msg)
            if ok:
                handler._persist_character_meta(session, combat_st)
        else:
            trees = load_enhancement_trees()
            match = next((t for t in trees if arg.lower() in t.lower()), None)
            if match is None:
                say(f"[Enh] Tree {arg!r} not found.")
            else:
                nodes = trees[match][:8]
                say(f"[{match}] " + " | ".join(f"{n.name} (T{n.tier}, {n.cost_per_rank}pt, min {n.min_spent})" for n in nodes))
    elif low.startswith(("!augment ", "/augment ")):
        rest = say_text.split(None, 1)[1].strip()
        if "|" in rest:
            sk, aq = (p.strip() for p in rest.split("|", 1))
        else:
            sk, aq = "weapon1", rest
        ok, msg, pkts = combat_st.slot_augment(session, sk, aq)
        replies.extend(pkts) if pkts else say(msg)
        if ok:
            handler._persist_character_meta(session, combat_st)
    elif low in ("!tr", "/tr", "!etr", "/etr"):
        kind = "epic" if low in ("!etr", "/etr") else "heroic"
        ok, msg, pkts = combat_st.perform_reincarnation(session, kind=kind)
        if pkts:
            replies.extend(pkts)
        else:
            say(msg)
        if ok:
            if session.zone_transfer is not None:
                update_roster_progress(session.zone_transfer.char_iid, combat_st.level, combat_st.xp, combat_st.gold)
            handler._persist_character_meta(session, combat_st)
    elif low == "!hire" or low.startswith(("!hire ", "/hire ")):
        from .hireling import summon_hireling

        q = say_text.split(None, 1)[1].strip() if len(say_text.split(None, 1)) > 1 else ""
        h = summon_hireling(q)
        combat_st.active_hireling = h
        say(f"[Hireling] Summoned {h.name} (Lv{h.level} {h.class_name}, {h.role}, HP {h.max_hp}, SP {h.max_sp}).")
    elif low in ("!dismiss", "/dismiss"):
        combat_st.active_hireling = None
        say("[Hireling] Dismissed your hireling.")
    elif low in ("!populate", "/populate"):
        from .dungeon_populator import populate_combat_state_encounters

        pop = populate_combat_state_encounters(combat_st, theme_hint=combat_st.zone_slug)
        say(f"[Dungeon] Populated {len(pop['monsters'])} {pop['theme']} foe(s), boss '{pop['boss']}', shrine, lever, & treasure chest.")
    elif low in ("!party", "/party"):
        from .coop_world import party_status_lines

        for ln in party_status_lines(handler.sessions_by_id.values(), session):
            say(ln)
    elif low in ("!healparty", "/healparty"):
        from .coop_world import cast_party_heal

        p_pkts, p_sum = cast_party_heal(
            handler.sessions_by_id.values(), session, max(20, 15 + combat_st.level * 6), spell_label="Mass Cure"
        )
        if p_pkts:
            handler.coop_outbound.extend(p_pkts)
            say("[Party Heal] Healed: " + ", ".join(p_sum))
        else:
            say("[Party Heal] No injured party members in range.")
    elif low in ("!favor", "/favor"):
        if not combat_st.patron_favor:
            say("[Favor] No patron favor earned yet. Complete quests to earn favor!")
        else:
            lines = ", ".join(f"{p}: {v}" for p, v in sorted(combat_st.patron_favor.items()))
            say(f"[Favor] Total {sum(combat_st.patron_favor.values())} | {lines}")
    elif low in ("!bind", "/bind"):
        combat_st.bind_zone = combat_st.zone_slug
        handler._persist_character_meta(session, combat_st)
        say(f"[Spirit Binder] Bound your soul to {combat_st.zone_slug.replace('_', ' ').title()}.")
    elif low in ("!loot", "/loot"):
        piid = session.zone_transfer.char_iid if session.zone_transfer is not None else b"\x00" * 8
        replies.extend(combat_st.loot_all_dynamic_chest(session, piid))
        handler._persist_inventory(session, combat_st)
    elif low == "!spawn" or low.startswith(("!spawn ", "/spawn ")):
        parts = say_text.split(None, 1)
        mname = parts[1].strip() if len(parts) > 1 else "Sahuagin Warrior"
        mob = combat_st.spawn_practice_monster(session, mname)
        say(
            f"[Spawn] Summoned {mob.name} ({mob.creature_type}, HP {mob.max_hp}, AC {mob.ac}"
            + (f", DR {mob.dr}/{mob.dr_bypass}" if mob.dr else "")
            + ")."
        )
    elif low.startswith(("!startquest ", "/startquest ")):
        from .quest_engine import find_reconstructed_quest

        qname = say_text.split(None, 1)[1].strip()
        spec = find_reconstructed_quest(qname)
        if spec is None:
            say(f"[Quest] Could not find quest matching {qname!r}.")
        else:
            replies.extend(handler._start_reconstructed_quest(session, combat_st, spec, auto_populate=True))
    elif low in ("!questlog", "/questlog"):
        if getattr(session, "reconstructed_quest", None) is not None:
            for ln in session.reconstructed_quest.status_lines():
                say(ln)
        if session.zone_transfer is not None:
            from .ddo_login_flow import load_character_quests
            from .quest_rewards import QUEST_BY_DID

            qrows = load_character_quests(session.zone_transfer.char_iid)
            if qrows:
                st_names = {0: "Invalid", 1: "Underway", 2: "Failed", 3: "Completed"}
                for qdid, row in qrows.items():
                    qspec = QUEST_BY_DID.get(qdid)
                    qlabel = qspec.name if qspec else f"Quest 0x{qdid:08X}"
                    say(f"  - {qlabel}: {st_names.get(row['status'], '?')} (completions: {row['completions']})")
            elif getattr(session, "reconstructed_quest", None) is None:
                say("[Quest Log] No quests recorded yet. Try !startquest Misery's Peak or talk to a quest giver!")
    elif low == "!mark" or low.startswith("!mark "):
        note = say_text[5:].strip() or "mark"
        if handler.marker_writer is not None:
            handler.marker_writer(note)
        if not handler.quiet:
            print(f"  [MARK] {note}")
        say(f"[Offline] Marked the capture log: {note}")
    elif low in ("!shop", "!repair", "/repair") or low.startswith(("!buy ", "!sell ")):
        replies.extend(handler._vendor_command(session, combat_st, say_text))
    elif (
        low in ("!bank", "/bank", "!bank open", "/bank open", "!sharedbank", "/sharedbank")
        or low.startswith(("!deposit ", "/deposit ", "!withdraw ", "/withdraw ", "!sdeposit ", "/sdeposit ", "!swithdraw ", "/swithdraw "))
    ):
        replies.extend(handler._bank_command(session, combat_st, say_text))
    elif low in ("!reward", "/reward") and session.zone_transfer is not None:
        from .ddo_login_flow import load_character_quests
        from .quest_rewards import QUEST_STATUS_COMPLETED, build_reward_offer, lookup_quest_spec
        from .world_combat import pack_combat_sub_objects

        opened = False
        for qdid, qrow in load_character_quests(session.zone_transfer.char_iid).items():
            if qrow["status"] == QUEST_STATUS_COMPLETED and not qrow["reward_claimed"]:
                qspec = lookup_quest_spec(qdid)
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
    elif low in ("!levelup", "/levelup") or low.startswith(("!levelup ", "/levelup ")):
        cls_arg = say_text.split(None, 1)[1].strip() if len(say_text.split(None, 1)) > 1 else None
        advanced = combat_st.check_level_ups(target_class=cls_arg)
        if advanced and session.zone_transfer is not None:
            update_roster_progress(session.zone_transfer.char_iid, combat_st.level, combat_st.xp, combat_st.gold)
            handler._persist_character_meta(session, combat_st)
            replies.append(combat_st.build_player_stats_sync_packet(session))
        say(f"[Trainer] {combat_st.level_up_summary()} ({combat_st.class_split_display()})")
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
        if getattr(session, "reconstructed_quest", None) is not None:
            for ln in session.reconstructed_quest.status_lines():
                say(ln)
        elif session.quest_runner is not None:
            say(f"[Quest] {session.quest_runner.status()}")
        else:
            say(f"[Quest] No active scripted quest in {combat_st.zone_slug}. Try !startquest <name>.")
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
    elif low in ("!spellbook", "/spellbook", "!spells", "/spells") or low.startswith(("!spellbook ", "/spellbook ", "!spells ", "/spells ")):
        from .spellbook_engine import load_class_spellbook

        arg = say_text.split(None, 1)[1].strip() if len(say_text.split(None, 1)) > 1 else ""
        sb = combat_st.spellbook_dict()
        if not sb["has_caster"]:
            say(f"[Spellbook] {combat_st.class_split_display()} has no spellcasting classes.")
        elif arg.isdigit():
            want_lvl = int(arg)
            for cname in sb["classes"]:
                sc = load_class_spellbook(cname)
                if sc is None:
                    continue
                at_lvl = [s.name for s in sc.spells if s.spell_level == want_lvl]
                say(f"[{cname} Lv{want_lvl} Spells ({len(at_lvl)})] " + (", ".join(at_lvl[:16]) or "None"))
        else:
            swap_state = "READY (Hub/Shrine)" if combat_st.can_swap_spells() else "LOCKED (Rest at a Shrine or hub)"
            say(f"[Spellbook] Swapping: {swap_state}")
            for cname, info in sb["classes"].items():
                slots_txt = ", ".join(f"L{k}:{v}" for k, v in info["slots"].items()) or "none"
                prep_txt = ", ".join(info["prepared_spells"][:10]) or "none"
                say(
                    f"  {cname} (Lv{info['class_level']}, {info['casting_stat']} {info['casting_stat_score']}, DC {info['base_spell_dc']}+L) | "
                    f"Slots [{slots_txt}] | Known {info['known_count']}/{info['total_class_spells']} | Prepared: {prep_txt}"
                )
    elif low.startswith(("!prepare ", "/prepare ")):
        rest = say_text.split(None, 1)[1].strip()
        if "|" in rest:
            cls_q, sp_q = (p.strip() for p in rest.split("|", 1))
        else:
            cls_q, sp_q = None, rest
        ok, msg, pkts = combat_st.prepare_spell(session, sp_q, class_name=cls_q)
        replies.extend(pkts) if pkts else say(msg)
        if ok:
            handler._persist_character_meta(session, combat_st)
    elif low.startswith(("!unprepare ", "/unprepare ")):
        rest = say_text.split(None, 1)[1].strip()
        if "|" in rest:
            cls_q, sp_q = (p.strip() for p in rest.split("|", 1))
        else:
            cls_q, sp_q = None, rest
        ok, msg, pkts = combat_st.unprepare_spell(session, sp_q, class_name=cls_q)
        replies.extend(pkts) if pkts else say(msg)
        if ok:
            handler._persist_character_meta(session, combat_st)
    elif low.startswith(("!scribe ", "/scribe ")):
        rest = say_text.split(None, 1)[1].strip()
        if "|" in rest:
            cls_q, sp_q = (p.strip() for p in rest.split("|", 1))
        else:
            cls_q, sp_q = None, rest
        ok, msg, pkts = combat_st.scribe_scroll(session, sp_q, class_name=cls_q)
        replies.extend(pkts) if pkts else say(msg)
        if ok:
            handler._persist_character_meta(session, combat_st)
    elif low in ("!help", "/help"):
        say("[Offline] Character: !char | !stats | !saves | !skills | !trainskill | !feats | !trainfeat | !enh | !destiny | !reaper | !levelup [class] | !tr | !etr | !resetap | !iconic")
        say("[Offline] Spells & Combat: !spellbook [lvl] | !prepare | !unprepare | !scribe | !pa | !precision | !block | !stance | !sneak | !defensive | !meta | !cleave | !trip | !sunder | !stun | !buffs | !rest | !hire | !dismiss | !party | !healparty")
        say("[Offline] Gear & Bank: !inv | !equip | !unequip | !augment | !filigree | !sets | !craft | !sort | !loot | !bank | !sharedbank | !deposit | !withdraw | !sdeposit | !swithdraw | !shop | !buy | !sell | !repair")
        say("[Offline] Quests & World: !difficulty | !quest | !startquest | !questlog | !favor | !reward | !claim | !populate | !doors | !bind | !places | !spawn | !tp <zone> | !zones")
    elif low in ("!zones", "/zones"):
        say(
            "[Zones] !tp shore | grotto | korthos | heyton | storehouse | crystal | collaborator | sahuagin | "
            "harbor | marketplace | jorasco | kundarak | cannith | deneith | phiarlan | inspired | gatekeepers | hall"
        )
    return replies

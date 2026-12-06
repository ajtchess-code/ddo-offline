"""Structured catalog of missing DDO live packet captures, synced with GitHub.

Used by both the standalone Windows DDO Capture Helper (`DDO-Capture-Helper.exe`) and
`python -m ddo_offline capture`. Tasks are organized into clear gameplay categories
(spells, weapons, quests, puzzles, difficulties, NPC dialogue, leveling, enhancements,
skills, inventory/vendors/bank, and public areas) and synced directly with
`ajtchess-code/ddo-captures/tasks/capture_tasks.json`.
"""

from __future__ import annotations

import base64
import datetime
import json
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

DEFAULT_DATA_FILE = Path(__file__).resolve().parent.parent / "data" / "capture_tasks.json"
DEFAULT_CAPTURES_REPO = "ajtchess-code/ddo-captures"
DEFAULT_ENGINE_REPO = "ajtchess-code/ddo-offline"
REMOTE_TASKS_PATH = "tasks/capture_tasks.json"
USER_AGENT = "ddo-capture-helper"


@dataclass
class CaptureTask:
    id: str
    category: str
    title: str
    instructions: str
    priority: str = "medium"  # "high", "medium", "low"
    tags: list[str] = field(default_factory=list)
    status: str = "missing"  # "missing" or "done"
    session: str = ""
    completed_at: str = ""


def _t(
    tid: str,
    category: str,
    title: str,
    instructions: str,
    priority: str = "medium",
    tags: tuple[str, ...] = (),
    status: str = "missing",
    session: str = "",
) -> CaptureTask:
    return CaptureTask(
        id=tid,
        category=category,
        title=title,
        instructions=instructions,
        priority=priority,
        tags=list(tags),
        status=status,
        session=session,
    )


def default_capture_tasks() -> list[CaptureTask]:
    """Build the full categorized catalog of DDO live capture tasks."""
    tasks: list[CaptureTask] = []

    # 1. Spells — Cast & Buffs
    c = "Spells - Cast & Buffs"
    buff_spells = [
        ("mage_armor", "Cast Mage Armor", "Cast Mage Armor on yourself, wait 5 seconds for the buff icon to appear, then stop.", "high"),
        ("shield", "Cast Shield", "Cast Shield on yourself and wait 5 seconds so the buff icon and duration update.", "high"),
        ("shield_of_faith", "Cast Shield of Faith", "Cast Shield of Faith on yourself (or an ally) and wait 5 seconds.", "medium"),
        ("barkskin", "Cast Barkskin", "Cast Barkskin on yourself and wait 5 seconds.", "medium"),
        ("blur", "Cast Blur", "Cast Blur on yourself so the visual concealment effect and buff icon are captured.", "high"),
        ("displacement", "Cast Displacement", "Cast Displacement on yourself and wait 5 seconds.", "medium"),
        ("haste", "Cast Haste", "Cast Haste, run forward for 5 seconds to capture the speed boost, then stand still.", "high"),
        ("heroism", "Cast Heroism", "Cast Heroism (or Greater Heroism) on yourself and wait 5 seconds.", "high"),
        ("bless", "Cast Bless", "Cast Bless on yourself / party and wait 5 seconds.", "medium"),
        ("bulls_strength", "Cast Bull's Strength", "Cast Bull's Strength on yourself so the STR stat increase packet is recorded.", "high"),
        ("jump", "Cast Jump", "Cast Jump on yourself and jump twice to capture the Jump skill & physics change.", "medium"),
        ("feather_fall", "Cast Feather Fall", "Cast Feather Fall and jump off a ledge to record slow-fall physics.", "medium"),
        ("resist_energy", "Cast Resist Energy (choose element)", "Cast Resist Energy, pick Fire (or any element) from the radial menu, and wait 5 seconds.", "high"),
        ("protection_from_energy", "Cast Protection from Energy", "Cast Protection from Energy on yourself and take 1 hit of that element if possible.", "medium"),
        ("cure_light_self", "Cast Cure Light Wounds on self", "Take a bit of damage, then cast Cure Light Wounds on yourself.", "high"),
        ("cure_light_ally", "Cast Cure Light Wounds on another player/hireling", "Target a hurt hireling or party member and cast Cure Light Wounds on them.", "high"),
        ("remove_curse", "Cast Remove Curse or Lesser Restoration", "Cast Lesser Restoration or Remove Curse on yourself.", "low"),
        ("raise_dead", "Cast Raise Dead / Resurrection on dead ally", "Target a dead party member/hireling and cast Raise Dead or Resurrection.", "medium"),
    ]
    for slug, title, instr, prio in buff_spells:
        tasks.append(_t(f"spell_buff_{slug}", c, title, instr, prio, ("spell", "buff")))

    # 2. Spells — Damage & Crowd Control NPCs
    c = "Spells - Damage & CC NPCs"
    dmg_spells = [
        ("magic_missile", "Damage an NPC with Magic Missile", "Target a monster and cast Magic Missile. Drop a marker right before casting.", "high"),
        ("burning_hands", "Damage an NPC with Burning Hands (AoE)", "Stand near 1-3 monsters and cast Burning Hands to record cone AoE + Reflex saves.", "high"),
        ("fireball", "Damage NPCs with Fireball (AoE)", "Cast Fireball into a group of monsters to capture AoE projectile + Reflex saves.", "high"),
        ("acid_splash", "Damage an NPC with Acid Splash", "Target a monster and cast Acid Splash.", "medium"),
        ("acid_blast", "Damage NPCs with Acid Blast (AoE)", "Cast Acid Blast into 2+ monsters.", "medium"),
        ("shocking_grasp", "Damage an NPC with Shocking Grasp (touch)", "Walk up to a monster and cast Shocking Grasp.", "medium"),
        ("lightning_bolt", "Damage NPCs with Lightning Bolt (line)", "Line up 1-2 monsters and cast Lightning Bolt.", "medium"),
        ("ray_of_frost", "Damage an NPC with Ray of Frost", "Target a monster and cast Ray of Frost.", "medium"),
        ("scorching_ray", "Damage an NPC with Scorching Ray", "Target a monster and cast Scorching Ray.", "medium"),
        ("cone_of_cold", "Damage NPCs with Cone of Cold", "Cast Cone of Cold at a group of monsters.", "medium"),
        ("nimbus_of_light", "Damage an NPC with Nimbus of Light", "Target a monster and cast Nimbus of Light (Cleric/FvS).", "medium"),
        ("searing_light", "Damage an NPC with Searing Light", "Target a monster (ideally undead) and cast Searing Light.", "medium"),
        ("inflict_light", "Damage an NPC with Inflict Light Wounds", "Target a monster and cast Inflict Light Wounds.", "low"),
        ("soundburst", "Stun NPCs with Soundburst", "Cast Soundburst on 1-3 monsters to capture Fortitude save + Stunned status.", "high"),
        ("web", "Immobilize NPCs with Web", "Cast Web under 1-3 monsters to capture ground AoE + Webbed status.", "high"),
        ("hold_person", "Paralyze an NPC with Hold Person", "Target a humanoid monster and cast Hold Person to capture Will save + Held state.", "high"),
        ("glitterdust", "Blind NPCs with Glitterdust", "Cast Glitterdust on monsters to capture Blinded status effect.", "medium"),
        ("color_spray", "CC NPCs with Color Spray", "Cast Color Spray on nearby monsters.", "low"),
    ]
    for slug, title, instr, prio in dmg_spells:
        tasks.append(_t(f"spell_dmg_{slug}", c, title, instr, prio, ("spell", "damage", "combat")))

    # 3. Weapons — Attacks & Damage NPCs
    c = "Weapons - Attacks & Damage NPCs"
    weapons = [
        ("longsword", "Attack & damage an NPC with Longsword", "Equip a Longsword, swing at empty air 3 times, then attack and damage a monster.", "high"),
        ("greatsword", "Attack & damage an NPC with Greatsword (2H)", "Equip a Greatsword, swing 3 times, then attack and damage a monster.", "high"),
        ("shortsword", "Attack & damage an NPC with Shortsword", "Equip a Shortsword and attack/damage a monster.", "medium"),
        ("dagger", "Attack & damage an NPC with Dagger", "Equip a Dagger and attack/damage a monster.", "medium"),
        ("rapier", "Attack & damage an NPC with Rapier", "Equip a Rapier and attack/damage a monster.", "medium"),
        ("quarterstaff", "Attack & damage an NPC with Quarterstaff", "Equip a Quarterstaff and attack/damage a monster.", "medium"),
        ("battleaxe", "Attack & damage an NPC with Battleaxe", "Equip a Battleaxe and attack/damage a monster.", "medium"),
        ("greataxe", "Attack & damage an NPC with Greataxe (2H)", "Equip a Greataxe and attack/damage a monster.", "high"),
        ("warhammer", "Attack & damage an NPC with Warhammer", "Equip a Warhammer and attack/damage a monster.", "medium"),
        ("maul", "Attack & damage an NPC with Maul (2H)", "Equip a Maul and attack/damage a monster.", "medium"),
        ("club", "Attack & damage an NPC with Club / Sceptre", "Equip a Club or Sceptre and attack/damage a monster.", "low"),
        ("mace", "Attack & damage an NPC with Light/Heavy Mace", "Equip a Mace and attack/damage a monster.", "low"),
        ("scimitar", "Attack & damage an NPC with Scimitar / Falchion", "Equip a Scimitar or Falchion and attack/damage a monster.", "low"),
        ("khopesh", "Attack & damage an NPC with Khopesh / Bastard Sword", "Equip a Khopesh or Bastard Sword and attack/damage a monster.", "low"),
        ("longbow", "Shoot & damage an NPC with Longbow", "Equip a Longbow + Arrows, fire 3 shots at a monster to capture bow animation & ammo use.", "high"),
        ("shortbow", "Shoot & damage an NPC with Shortbow", "Equip a Shortbow + Arrows and shoot/damage a monster.", "high"),
        ("crossbow", "Shoot & damage an NPC with Light/Heavy Crossbow", "Equip a Crossbow + Bolts and shoot/damage a monster.", "high"),
        ("repeating_crossbow", "Shoot & damage an NPC with Repeating Crossbow", "Equip a Repeating Crossbow + Bolts and fire 3 bursts at a monster.", "high"),
        ("throwing_weapon", "Throw & damage an NPC with Throwing Axe/Dagger", "Equip a Throwing Dagger or Axe and throw it at a monster.", "medium"),
        ("unarmed_handwraps", "Attack & damage an NPC Unarmed / with Handwraps", "Equip Handwraps (or unequip weapons) and punch/damage a monster.", "high"),
        ("two_weapon_fighting", "Attack & damage an NPC with Two-Weapon Fighting", "Equip a weapon in both Main Hand and Off Hand and attack a monster.", "high"),
        ("tactical_feats", "Use Shield Bash, Cleave, Trip & Sunder on an NPC", "Activate Trip, Sunder, Cleave, or Shield Bash against a monster.", "high"),
    ]
    for slug, title, instr, prio in weapons:
        tasks.append(_t(f"weapon_{slug}", c, title, instr, prio, ("weapon", "combat")))

    # 4. Quests — Walkthroughs & Exploration
    c = "Quests - Walkthroughs"
    quests = [
        ("the_grotto", "Walk & complete The Grotto", "Full walkthrough of The Grotto tutorial dungeon with Jeets and Cellimas.", "medium", "done", "2026-12-03_1510_live"),
        ("heytons_rest", "Walk & complete Heyton's Rest", "Full walkthrough of Heyton's Rest including shrine, levers, and end chest.", "medium", "done", "2026-12-04_144844_live_e5ea6523"),
        ("storehouses_secret", "Walk & complete The Storehouse's Secret", "Full walkthrough of The Storehouse's Secret including the tile puzzle and end fight.", "medium", "done", "2026-12-02_1831_decode"),
        ("cannith_crystal", "Walk & complete The Cannith Crystal", "Full walkthrough of The Cannith Crystal defending the crystal and looting chest.", "medium", "done", "2026-12-02_1831_decode"),
        ("the_collaborator", "Walk & complete The Collaborator", "Talk to Jacoby Drexelhand in Wavecrest Tavern, defend the tavern, and finish.", "high", "missing", ""),
        ("redemption", "Walk & complete Redemption", "Enter Abandoned Cannith Manufactury, rescue Heyton, and turn in to Ursa.", "high", "missing", ""),
        ("stopping_sahuagin", "Walk & complete Stopping the Sahuagin", "Walk through Korthos wilderness to Sahuagin dungeon and complete it.", "high", "missing", ""),
        ("necromancers_doom", "Walk & complete Necromancer's Doom", "Enter Necromancer's Doom on Korthos Island, explore all rooms, and complete.", "high", "missing", ""),
        ("sacrifices", "Walk & complete Sacrifices", "Enter Sacrifices on Korthos Island, explore all rooms, and complete.", "high", "missing", ""),
        ("miserys_peak", "Walk & complete Misery's Peak", "Full walkthrough of Misery's Peak (all rooms, levers, dragon encounter, end chest).", "high", "missing", ""),
        ("information_is_key", "Walk & complete Information is Key (Harbor)", "Accept in The Harbor, walk every room, solve levers, and complete.", "high", "missing", ""),
        ("haverdasher", "Walk & complete Haverdasher (Harbor)", "Accept from Haverdasher in The Harbor, clear scorpions, loot chest, turn in.", "high", "missing", ""),
        ("bringing_the_light", "Walk & complete Bringing the Light (Harbor)", "Enter from Leaky Dinghy tavern, explore every room, and complete.", "medium", "missing", ""),
        ("durks_got_a_secret", "Walk & complete Durk's Got a Secret (Harbor)", "Explore sewers, kill Muck if spawned, defeat brothers, complete.", "medium", "missing", ""),
        ("garrisons_missing_pack", "Walk & complete Garrison's Missing Pack (Harbor)", "Explore kobold caves, find pack, defeat boss, complete.", "medium", "missing", ""),
        ("baudry_chain", "Walk & complete Baudry Cartamon chain (Harbor)", "Run Protect Baudry's Interests / Stop Hazadill's Shipment / Retrieve the Stolen Goods.", "medium", "missing", ""),
        ("waterworks_part1", "Walk & complete Waterworks Part 1 (Venn's Trail)", "Enter Waterworks from Harbor, explore all corridors, rescue Arlos.", "medium", "missing", ""),
        ("swiped_signet", "Walk & complete The Swiped Signet (Marketplace)", "Enter from Marketplace, complete traps/puzzles and boss.", "low", "missing", ""),
    ]
    for slug, title, instr, prio, st, sess in quests:
        tasks.append(_t(f"quest_walk_{slug}", c, title, instr, prio, ("quest", "walkthrough"), st, sess))

    # 5. Quests — Puzzles, Traps & Interactables
    c = "Quests - Puzzles, Traps & Objects"
    puzzles = [
        ("storehouse_tile_puzzle", "Solve the floor-tile puzzle in The Storehouse's Secret", "Start capture before the floor puzzle in The Storehouse's Secret, step/click tiles until solved.", "high"),
        ("grotto_secret_door_lever", "Open secret door & pull levers in The Grotto", "Search the secret door, pull the bridge/gate levers, and open the locked door.", "medium"),
        ("heytons_shrine_levers", "Use levers & Rest Shrine in Heyton's Rest", "Pull levers, rest at the Rest Shrine (wait for full rest bar), and open the end chest.", "medium"),
        ("miserys_peak_puzzle", "Do the levers & crystal room in Misery's Peak", "Use every rune/lever in Misery's Peak and capture the barrier opening.", "high"),
        ("info_is_key_levers", "Solve the lever puzzle in Information is Key", "Pull each lever in Information is Key and drop a marker before each pull.", "high"),
        ("swiped_signet_puzzle", "Solve the floor puzzle in The Swiped Signet", "Click/rotate each puzzle tile in The Swiped Signet until the door unlocks.", "medium"),
        ("waterworks_trap_disarm", "Trigger & disarm a trap in Waterworks (or Grotto)", "Walk into a trap once to capture trap damage, then Search & Disable Device the control box.", "high"),
        ("chest_unlock_and_loot", "Pick a locked chest & loot all items", "Use Open Lock on a locked chest, open it, and take items one by one.", "high"),
        ("breakables_barrels", "Smash breakable barrels & crates", "Break 5 crates/barrels in a dungeon to capture breakable death & loot drop packets.", "medium"),
        ("rest_and_res_shrine", "Use a Rest Shrine and a Resurrection Shrine", "Rest at a Rest Shrine; if dead, use a Resurrection Shrine to capture revive packets.", "medium"),
        ("collectible_node", "Harvest a Mushroom / Bookshelf / Adventurer's Pack", "Click 2-3 collectible nodes in a quest to record collectible creation & pickup.", "medium"),
        ("underwater_lever", "Swim underwater and pull a submerged lever", "Dive underwater, pull a submerged lever or swim through a tunnel, then surface.", "low"),
    ]
    for slug, title, instr, prio in puzzles:
        tasks.append(_t(f"puzzle_{slug}", c, title, instr, prio, ("puzzle", "trap", "object")))

    # 6. Quest Difficulties — Elite & Reaper
    c = "Quest Difficulties - Elite & Reaper"
    diffs = [
        ("heytons_casual", "Enter & complete Heyton's Rest on Casual", "Open quest entrance UI, select Casual difficulty, enter, kill 1+ mob, and complete.", "medium"),
        ("heytons_normal", "Enter & complete Heyton's Rest on Normal", "Open quest entrance UI, select Normal difficulty, enter, and complete.", "medium"),
        ("heytons_hard", "Enter & complete Heyton's Rest on Hard", "Open quest entrance UI, select Hard difficulty, enter, and complete.", "high"),
        ("heytons_elite", "Enter & complete Heyton's Rest on Elite", "Open quest entrance UI, select Elite difficulty, enter, kill mobs, and complete.", "high"),
        ("heytons_r1", "Do Heyton's Rest on Reaper Difficulty 1 (R1)", "Select Reaper 1 skull at Heyton's Rest entrance, enter, fight a Reaper if spawned, and complete.", "high"),
        ("cannith_elite", "Do The Cannith Crystal on Elite difficulty", "Select Elite at The Cannith Crystal entrance, enter, and complete.", "high"),
        ("cannith_r1", "Do The Cannith Crystal on Reaper Difficulty 1 (R1)", "Select Reaper 1 skull at The Cannith Crystal entrance, enter, and complete.", "high"),
        ("storehouse_elite", "Do The Storehouse's Secret on Elite difficulty", "Select Elite at The Storehouse's Secret entrance, enter, and complete.", "medium"),
        ("storehouse_r1", "Do The Storehouse's Secret on Reaper Difficulty 1 (R1)", "Select Reaper 1 skull at The Storehouse's Secret entrance, enter, and complete.", "high"),
        ("info_key_elite", "Do Information is Key on Elite difficulty", "Select Elite at Information is Key (Harbor) entrance, enter, and complete.", "medium"),
        ("info_key_r1", "Do Information is Key on Reaper Difficulty 1 (R1)", "Select Reaper 1 skull at Information is Key entrance, enter, and complete.", "high"),
        ("haverdasher_r1", "Do Haverdasher on Reaper Difficulty 1 (R1)", "Select Reaper 1 skull at Haverdasher entrance, kill scorpions + Reaper, and complete.", "high"),
        ("haverdasher_r2_r4", "Do Haverdasher on Reaper 2 or Reaper 4", "Select Reaper 2 (or 4) skulls at Haverdasher to compare skull-count RPC payload.", "medium"),
        ("reaper_point_spend", "Spend a Reaper Point in a Reaper Tree", "Talk to the Reaper Enhancement NPC in Hall of Heroes, open Reaper trees, and spend 1 point.", "high"),
    ]
    for slug, title, instr, prio in diffs:
        tasks.append(_t(f"diff_{slug}", c, title, instr, prio, ("difficulty", "elite", "reaper")))

    # 7. NPC Dialogue & Area Options
    c = "NPC Dialogue & Area Options"
    npcs = [
        ("jeets_shore", "Select all options with Jeets Shimis (Shipwreck Shore)", "Talk through Jeets Shimis' beach dialogue and starter weapon selection.", "medium", "done", "2026-12-03_1510_live"),
        ("baldar_cannith", "Accept & turn in The Cannith Crystal at Baldar the Bold", "Talk to Baldar in Korthos Village, accept quest, and claim end-reward.", "medium", "done", "2026-12-02_1831_decode"),
        ("linus_storehouse", "Accept & turn in Storehouse's Secret at Linus Weir", "Talk to Linus Weir in Korthos Village, accept quest, and claim end-reward.", "medium", "done", "2026-12-02_1831_decode"),
        ("kaja_heytons", "Accept & turn in Heyton's Rest at Kaja Bauerdatter", "Talk to Kaja Bauerdatter in Korthos Village, accept quest, and claim end-reward.", "medium", "done", "2026-12-02_1831_decode"),
        ("cellimas_grotto", "Select alternate dialogue options with Cellimas (The Grotto)", "Talk to Cellimas in The Grotto and try lore/question branches before continuing.", "medium", "missing", ""),
        ("jacoby_wavecrest", "Talk to Jacoby Drexelhand in Wavecrest Tavern", "Select all dialogue options with Jacoby Drexelhand before and after The Collaborator.", "high", "missing", ""),
        ("sigmund_ursa", "Talk to Sigmund Bauerson & Ursa (Korthos Village)", "Accept & turn in Redemption and Stopping the Sahuagin with Sigmund / Ursa.", "high", "missing", ""),
        ("valen_sail_harbor", "Talk to First Mate Valen to sail Korthos -> Harbor", "Click First Mate Valen on Korthos docks and choose to travel to Stormreach Harbor.", "high", "missing", ""),
        ("spirit_binder", "Bind your soul at a Spirit Binder", "Talk to any Spirit Binder (e.g. Wavecrest Tavern or Harbor) and choose 'Bind my soul here'.", "high", "missing", ""),
        ("tavern_barkeep", "Talk to a Tavern Barkeep & buy food/drink", "Talk to a tavern bartender, browse food/drink, buy one, and eat/drink it.", "medium", "missing", ""),
        ("fred_feat_swap", "Talk to Fred (Mind Flayer) in House Jorasco", "Talk to Fred in House Jorasco and open the feat exchange dialog (even without swapping).", "medium", "missing", ""),
        ("airship_captain", "Use Guild Airship Captain / Teleporter", "Talk to an Airship Captain or Guild teleporter to board/leave an airship.", "low", "missing", ""),
        ("harbor_quest_givers", "Talk to 3 Harbor quest givers (accept & decline)", "Talk to Haverdasher, Baudry Cartamon, and Guard Jung; test both Decline and Accept options.", "high", "missing", ""),
        ("hireling_vendor", "Buy & summon a Hireling Contract", "Buy a level 1-3 Hireling contract from a vendor, summon them in a quest, and use hotbar commands.", "high", "missing", ""),
    ]
    for slug, title, instr, prio, st, sess in npcs:
        tasks.append(_t(f"npc_{slug}", c, title, instr, prio, ("npc", "dialogue"), st, sess))

    # 8. Classes & Leveling Up
    c = "Classes & Leveling Up"
    classes = [
        ("fighter", "Level Fighter from Level 1 to Level 2", "Speak to a Fighter Trainer with enough XP, pick skills + bonus feat, and complete Level 2.", "high"),
        ("wizard", "Level Wizard from Level 1 to Level 2", "Speak to a Wizard Trainer, pick skills + spells, and complete Level 2.", "high"),
        ("cleric", "Level Cleric from Level 1 to Level 2", "Speak to a Cleric Trainer, pick skills/domain if applicable, and complete Level 2.", "high"),
        ("rogue", "Level Rogue from Level 1 to Level 2", "Speak to a Rogue Trainer, allocate skill points, and complete Level 2.", "high"),
        ("ranger", "Level Ranger from Level 1 to Level 2", "Speak to a Ranger Trainer, allocate skill points, and complete Level 2.", "medium"),
        ("paladin", "Level Paladin from Level 1 to Level 2", "Speak to a Paladin Trainer and complete Level 2.", "medium"),
        ("barbarian", "Level Barbarian from Level 1 to Level 2", "Speak to a Barbarian Trainer and complete Level 2.", "medium"),
        ("bard", "Level Bard from Level 1 to Level 2", "Speak to a Bard Trainer, pick spells + skills, and complete Level 2.", "medium"),
        ("sorcerer", "Level Sorcerer from Level 1 to Level 2", "Speak to a Sorcerer Trainer, pick spells, and complete Level 2.", "medium"),
        ("monk", "Level Monk from Level 1 to Level 2", "Speak to a Monk Trainer, pick martial arts feat, and complete Level 2.", "medium"),
        ("favored_soul", "Level Favored Soul from Level 1 to Level 2", "Speak to a Favored Soul Trainer, pick spells, and complete Level 2.", "low"),
        ("artificer", "Level Artificer from Level 1 to Level 2", "Speak to an Artificer Trainer, pick spells/skills, and complete Level 2.", "low"),
        ("druid", "Level Druid from Level 1 to Level 2", "Speak to a Druid Trainer and complete Level 2.", "low"),
        ("warlock", "Level Warlock from Level 1 to Level 2", "Speak to a Warlock Trainer, pick spells/pact, and complete Level 2.", "low"),
        ("alchemist", "Level Alchemist from Level 1 to Level 2", "Speak to an Alchemist Trainer, pick spells, and complete Level 2.", "low"),
        ("multiclass", "Multiclass into a second class at a Trainer", "Take a level in a different class at a trainer (e.g. Fighter 1 -> Rogue 1).", "high"),
        ("ability_level4", "Level any class from Level 3 to Level 4 (+1 Ability)", "Advance to Level 4 at a trainer and pick a +1 Ability Score increase.", "high"),
        ("epic_20_21", "Level a character from Level 20 to Level 21 (Epic)", "Speak to the Fatespinner / Epic trainer to advance from 20 to 21.", "medium"),
        ("create_iconic", "Create an Iconic Hero (starts Level 15)", "Start capture at Character Select, create any Iconic character, and enter the world.", "high"),
    ]
    for slug, title, instr, prio in classes:
        tasks.append(_t(f"level_{slug}", c, title, instr, prio, ("levelup", "class", "trainer")))

    # 9. Enhancements & Feats
    c = "Enhancements & Feats"
    enhs = [
        ("spend_1ap", "Spend 1 Enhancement Point (Tier 1 Core)", "Open Enhancements (Ctrl+R), click 1 Core or Tier 1 enhancement, and press Accept.", "high"),
        ("spend_multi_ap", "Spend 4+ Enhancement Points in one Accept", "Select 3-4 ranks across a tree, then press Accept once to capture batch AP spending.", "high"),
        ("unlock_tier2", "Spend enough AP to unlock Tier 2/3 rows", "Spend AP to cross the 5 AP / 10 AP tree threshold and pick a Tier 2/3 rank.", "medium"),
        ("reset_tree", "Reset an Enhancement Tree with platinum", "Open Enhancements, click Reset Tree, and confirm the platinum reset.", "high"),
        ("spend_racial_ap", "Spend an Action Point in your Racial Tree", "Open Enhancements, spend 1+ AP in your race tree, and click Accept.", "medium"),
        ("spend_universal_ap", "Spend an Action Point in a Universal Tree", "Select a Universal Tree (e.g. Harper / Inquisitive / Feydark) and spend 1 AP.", "low"),
        ("toggle_stance", "Toggle Power Attack / Combat Expertise / Defensive Stance", "Turn a combat stance ON, wait 3 seconds, then turn it OFF.", "high"),
        ("toggle_metamagic", "Toggle Metamagic feat (Maximize / Empower / Quicken)", "Toggle a Metamagic feat ON, cast 1 spell, then toggle it OFF.", "medium"),
        ("swap_feat_fred", "Swap a feat at Fred (House Jorasco)", "Use a Siberys Dragonshard at Fred to exchange one feat for another.", "low"),
        ("epic_destiny_ap", "Spend 1 Destiny Point in an Epic Destiny tree", "Open Epic Destinies (Ctrl+E), spend 1 point, and press Accept.", "medium"),
    ]
    for slug, title, instr, prio in enhs:
        tasks.append(_t(f"enh_{slug}", c, title, instr, prio, ("enhancements", "ap", "feats")))

    # 10. Skills & Actions
    c = "Skills & Special Actions"
    skills = [
        ("search_secret_door", "Use Search to discover a secret door", "Stand in front of a secret door (e.g. The Grotto) and activate Search.", "high"),
        ("search_trap", "Use Search to discover a trap control box", "Stand near a trap box and activate Search until it appears.", "high"),
        ("disable_device", "Use Disable Device on a trap control box", "Target a found trap box and activate Disable Device through the full progress bar.", "high"),
        ("open_lock", "Use Open Lock on a locked door or chest", "Target a locked door/chest and activate Open Lock through the full progress bar.", "high"),
        ("sneak_hide", "Toggle Sneak (Hide / Move Silently) and walk", "Activate Sneak, walk 10 steps near an enemy, then exit Sneak.", "high"),
        ("tumble", "Use Tumble (block + directional roll)", "Hold Block and press forward/sideways to Tumble 3 times.", "medium"),
        ("intimidate", "Use Intimidate on an NPC monster", "Target a hostile monster and activate Intimidate.", "high"),
        ("bluff", "Use Bluff on an NPC monster", "Target a hostile monster and activate Bluff.", "medium"),
        ("diplomacy", "Use Diplomacy during combat", "While fighting a monster, activate Diplomacy.", "medium"),
        ("umd_scroll_wand", "Use a Scroll or Wand (with Use Magic Device)", "Activate a Cure/Buff scroll or wand from your hotbar.", "high"),
        ("heal_repair_kit", "Use Heal or Repair skill on an incapacitated ally", "Target an incapacitated/warforged ally and use Heal or Repair.", "low"),
        ("bard_song", "Perform a Bard Song (Bardic Inspiration)", "Activate Bardic Inspiration / Fascinate on a Bard.", "medium"),
        ("turn_undead", "Use Turn Undead against skeletons/zombies", "Stand near undead (e.g. Heyton's Rest) and activate Turn Undead.", "medium"),
        ("swim_underwater", "Swim on surface, dive underwater, and resurface", "Jump into Harbor or Korthos water, swim forward, dive under 5 seconds, then climb out.", "medium"),
        ("climb_ladder", "Climb up and down a ladder", "Climb a full ladder up and back down (e.g. Korthos or Harbor).", "medium"),
    ]
    for slug, title, instr, prio in skills:
        tasks.append(_t(f"skill_{slug}", c, title, instr, prio, ("skill", "action")))

    # 11. Inventory, Vendors, Bank & Economy
    c = "Inventory, Vendors & Bank"
    inv = [
        ("move_item_slot", "Move an item between two backpack slots", "Open Inventory (I) and drag one item from slot A to an empty slot B, then back.", "high"),
        ("split_merge_stack", "Split and merge a stack of potions/arrows", "Shift-drag a stack of potions/arrows to split it, then drag them back together.", "high"),
        ("equip_unequip_armor", "Equip and unequip armor, helm, cloak & ring", "Unequip your armor/ring/helm into backpack, wait 2 seconds, then re-equip each.", "high"),
        ("drop_destroy_item", "Destroy / drop an unwanted junk item", "Drag a junk item out of your backpack and confirm Destroy.", "high"),
        ("vendor_buy", "Open a Vendor & buy 1 item", "Talk to any vendor (e.g. Korthos general vendor), open the shop window, and buy 1 item.", "high"),
        ("vendor_sell", "Sell 1 item to a Vendor", "Open a vendor window, switch to Sell, and sell 1 backpack item.", "high"),
        ("vendor_repair", "Repair damaged gear at a Vendor", "Open a vendor window, click Repair All (or repair 1 damaged item).", "high"),
        ("vendor_buyback", "Buyback a recently sold item from a Vendor", "After selling an item, switch to Buyback tab and buy it back.", "medium"),
        ("bank_deposit", "Open Kundarak Bank & deposit 1 item", "Talk to a Bank Teller, open your character bank, and move 1 item from backpack to bank.", "high"),
        ("bank_withdraw", "Withdraw 1 item from Kundarak Bank", "Open your character bank and move 1 item back into your backpack.", "high"),
        ("shared_bank", "Open Shared Bank & deposit/withdraw 1 item", "Open Shared Bank tab, deposit 1 unbound item, then withdraw it.", "medium"),
        ("auction_house", "Open Auction House & search/browse listings", "Talk to an Auctioneer, run 1 search query, and inspect a listing.", "low"),
        ("mail_send_open", "Send and open an in-game Mail", "Open a Mailbox, send a short mail to your own character/alt, and open it.", "low"),
        ("player_trade", "Complete a Player-to-Player Trade", "Initiate trade with another player, place 1 item or gold, accept & confirm.", "medium"),
    ]
    for slug, title, instr, prio in inv:
        tasks.append(_t(f"inv_{slug}", c, title, instr, prio, ("inventory", "vendor", "bank")))

    # 12. Public Areas & Movement
    c = "Public Areas & Movement"
    areas_list = [
        ("korthos_village", "Walk around Korthos Village & enter doors", "Walk around Korthos Village crossing landblocks and entering the tavern/bank.", "medium", "done", "2026-12-04_144844_live_e5ea6523"),
        ("korthos_wilderness", "Explore Korthos Island Wilderness", "Walk through Korthos Island wilderness paths and cross landblocks.", "medium", "done", "2026-12-04_144844_live_e5ea6523"),
        ("harbor", "Walk around Stormreach Harbor", "Walk through The Harbor docks, lighthouse, and gates.", "medium", "done", "2026-12-04_144844_live_e5ea6523"),
        ("marketplace", "Walk around The Marketplace", "Walk through The Marketplace tent, bazaar, and house gates.", "medium", "done", "2026-12-04_144844_live_e5ea6523"),
        ("house_kundarak", "Walk around House Kundarak", "Explore House Kundarak plaza and bank.", "medium", "done", "2026-12-04_144844_live_e5ea6523"),
        ("house_cannith", "Walk around House Cannith", "Explore House Cannith enclave.", "medium", "done", "2026-12-04_144844_live_e5ea6523"),
        ("house_jorasco", "Walk around House Jorasco", "Enter House Jorasco from Marketplace, walk around gardens & Fred.", "high", "missing", ""),
        ("house_deneith", "Walk around House Deneith", "Enter House Deneith from Marketplace, walk around enclave & trainers.", "high", "missing", ""),
        ("house_phiarlan", "Walk around House Phiarlan", "Enter House Phiarlan from Marketplace, walk around theater & enclave.", "high", "missing", ""),
        ("hall_of_heroes", "Walk around Hall of Heroes", "Enter Hall of Heroes, walk both floors and interact with portals.", "high", "missing", ""),
        ("the_twelve", "Walk around The Twelve Enclave", "Enter The Twelve from Marketplace and walk around the tower.", "medium", "missing", ""),
        ("inspired_quarter", "Walk around Inspired Quarter", "Travel to Inspired Quarter from Harbor docks and explore.", "medium", "missing", ""),
        ("fall_die_release", "Take fall damage, die, release & respawn", "Jump from a high ledge to take fall damage; if you die, click Release to respawn.", "high", "missing", ""),
        ("straight_walk_landblock", "Stand 20s, walk straight North 10s, East 10s", "In an open outdoor zone, stand completely still 20s, walk straight North 10s, then East 10s.", "high", "missing", ""),
    ]
    for slug, title, instr, prio, st, sess in areas_list:
        tasks.append(_t(f"area_{slug}", c, title, instr, prio, ("area", "movement"), st, sess))

    # Tasks cleanly covered by the 0%-loss Grotto playthrough capture (2026-12-06)
    grotto_sess = "2026-12-06_150522_grotto-quest-playthrough_fcfc1e4f"
    for tid in (
        "weapon_greataxe",
        "weapon_mace",
        "weapon_longsword",
        "weapon_quarterstaff",
        "weapon_rapier",
        "weapon_crossbow",
        "weapon_longbow",
        "inv_move_item_slot",
        "inv_equip_unequip_armor",
        "enh_toggle_stance",
        "skill_sneak_hide",
        "skill_search_secret_door",
        "skill_disable_device",
        "skill_swim_underwater",
        "skill_climb_ladder",
        "puzzle_grotto_secret_door_lever",
        "puzzle_breakables_barrels",
        "puzzle_rest_and_res_shrine",
        "npc_cellimas_grotto",
    ):
        mark_task_done(tasks, tid, grotto_sess, completed_at="2026-12-06T21:05:22Z")

    return tasks


def load_tasks_file(path: Path = DEFAULT_DATA_FILE) -> list[CaptureTask]:
    if not path.is_file():
        return default_capture_tasks()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        items = raw.get("tasks", raw) if isinstance(raw, dict) else raw
        return [CaptureTask(**item) for item in items]
    except Exception:
        return default_capture_tasks()


def save_tasks_file(tasks: list[CaptureTask], path: Path = DEFAULT_DATA_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": 1,
        "updated_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "target_repo": DEFAULT_CAPTURES_REPO,
        "tasks": [asdict(t) for t in tasks],
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def mark_task_done(
    tasks: list[CaptureTask],
    task_id: str,
    session_name: str,
    completed_at: Optional[str] = None,
) -> Optional[CaptureTask]:
    ts = completed_at or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for t in tasks:
        if t.id == task_id:
            t.status = "done"
            t.session = session_name
            t.completed_at = ts
            return t
    return None


def summarize_categories(tasks: list[CaptureTask]) -> list[dict[str, Any]]:
    """Return ordered `[{category, total, done, missing}]` counts."""
    order: list[str] = []
    counts: dict[str, list[int]] = {}
    for t in tasks:
        if t.category not in counts:
            order.append(t.category)
            counts[t.category] = [0, 0]
        counts[t.category][0] += 1
        if t.status == "done":
            counts[t.category][1] += 1
    return [
        {"category": cat, "total": counts[cat][0], "done": counts[cat][1], "missing": counts[cat][0] - counts[cat][1]}
        for cat in order
    ]


def fetch_remote_tasks(
    repo: str = DEFAULT_CAPTURES_REPO,
    token: Optional[str] = None,
    opener: Callable[..., Any] = urllib.request.urlopen,
) -> Optional[list[CaptureTask]]:
    """Fetch `tasks/capture_tasks.json` from GitHub (`repo`), supporting private repos via token."""
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": USER_AGENT,
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token.strip()}"
    url = f"https://api.github.com/repos/{repo}/contents/{REMOTE_TASKS_PATH}"
    req = urllib.request.Request(url, headers=headers)
    try:
        with opener(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        content_b64 = data.get("content", "")
        raw = json.loads(base64.b64decode(content_b64).decode("utf-8"))
        items = raw.get("tasks", raw) if isinstance(raw, dict) else raw
        return [CaptureTask(**item) for item in items]
    except Exception:
        return None


if __name__ == "__main__":
    tasks = default_capture_tasks()
    save_tasks_file(tasks, DEFAULT_DATA_FILE)
    cats = summarize_categories(tasks)
    print(f"Wrote {len(tasks)} capture tasks across {len(cats)} categories to {DEFAULT_DATA_FILE}")
    for c in cats:
        print(f"  - {c['category']}: {c['missing']} missing / {c['done']} done ({c['total']} total)")

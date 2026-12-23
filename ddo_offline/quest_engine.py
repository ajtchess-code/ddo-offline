"""Reconstructed multi-quest objective, DM narration, and reward engine for DDO Offline.

Combines DDO Wiki walkthrough order, `game_entities` (`category='quest'`, 571 quests),
and `localized_strings` client tokens (`0x83A5/0x46` DM/NPC speech) so players can run
full multi-step quests across Korthos, Stormreach Harbor, and ANY quest in the 571-quest
catalog — awarding difficulty-scaled XP (`0x839F/0x44`), Patron Favor, and end rewards.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .live_rules import lookup_quest_rules, parse_difficulty


@dataclass(frozen=True)
class QuestObjective:
    obj_id: str
    kind: str         # "kill_count", "boss_kill", "interact", "reach_area"
    description: str
    target_count: int = 1
    target_keyword: str = ""
    optional: bool = False
    xp_bonus: int = 0
    dm_line: str = ""


@dataclass(frozen=True)
class ReconstructedQuestSpec:
    quest_key: str
    name: str
    zone_slug: str
    giver_name: str
    base_xp: int
    patron: str
    base_favor: int
    heroic_level: int
    intro_dm: str
    completion_dm: str
    objectives: tuple[QuestObjective, ...]
    reward_pool: tuple[str, ...] = (
        "Ember Longsword",
        "Ember Rapier",
        "Bracers of Assistance",
        "Potion of Cure Moderate Wounds",
    )


RECONSTRUCTED_QUESTS: dict[str, ReconstructedQuestSpec] = {
    "redemption": ReconstructedQuestSpec(
        quest_key="redemption",
        name="Redemption",
        zone_slug="korthos_island",
        giver_name="Lars Heyton",
        base_xp=650,
        patron="The Coin Lords",
        base_favor=3,
        heroic_level=1,
        intro_dm="Lars Heyton awaits inside the warehouse, surrounded by Sahuagin raiders.",
        completion_dm="With the High Priestess defeated, Lars Heyton's knowledge is safe — for now.",
        objectives=(
            QuestObjective("clear_raiders", "kill_count", "Defeat the Sahuagin assault forces", target_count=5, target_keyword="sahuagin"),
            QuestObjective("opt_shrine", "interact", "(Optional) Secure the rest shrine", target_count=1, target_keyword="shrine", optional=True, xp_bonus=120),
            QuestObjective("defeat_priestess", "boss_kill", "Defeat the Sahuagin High Priestess", target_count=1, target_keyword="priestess"),
        ),
        reward_pool=("Bracers of Assistance", "Ember Great Axe", "Ember Longsword"),
    ),
    "necromancers_doom": ReconstructedQuestSpec(
        quest_key="necromancers_doom",
        name="Necromancer's Doom",
        zone_slug="heyton_s_rest",
        giver_name="Amalgam",
        base_xp=520,
        patron="The Coin Lords",
        base_favor=2,
        heroic_level=1,
        intro_dm="Cold mist drifts out of the crypt where Jacoby Drexelhand raises the dead.",
        completion_dm="Jacoby Drexelhand falls, and the restless dead of the crypt grow still.",
        objectives=(
            QuestObjective("slay_undead", "kill_count", "Clear the crypt's undead", target_count=4, target_keyword="skeleton"),
            QuestObjective("defeat_jacoby", "boss_kill", "Defeat Jacoby Drexelhand", target_count=1, target_keyword="jacoby"),
        ),
        reward_pool=("Ember Heavy Mace", "Ember Rapier", "Potion of Cure Moderate Wounds"),
    ),
    "sacrifices": ReconstructedQuestSpec(
        quest_key="sacrifices",
        name="Sacrifices",
        zone_slug="korthos_island",
        giver_name="Valeria Sinderwind",
        base_xp=720,
        patron="The Coin Lords",
        base_favor=3,
        heroic_level=1,
        intro_dm="Screams echo from the Sahuagin altar beneath the cliff.",
        completion_dm="The Mindflayer altar shatters and the captive villagers break free!",
        objectives=(
            QuestObjective("slay_guards", "kill_count", "Defeat the Sahuagin guards", target_count=5, target_keyword="sahuagin"),
            QuestObjective("rescue_villagers", "interact", "Free the captive villagers", target_count=2, target_keyword="lever"),
            QuestObjective("defeat_necromancer", "boss_kill", "Defeat the Sahuagin Necromancer", target_count=1, target_keyword="necromancer"),
        ),
        reward_pool=("Axe Bane", "Spear Bane", "Bracers of Assistance"),
    ),
    "miserys_peak": ReconstructedQuestSpec(
        quest_key="miserys_peak",
        name="Misery's Peak",
        zone_slug="stopping_the_sahuagin",
        giver_name="Aaron Tarren",
        base_xp=1450,
        patron="The Coin Lords",
        base_favor=5,
        heroic_level=2,
        intro_dm="Misery's Peak towers above Korthos, its icy heart pulsing with the Mindflayer's will.",
        completion_dm="The crystal shatters! Aussircaex roars free of the Mindflayer's control, and snow begins to melt across Korthos.",
        objectives=(
            QuestObjective("ascend_figh", "kill_count", "Fight through the Sahuagin and Devourer defenders", target_count=6, target_keyword=""),
            QuestObjective("opt_altar", "interact", "(Optional) Inspect the ancient altar", target_count=1, target_keyword="altar", optional=True, xp_bonus=250),
            QuestObjective("defeat_mindflayer", "boss_kill", "Defeat the Mindflayer of Misery's Peak", target_count=1, target_keyword="flayer"),
        ),
        reward_pool=("Ember Longsword", "Ember Longbow", "Ember Repeating Light Crossbow"),
    ),
    "haverdasher": ReconstructedQuestSpec(
        quest_key="haverdasher",
        name="Haverdasher",
        zone_slug="the_harbor",
        giver_name="Haverdasher",
        base_xp=480,
        patron="The Coin Lords",
        base_favor=2,
        heroic_level=2,
        intro_dm="Haverdasher points frantically toward a swarming nest of giant scorpions.",
        completion_dm="The last scorpion curls up dead. Haverdasher owes you his life.",
        objectives=(
            QuestObjective("slay_scorpions", "kill_count", "Exterminate the scorpion infestation", target_count=4, target_keyword=""),
            QuestObjective("defeat_queen", "boss_kill", "Defeat the Giant Scorpion boss", target_count=1, target_keyword="scorpion"),
        ),
    ),
    "information_is_key": ReconstructedQuestSpec(
        quest_key="information_is_key",
        name="Information is Key",
        zone_slug="the_harbor",
        giver_name="Guard Tember",
        base_xp=820,
        patron="The Coin Lords",
        base_favor=3,
        heroic_level=2,
        intro_dm="The smuggler's warehouse hums with construct defenders guarding the stolen ledger.",
        completion_dm="Ledger in hand, you have exposed the Harbor smuggling ring!",
        objectives=(
            QuestObjective("clear_defenders", "kill_count", "Defeat the warehouse defenders", target_count=5, target_keyword=""),
            QuestObjective("recover_ledger", "interact", "Recover the smuggler's ledger", target_count=1, target_keyword="chest"),
            QuestObjective("defeat_foreman", "boss_kill", "Defeat the Smuggler Foreman", target_count=1, target_keyword="foreman"),
        ),
    ),
    "the_millers_debt": ReconstructedQuestSpec(
        quest_key="the_millers_debt",
        name="The Miller's Debt",
        zone_slug="the_harbor",
        giver_name="Miller",
        base_xp=420,
        patron="The Coin Lords",
        base_favor=2,
        heroic_level=1,
        intro_dm="Webs drape the cellar rafters where spiders have nested over the miller's heirloom.",
        completion_dm="The cellar is safe once more and the heirloom is recovered.",
        objectives=(
            QuestObjective("clear_spiders", "kill_count", "Slay the cellar spiders", target_count=4, target_keyword="spider"),
        ),
    ),
    "protect_baudrys_interests": ReconstructedQuestSpec(
        quest_key="protect_baudrys_interests",
        name="Protect Baudry's Interests",
        zone_slug="the_harbor",
        giver_name="Baudry Cartamon",
        base_xp=620,
        patron="The Coin Lords",
        base_favor=2,
        heroic_level=2,
        intro_dm="Kobold saboteurs surge toward Baudry's cargo crates!",
        completion_dm="Baudry's shipment survives intact thanks to your swift defense.",
        objectives=(
            QuestObjective("slay_kobolds", "kill_count", "Defeat the Kobold saboteurs", target_count=6, target_keyword="kobold"),
        ),
    ),
    "waterworks": ReconstructedQuestSpec(
        quest_key="waterworks",
        name="The Waterworks: Clan Gnashtooth",
        zone_slug="the_harbor",
        giver_name="Guard Jung",
        base_xp=1350,
        patron="The Coin Lords",
        base_favor=4,
        heroic_level=3,
        intro_dm="Foul water laps at the stone walkways of Stormreach's ancient sewers.",
        completion_dm="Clan Gnashtooth breaks and Arlos is free to return to the Harbor!",
        objectives=(
            QuestObjective("slay_clan", "kill_count", "Clear Clan Gnashtooth kobolds", target_count=6, target_keyword="kobold"),
            QuestObjective("find_arlos", "interact", "Locate the missing guard Arlos", target_count=1, target_keyword="door"),
            QuestObjective("defeat_chieftain", "boss_kill", "Defeat the Kobold Chieftain", target_count=1, target_keyword="chieftain"),
        ),
    ),
    "durks_got_a_secret": ReconstructedQuestSpec(
        quest_key="durks_got_a_secret",
        name="Durk's Got a Secret",
        zone_slug="the_harbor",
        giver_name="Durk the Deranged",
        base_xp=780,
        patron="The Coin Lords",
        base_favor=3,
        heroic_level=2,
        intro_dm="Durk giggles about Muck lurking somewhere in the dark sewer tunnels.",
        completion_dm="Both Kobold brothers fall and the secret of the sewers is yours!",
        objectives=(
            QuestObjective("slay_sewer_foes", "kill_count", "Defeat the sewer raiders", target_count=5, target_keyword=""),
            QuestObjective("defeat_muck", "boss_kill", "Defeat the ooze Muck (or Kobold boss)", target_count=1, target_keyword=""),
        ),
    ),
    "shan_to_kor": ReconstructedQuestSpec(
        quest_key="shan_to_kor",
        name="The Seal of Shan-to-Kor",
        zone_slug="the_marketplace",
        giver_name="Waywocket",
        base_xp=2100,
        patron="The Coin Lords",
        base_favor=6,
        heroic_level=4,
        intro_dm="Ancient hobgoblin war drums thunder beneath the Marketplace as you descend into the Halls of Shan-to-Kor.",
        completion_dm="The stone guardian shatters and the Seal of Shan-to-Kor is restored to the Coin Lords!",
        objectives=(
            QuestObjective("slay_hobgoblins", "kill_count", "Fight through the hobgoblin warband", target_count=6, target_keyword="hobgoblin"),
            QuestObjective("opt_trapped_shrine", "interact", "(Optional) Claim the trapped sanctum shrine", target_count=1, target_keyword="shrine", optional=True, xp_bonus=320),
            QuestObjective("defeat_guardian", "boss_kill", "Defeat the Iron Golem guardian", target_count=1, target_keyword=""),
        ),
        reward_pool=("Ring of Feathers", "Cloak of Invisibility", "Wayfinder's Scepter"),
    ),
    "catacombs": ReconstructedQuestSpec(
        quest_key="catacombs",
        name="The Catacombs: Endgame",
        zone_slug="the_marketplace",
        giver_name="Archbishop Dryden",
        base_xp=1650,
        patron="The Silver Flame",
        base_favor=5,
        heroic_level=3,
        intro_dm="Cold prayers echo down the lantern-lit crypts beneath the Sanctuary of the Silver Flame.",
        completion_dm="The unholy corruption is purged, and the Silver Flame shines pure over the Catacombs once more!",
        objectives=(
            QuestObjective("slay_crypt_undead", "kill_count", "Destroy the risen wights and skeletons", target_count=6, target_keyword=""),
            QuestObjective("opt_sanctify", "interact", "(Optional) Sanctify the desecrated altar", target_count=1, target_keyword="altar", optional=True, xp_bonus=250),
            QuestObjective("defeat_dryden", "boss_kill", "Confront the corrupted Vampire Lord", target_count=1, target_keyword=""),
        ),
        reward_pool=("Eternal Wand of Cure Minor Wounds", "Blade of Inquisition", "Pillar of Light"),
    ),
    "deleras_tomb": ReconstructedQuestSpec(
        quest_key="deleras_tomb",
        name="Delera's Tomb",
        zone_slug="house_jorasco",
        giver_name="Delera Omaren",
        base_xp=3400,
        patron="House Jorasco",
        base_favor=9,
        heroic_level=7,
        intro_dm="Mist curls across the gravestones of House Jorasco as Delera pleads for you to lay her family's spirits to rest.",
        completion_dm="Hargo falls and the Omaren tomb falls silent at last. Delera offers her family's greatest heirloom.",
        objectives=(
            QuestObjective("slay_wights", "kill_count", "Purge the tomb's wights and arcane skeletons", target_count=8, target_keyword=""),
            QuestObjective("sanctum_levers", "interact", "Activate the sanctum seals", target_count=2, target_keyword="lever"),
            QuestObjective("defeat_hargo", "boss_kill", "Defeat Hargo the Unclean", target_count=1, target_keyword=""),
        ),
        reward_pool=("Voice of the Master", "Carnifex", "Golden Cartouche"),
    ),
    "tangleroot": ReconstructedQuestSpec(
        quest_key="tangleroot",
        name="Assault on Splinterskull (Tangleroot)",
        zone_slug="house_phiarlan",
        giver_name="Chief Ungurz",
        base_xp=2450,
        patron="House Phiarlan",
        base_favor=6,
        heroic_level=5,
        intro_dm="The twisted branches of Tangleroot Gorge hide the stronghold of the Splinterskull hobgoblins.",
        completion_dm="Witch Doctor Zulkash is vanquished, and House Phiarlan honors your daring assault!",
        objectives=(
            QuestObjective("slay_raiders", "kill_count", "Defeat the Splinterskull hobgoblin raiders", target_count=7, target_keyword="hobgoblin"),
            QuestObjective("silence_drums", "interact", "Disable the war drum levers", target_count=2, target_keyword="lever"),
            QuestObjective("defeat_zulkash", "boss_kill", "Defeat Witch Doctor Zulkash", target_count=1, target_keyword=""),
        ),
        reward_pool=("Visor of the Flesh Render Guards", "Fleshrender Goggles", "Splinterskull Acolyte Ring"),
    ),
    "three_barrel_cove": ReconstructedQuestSpec(
        quest_key="three_barrel_cove",
        name="Three-Barrel Cove: Prove Your Worth",
        zone_slug="the_harbor",
        giver_name="Captain Tew",
        base_xp=2500,
        patron="The Free Agents",
        base_favor=6,
        heroic_level=5,
        intro_dm="Cannon fire thunders over Three-Barrel Cove as Bloodtide pirates guard their airship gauntlet.",
        completion_dm="Captain Bloodtide goes down with his ship, and the pirates salute your name!",
        objectives=(
            QuestObjective("slay_pirates", "kill_count", "Defeat the Bloodtide pirates", target_count=6, target_keyword="pirate"),
            QuestObjective("gauntlet_levers", "interact", "Unlock the trap gauntlet controls", target_count=2, target_keyword="lever"),
            QuestObjective("defeat_bloodtide", "boss_kill", "Defeat Captain Bloodtide", target_count=1, target_keyword=""),
        ),
        reward_pool=("Tiefling Assassin's Blade", "Corsair's Skullcap", "Swashbuckler"),
    ),
    "vault_of_night": ReconstructedQuestSpec(
        quest_key="vault_of_night",
        name="The Vault of Night: Plane of Night",
        zone_slug="house_kundarak",
        giver_name="Marek",
        base_xp=6200,
        patron="House Kundarak",
        base_favor=12,
        heroic_level=10,
        intro_dm="Beyond the dwarven vault doors lies the Plane of Night, ruled by the terrifying red dragon Velah!",
        completion_dm="With a deafening roar, Velah collapses! House Kundarak opens its greatest treasury in gratitude.",
        objectives=(
            QuestObjective("shatter_pillars", "interact", "Shatter the elemental vault seals", target_count=2, target_keyword="lever"),
            QuestObjective("slay_draconic", "kill_count", "Defeat the draconic guardians", target_count=8, target_keyword=""),
            QuestObjective("defeat_velah", "boss_kill", "Defeat Velah the Red Dragon", target_count=1, target_keyword=""),
        ),
        reward_pool=("Sword of Shadow", "Dragon's Eye", "Kundarak Delving Boots"),
    ),
    "gianthold": ReconstructedQuestSpec(
        quest_key="gianthold",
        name="Gianthold Tor",
        zone_slug="the_marketplace",
        giver_name="Cydonie",
        base_xp=8400,
        patron="The Twelve",
        base_favor=15,
        heroic_level=14,
        intro_dm="Lightning arcs across the ruins of Gianthold Tor as the Stormreaver's champions march toward you.",
        completion_dm="The ancient giants and dragons bow before your might! The Tor belongs to Eberron once more.",
        objectives=(
            QuestObjective("slay_giants", "kill_count", "Defeat the Stormreaver giants", target_count=8, target_keyword=""),
            QuestObjective("opt_dragons", "interact", "(Optional) Awaken the elemental dragon sanctum", target_count=1, target_keyword="altar", optional=True, xp_bonus=1200),
            QuestObjective("defeat_lieutenant", "boss_kill", "Defeat the Stormreaver's Lieutenant", target_count=1, target_keyword=""),
        ),
        reward_pool=("Madstone Boots", "Helm of the White Dragon", "Torc of Prince Raiyum-de II"),
    ),
    "ravenloft": ReconstructedQuestSpec(
        quest_key="ravenloft",
        name="Into the Mists: Invitation to Dinner",
        zone_slug="house_jorasco",
        giver_name="Madam Eva",
        base_xp=6800,
        patron="Keepers of the Feather",
        base_favor=12,
        heroic_level=10,
        intro_dm="The Mists of Barovia swallow you whole as Castle Ravenloft's organ plays a mournful welcome.",
        completion_dm="Count Strahd retreats into swirling mist! For now, sunlight pierces the clouds above Barovia.",
        objectives=(
            QuestObjective("slay_vampires", "kill_count", "Survive Castle Ravenloft's vampires and wolves", target_count=7, target_keyword=""),
            QuestObjective("find_sunsword", "interact", "Retrieve the Sunsword relic", target_count=1, target_keyword="chest"),
            QuestObjective("defeat_strahd", "boss_kill", "Confront Count Strahd von Zarovich", target_count=1, target_keyword=""),
        ),
        reward_pool=("Barovian Longsword", "Flightfoot Greaves", "Mist-Laden Vestment"),
    ),
    "sharn": ReconstructedQuestSpec(
        quest_key="sharn",
        name="Masterminds of Sharn: Reach for the Sky",
        zone_slug="house_cannith",
        giver_name="Coyle Lovell",
        base_xp=9200,
        patron="The Clifftop Adventurers' Guild",
        base_favor=15,
        heroic_level=15,
        intro_dm="Rain lashes the skybridges of Sharn as Daask raiders and Lord of Blades warforged storm the towers!",
        completion_dm="The lightning rail conduit stabilizes and the mastermind plot unravels across the City of Towers!",
        objectives=(
            QuestObjective("slay_forged", "kill_count", "Defeat the Daask and warforged forces", target_count=8, target_keyword=""),
            QuestObjective("disable_conduit", "interact", "Disable the lightning rail conduit", target_count=1, target_keyword="lever"),
            QuestObjective("defeat_forgemaster", "boss_kill", "Defeat the Forgemaster", target_count=1, target_keyword=""),
        ),
        reward_pool=("Part of the Family", "Esoteric Initiate", "Wallwatch"),
    ),
}


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


def find_reconstructed_quest(query: str, db_path: Optional[Path] = None) -> Optional[ReconstructedQuestSpec]:
    """Find a curated quest spec or synthesize one from any of the 571 `game_entities` quests."""
    q = (query or "").strip()
    if not q:
        return None
    nq = _norm(q)
    if q.lower() in RECONSTRUCTED_QUESTS:
        return RECONSTRUCTED_QUESTS[q.lower()]
    for key, spec in RECONSTRUCTED_QUESTS.items():
        if _norm(key) == nq or _norm(spec.name) == nq or nq in _norm(spec.name):
            return spec
    return build_generic_quest_spec(q, db_path=db_path)


def build_generic_quest_spec(query: str, db_path: Optional[Path] = None) -> Optional[ReconstructedQuestSpec]:
    """Auto-construct a playable multi-objective quest from SQLite `game_entities` (`category='quest'`)."""
    qr = lookup_quest_rules(query, db_path=db_path)
    if qr is None:
        return None
    slug = re.sub(r"[^a-z0-9]+", "_", qr.name.lower()).strip("_")
    lvl = max(1, qr.heroic_level)
    return ReconstructedQuestSpec(
        quest_key=slug,
        name=qr.name,
        zone_slug="the_harbor",
        giver_name=qr.patron,
        base_xp=300 + lvl * 220,
        patron=qr.patron,
        base_favor=max(1, qr.favor),
        heroic_level=lvl,
        intro_dm=f"Your adventure in {qr.name} begins. Stay sharp!",
        completion_dm=f"Victory! You have completed {qr.name} for {qr.patron}.",
        objectives=(
            QuestObjective("slay_foes", "kill_count", f"Defeat foes within {qr.name}", target_count=min(8, 3 + lvl // 2)),
            QuestObjective("opt_loot", "interact", "(Optional) Open a dungeon chest or shrine", target_count=1, optional=True, xp_bonus=100 * lvl),
            QuestObjective("defeat_boss", "boss_kill", f"Defeat the guardian of {qr.name}", target_count=1),
        ),
    )


@dataclass
class ReconstructedQuestEvent:
    messages: list[str] = field(default_factory=list)
    xp_awarded: int = 0
    favor_awarded: int = 0
    patron: str = ""
    completed: bool = False
    dm_token: Optional[tuple[int, int]] = None

    def __bool__(self) -> bool:
        return bool(self.messages or self.xp_awarded or self.completed)


@dataclass
class ReconstructedQuestRunner:
    """Tracks live progression of a reconstructed multi-objective quest."""

    spec: ReconstructedQuestSpec
    difficulty: str = "normal"
    progress: dict[str, int] = field(default_factory=dict)
    completed_objs: set[str] = field(default_factory=set)
    finished: bool = False

    def start_event(self) -> ReconstructedQuestEvent:
        from .npc_dialogue_engine import lookup_npc_string_token

        diff = parse_difficulty(self.difficulty)
        ev = ReconstructedQuestEvent(
            messages=[
                f"[Quest] Bestowed: {self.spec.name} ({diff.label} | Lv{self.spec.heroic_level} | {self.spec.patron}, {self.spec.base_favor * diff.favor_mult} favor)",
                f"[DM] {self.spec.intro_dm}",
            ],
            dm_token=lookup_npc_string_token(self.spec.name),
        )
        for o in self.spec.objectives:
            ev.messages.append(f"  - Objective: {o.description} (0/{o.target_count})")
        return ev

    def _check_completion(self, ev: ReconstructedQuestEvent) -> None:
        if self.finished:
            return
        required = [o for o in self.spec.objectives if not o.optional]
        if all(o.obj_id in self.completed_objs for o in required):
            self.finished = True
            diff = parse_difficulty(self.difficulty)
            ev.xp_awarded += max(1, int(round(self.spec.base_xp * diff.xp_mult)))
            ev.favor_awarded = self.spec.base_favor * diff.favor_mult
            ev.patron = self.spec.patron
            ev.completed = True
            ev.messages.append(f"[DM] {self.spec.completion_dm}")
            ev.messages.append(
                f"[Quest] {self.spec.name} COMPLETE ({diff.label})! +{ev.xp_awarded} XP, "
                f"+{ev.favor_awarded} {self.spec.patron} favor!"
            )

    def _advance(self, kind: str, target_name: str) -> ReconstructedQuestEvent:
        ev = ReconstructedQuestEvent()
        if self.finished:
            return ev
        low = (target_name or "").lower()
        diff = parse_difficulty(self.difficulty)
        for obj in self.spec.objectives:
            if obj.obj_id in self.completed_objs:
                continue
            if obj.kind != kind:
                continue
            if obj.target_keyword and obj.target_keyword.lower() not in low:
                continue
            cur = self.progress.get(obj.obj_id, 0) + 1
            self.progress[obj.obj_id] = cur
            if cur >= obj.target_count:
                self.completed_objs.add(obj.obj_id)
                ev.messages.append(f"[Objective Complete] {obj.description} ({obj.target_count}/{obj.target_count})")
                if obj.xp_bonus > 0:
                    ev.xp_awarded += max(1, int(round(obj.xp_bonus * diff.xp_mult)))
                if obj.dm_line:
                    ev.messages.append(f"[DM] {obj.dm_line}")
            else:
                ev.messages.append(f"[Objective] {obj.description} ({cur}/{obj.target_count})")
        self._check_completion(ev)
        return ev

    def on_kill(self, monster_name: str) -> ReconstructedQuestEvent:
        ev = self._advance("kill_count", monster_name)
        boss_ev = self._advance("boss_kill", monster_name)
        ev.messages.extend(boss_ev.messages)
        ev.xp_awarded += boss_ev.xp_awarded
        if boss_ev.completed:
            ev.completed = True
            ev.favor_awarded = boss_ev.favor_awarded
            ev.patron = boss_ev.patron
        return ev

    def on_interact(self, object_name: str) -> ReconstructedQuestEvent:
        return self._advance("interact", object_name)

    def status_lines(self) -> list[str]:
        diff = parse_difficulty(self.difficulty)
        state = "COMPLETE" if self.finished else "UNDERWAY"
        lines = [f"[Quest] {self.spec.name} ({state}, {diff.label}, {self.spec.patron})"]
        for o in self.spec.objectives:
            cur = min(o.target_count, self.progress.get(o.obj_id, 0))
            mark = "DONE" if o.obj_id in self.completed_objs else f"{cur}/{o.target_count}"
            lines.append(f"  - [{mark}] {o.description}")
        return lines

    def to_reward_quest_spec(self, db_path: Optional[Path] = None):
        """Convert this reconstructed quest into a native `quest_rewards.QuestSpec` for journal/reward RPCs."""
        from .quest_rewards import build_dynamic_quest_spec

        return build_dynamic_quest_spec(self.spec, db_path=db_path)

    def boss_keyword(self) -> str:
        for o in self.spec.objectives:
            if o.kind == "boss_kill" and o.target_keyword:
                return o.target_keyword
        return ""


_HUB_ZONE_SKIP: frozenset[str] = frozenset({
    "shipwreck_shore",
    "the_grotto_dungeon",
    "korthos_village",
    "the_wavecrest_tavern",
    "the_harbor",
    "the_marketplace",
    "house_jorasco",
    "house_kundarak",
    "house_cannith",
    "house_deneith",
    "house_phiarlan",
    "the_inspired_quarter",
    "the_gatekeepers_grove",
    "hall_of_heroes",
})


def quest_for_zone(
    zone_slug: str, area_name: str = "", db_path: Optional[Path] = None
) -> Optional[ReconstructedQuestSpec]:
    """Automatically resolve a dungeon zone/area into a curated or synthesized quest (skipping hubs)."""
    slug = (zone_slug or "").strip().lower()
    if not slug or slug in _HUB_ZONE_SKIP:
        return None
    # Strip `area_<name>_<hex>` wrapper generated by areas.py
    clean = re.sub(r"^area_", "", slug)
    clean = re.sub(r"_[0-9a-f]{6}$", "", clean).replace("_", " ").strip()
    if area_name:
        found = find_reconstructed_quest(area_name, db_path=db_path)
        if found is not None:
            return found
    if clean:
        found = find_reconstructed_quest(clean, db_path=db_path)
        if found is not None:
            return found
    return None

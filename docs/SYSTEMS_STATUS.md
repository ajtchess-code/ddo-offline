# Game systems: what works offline and what each one still needs (December 2026)

The offline server reproduces what the live server sends. A system works when we have either a
recording of the live server doing it, or the client's own rules decoded well enough to compute it.
"Needs a capture" means a recording of the live game doing exactly that thing, with notes.

The client side of every system is now known: `docs/RPC.md` lists all 520 requests the client can
send (interface, method and argument layout). A capture is still needed to tell which interface is
the bank, trade or enhancement window, and what the server answers; the server logs every unhandled
request by name (`[ZONE:RPC] Interface.method`), so an offline session shows exactly what each window asks for.

| System | State | What's missing | Source needed |
|---|---|---|---|
| Races, classes, archetypes, iconics | Creation works for all of them; every unlock is on; `!iconic` advances to Level 15 + 5,000 gp starter grant | Exact per-iconic starting gear loadouts | Live capture of creating one iconic |
| Experience and levels | Heroic (1–20 with up to 3 multiclasses via `!levelup [class]`), Epic (21–30), & Legendary (31–34) XP tables (`live_rules.py`), Heroic/Epic Reincarnation (`!tr`/`!etr`) with Past Life stacks, +1 primary ability every 4 levels, class/multiclass Good/Poor saves, Evasion, Divine Grace, `!char`/`!sheet` | Full trainer GUI wizard | Capture of levelling up at a trainer |
| Action points / enhancements | All 116 SQLite enhancement & Epic Destiny trees (`enhancement_engine.py`, `!enh`, `!destiny`) with AP/DP/level/MinSpent/prereq checks, real stat bonuses (HP/SP/PRR/MRR/AC/Saves/SpellPower/DCs), SQLite persistence (`character_meta`), `!resetap` | Native enhancement window wire format | Capture of training a rank live |
| Reaper points and reaper trees | Full Reaper 1–10 difficulty scaling (`!difficulty r1..r10`), self-healing penalty, Reaper XP & Points tracking, all 3 Reaper trees (*Grim Barricade*, *Dire Thaumaturge*, *Dread Adversary*) via `!reaper trees/train/reset` with real stat bonuses | Native Reaper tree UI wire format | Capture of spending a reaper point |
| Melee combat | d20 attacks, crits, damage, DDO bonus-type stacking (`stack_bonuses`), WLIB Armor/Shield/Dex-cap AC, active Blocking (`0x700056DD` + DR), Power Attack (`!pa`), Precision (`!precision`), Tactical Feats (`!cleave`, `!trip`, `!sunder`, `!stun`), Helpless `+50%`, Fortification, Monster DR/bypass, TWF off-hand, 2H Glancing Blows, scaled Sneak Attack dice, Sahuagin Blood Frenzy, proximity aggro & caster AI, DoTs, floating `+XP` popups (`0x839F/0x44`) | Additional weapon feat procs | Capture swinging remaining special feats |
| Ranged / thrown | Bow (`0x700056C5`), Crossbow (`0x700056D5`), and Thrown (`0x700056DF`) animations from live captures + `CL_CombatStyle` enum (`0x2300013F`), DEX attack bonus, and equipped ammo stack tracking | Repeating crossbow burst timing & projectile visuals | Capture repeating crossbow / throwing knives |
| Spells | Game data (`spells.py`) + SQLite 818-spell fallback (`live_rules.py`) + **full per-class Spellbooks & Shrine Swapping** (`spellbook_engine.py`, `!spellbook`, `!prepare`, `!unprepare`, `!scribe`) with Level 1–20 slot tables, casting-stat minimums, auto-granted spells, Wizard/Artificer/Alchemist scroll scribing, SP cost, damage/heal equations, caster-level scaling, missiles, cooldowns, typed buffs, AoE with saves/CC, Metamagics (`!meta`), Spell Resistance, Elemental Immunity/Vulnerability, DoTs, Reaper self-heal penalty | Healing other players, cast visual effect replies | Capture casting a buff, an area spell and a heal on another player |
| Skills | Full 13-skill catalog (`skills.py`), `!skills`/`!trainskill`, Disable Device (`0x7000019D`), Search (`0x700001A5`), Stealth (`0x70003DE4`), Defensive Fighting (`0x700034D7`), passive Spot + Trap Reflex/Evasion checks, Tumble fall damage reduction, Haggle vendor pricing | Open Lock animation, skill point allocation GUI | Capture opening a lock |
| Inventory and equipment | Item creation, store delivery, breakable coin/potion drops, dynamic dungeon chests (`0x8412/0x25` & `0x24`, `!loot`), full SQLite gear stat parsing (abilities, PRR/MRR, Fortification, Spell Power, Saves, elemental weapon procs & Vampirism), Augment slotting (`!augment`), Sentient Weapon Filigrees & set bonuses (`445` filigrees, `!filigree`, `!sets`), Named Item Set Bonuses (`1,702` items), Cannith Crafting (`!craft`), armor/shield/off-hand/accessory equip (`!equip`/`!unequip` & `0x8412/0x11`), consumable potions/scrolls with stack decrement, item lock/unlock (`0x879E/0x01`), sort (`0x8412/0x41`), SQLite persistence | Full 3D armor visual swaps | Capture dropping & stacking items |
| Bank | Native ERS Bank Window (`0x895A`) with full `0x895A/0x06` `Bank_ERS_*` item-list rendering + Personal (`tab_group=1`) & Shared Bank (`tab_group=2`, `"SHARED"` owner key) in SQLite + `!bank`/`!sharedbank`/`!sdeposit`/`!swithdraw` | Crafting storage multi-tab filtering UI | Complete (personal & shared bank) |
| Trading / vendors | Vendor NPC service (`!shop`, `!buy`, `!sell`, `!repair`) with Haggle pricing & fallback stock; Healer/Spirit Binder (`!bind`); Trainer (`!levelup [class]`, `!resetap`, `!tr`/`!etr`); 370 Feats & 30 Stances mechanics (`feat_stance_engine.py`, `!trainfeat`, `!stance`); Hireling companions (`!hire`, `!dismiss`); auto-matched real client `0x0C` NPC dialogue graphs (`npc_conversations.py`) + universal clickable `0x8573/0x06` engine (`npc_dialogue_engine.py`, fixed `dialog=29`); walk-up world doors & quest entrances (`world_portals.py`, `!doors`); zero-command automatic dungeon population (`dungeon_populator.py`) + 19 curated iconic quest chains & dynamic native `0x83B5/0x73` journal & `0x86F6/0x01` end-reward picker (`quest_engine.py`, `quest_rewards.py`); Patron Favor milestones; Wilderness Slayers; Co-Op HP/XP/quest/heal sync (`coop_world.py`); **Build & Live Sheet Web Panel UI** (`web_ui.py`) | Native vendor window buy/sell/repair RPCs and player-to-player trade | Capture buying, selling and repairing at a vendor, and a player trade |
| Effects and buffs | Native S->C EffectBar RPC (`0x84FA/0x41` `add_effect` + `0x84FA/0x3F` `remove_effect` in `effect_bar.py`) with timed `ActiveBuff` bonuses (AC, Attack, Damage, Abilities), Stealth icon, expiry cleanup, `!buffs`, monster CC debuffs, and hub-zone HP/SP regen | Per-source buff stacking rules | Capture stacking differing bonus types |
| `.dat` archive decoding | **100% of all 18 installed `.dat`/`.datx` archives decoded** (all 54 record families, ~1.56M records): templates (`0x70`/`0x79`), full room & physics/MOPP meshes (`0x01`/`0x66`), Havok animations (`0x05`), exact world places (`0x0E000006`), Huffman trees (`0x0E010000..01`), name & taboo rules (`0x0E200000`/`0x0EBADA55`), UI layouts (`0x22`), materials/GLSL (`0x2B`), particles (`0x39`), audio (`0x0A`) | — | Complete |

## The Grotto (fixed in this pass)

- **Quest NPCs and objects could be attacked.** Cellimas (the offline copy), the levers, the exit door, the rest shrine and the secret door had no name, so the attack code treated them as monsters with 20 HP. Anything a quest step uses or talks to is now never a monster.
- **The quest could stall at the secret door.** The door's creation was lost from the live capture, so the client never shows an object to click and the required step never fired. Walking into the doorway now fires it, as the key already did.
- The levers, exit door, rest shrine and chest are objects the client places itself; the server only moves them, so they are clickable.
- The Grotto's rooms are in `client_cell_1.dat`. The server reads them on your PC for floors; that file wasn't available to check here.

## Areas

`!tp <any area name>` enters any dungeon, interior, or outdoor area in the game data (`areas.py`,
`docs/AREAS.md`), auto-populating map-note NPCs from `0x0E000006` (`npc_places.py`) and listing local
landmarks/services via `!places`. Who stands in unmapped rooms, custom dialogue, and dungeon quest
scripts remain server data.

## Korthos Village quest records

The village is area `0x7000B568` in the recorded Area RPC. The places table in
`client_general.dat` links that area to the quest givers. Their `Quest_BestowList`
entries resolve through the `0x79` property records in `client_gamelogic.dat`.
Each quest below lists a dungeon goal followed by an NPC interaction with its bestower.

| Quest | Bestower | Quest DID | Dungeon goal | Reward override |
|---|---|---|---|---|
| The Cannith Crystal | Baldar the Bold (`0x7000B6B1`) | `0x70002935` | `0x70002934` | `0x7000B8E1` |
| The Storehouse's Secret | Linus Weir (`0x7000B6B2`) | `0x70002CE2` | `0x70002CE4` | `0x7000B8DB` |
| Heyton's Rest | Kaja Bauerdatter (`0x7000B6B0`) | `0x70002CE3` | `0x70002CE5` | `0x7000B8DD` |

The reward override records contain a `Treasure_Array`. The Cannith Crystal's
quest record specifies one reward. Its override lists one each of Axe Bane
(`0x7000B7DB`), Bracers of Assistance (`0x7000B7DE`), and Spear Bane
(`0x7000B7D6`). Display names resolve from `client_local_English.dat`.

The master property list (`0x34000000`) supplies the journal property IDs.

| Quest | Status | Chapter | Goal | NumCompleted |
|---|---|---|---|---|
| The Cannith Crystal | `0x10001C1C` | `0x10001C1F` | `0x10001C10` | `0x10001C07` |
| The Storehouse's Secret | `0x10001DE1` | `0x10001DE2` | `0x10001DDE` | `0x10001DDD` |
| Heyton's Rest | `0x10001DE3` | `0x10001DE0` | `0x10001DE4` | `0x10001DD7` |

Chapter, Goal, and NumCompleted have property type 2. Status has type 8.
The Cannith Crystal status property names enum `0x23000011`, which resolves to
`0 Invalid`, `1 Underway`, `2 Failed`, and `3 Completed`.

The packaged village and crystal streams and the crystal quest response groups
contain no direct player property updates for these four IDs. The compact
encodings are `5c 1c` (Status), `5c 1f` (Chapter), `5c 10` (Goal), and
`5c 07` (NumCompleted). The lone byte match occurs at body offset 8 in
zero-based village stream entry 267. Its property ID starts at body offset 1
and decodes to `0x10005283`, so the match is inside another property's value.
The existing crystal script covers the dungeon objectives through the XP award.
The full `2026-12-02_1831_decode` session in the private `ddo-captures` repository
also contains the village exchanges. Times below are seconds from the start of
that session.

| Time | Exchange | Observed layout |
|---|---|---|
| 2616.262–2617.707 | Baldar's offer and acceptance | Two `Conversation.click_option` calls with option 0 and dialogue ID `0x1D`. |
| 2617.782 | Quest bestowed | Banner followed by `0x83B5/0x73` with five little-endian u32s `[1, 0, 0x70002935, 1, 0x7000B6B1]`. |
| 2883.635–2883.636 | Reward offer | The server creates container `4200aeb104002a03` (template `0x7000416B`) and sends `0x86F6/0x01` with four zero bytes followed by that container IID. The three offered items have separate IIDs. |
| 2884.971 | Reward selection | `Container.select_item` (`0x8412/0x39`) carries `4400aeb104002a03`, the offered Bracers of Assistance. |
| 2886.118–2886.131 | Completion and submission | The completion exchange includes `0x83B5/0x73` with `[1, 1, 0x70002935, 0, 0x7000B6B1]`. The client submits the container IID via `0x86F6/0x05`, followed by a zero IID call. |

The capture decoder emits these quest state and reward container fields.
The Cannith Crystal's `0x83B5/0x41` objective snapshot with a 465-byte
declared body carries the remaining cultist count as a little-endian u32 at
packet-body offset 135. The packaged fixture preserves the countdown from
14 through 1. The live capture records a death just before each observed
decrement. Eight of the fourteen death IIDs resolve from create packets to
Devourer Minion (`0x7000B82C`) or Devourer Acolyte (`0x7000B82F`).
The DAT completion condition requires 15 deaths and identifies a different
source DID (`0x7000291F`) and keyword (`*brigand`). The captured variants
are not listed in that source template's difficulty substitutions. The
instance binding from live cultist templates to that event is still open.
The same state-word pairs occur in this session for Heyton's Rest
(bestowed at 1283.372, completed at 2054.068) and The Storehouse's Secret
(bestowed at 2062.507, completed at 2529.102), with their own quest and bestower IDs.
In the reprocessed Storehouse capture, the server creates Rugged Belt
(`0x7000B7DD`) in the completion packet at 2529.102. Its DID also appears
in the nested `Treasure_Entity_Array` for reward override `0x7000B8DB`.
The three state words are kept as observed values pending coverage of repeat
completions and abandonment. The selected item must be tracked separately from
the submitted container. No repeated nonzero submission was observed in this
exchange.

Baldar's use arrives in a movement frame as `64 8d <NPC IID>`. A closing choice
can be followed by a clear of the private talk-target property (`0x1000107F`)
and the `Conversation.close_dialogue` RPC (`0x8573/0x0A`). Generated NPC
conversations now emit that pair when a choice ends the conversation.

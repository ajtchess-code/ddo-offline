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
| Races, classes, archetypes, iconics | Creation works for all of them; every unlock is on | Iconic starting gear and level, past-life feats beyond the panel | Live capture of creating one iconic |
| Experience and levels | Heroic XP table, kill and quest XP, level-ups, panel XP rate | Epic/legendary levels, the level-up trainer (class choice, feats, skills, spells) | Capture of levelling up at a trainer |
| Action points / enhancements | Action points (4 per level) are sent as character properties; any client request naming an enhancement rank grants it (sets its `Enh_*` counter property, spends its AP) and logs `[ENH]`. Rank names, costs and level requirements come from the game's own feat templates (`enhancements.py`) | Whether the window accepts this answer; resets; tree prerequisites (cells, AP-spent tiers) | One offline test of training a rank (the log names the request); a live capture to confirm |
| Reaper points and reaper trees | Client formulas known (HP bonus); not sent | Reaper difficulty, reaper XP, tree spending | Capture of a reaper quest and spending a reaper point |
| Melee combat | d20 attacks, crits, damage, AC, monster AI, deaths; swing animation for every melee weapon (the client animates the weapon in hand) | Exact damage per weapon from templates for every weapon type; two-weapon off-hand; special attacks | Capture swinging each weapon style (one capture per style is enough) |
| Ranged / thrown | Thrown action recorded | Bows, crossbows and ammo use | Capture shooting a bow and a crossbow |
| Spells | Casting uses the game's own spell data (`spells.py`): name, spell point cost from the class cost table, harmful or healing, damage/heal equation with caster-level bonus and cap, missile count by level (Magic Missile: 1d2+3 per missile, up to 5) | Buffs and other non-damage effects, saves and spell resistance, area spells, the cast animation and visual effect replies | Capture casting a buff, an area spell and a heal on another player |
| Skills | Using an object whose action is a skill (a trap's control panel: Disable Device, DC 18) plays the progress bar and rolls d20 + ranks + ability vs the DC from the game data (`skills.py`); trained classes get level + 3 ranks | Real skill ranks per character, Search finding secret doors and traps, trap damage | Capture disabling a trap, opening a lock and searching |
| Inventory and equipment | Item creation, store delivery, chest loot, starter weapons | Moving items, equipping visuals, stacking, persistence across relogs | Capture moving, equipping and dropping items |
| Bank | Request is logged, nothing happens | Everything | Capture opening the bank and moving items |
| Trading / vendors | Not handled | Everything | Capture buying, selling and repairing at a vendor, and a player trade |
| Effects and buffs | Physics trailer bits and a few effect scripts | Buff icons, durations, stacking | Capture with buffs applied |

## The Grotto (fixed in this pass)

- **Quest NPCs and objects could be attacked.** Cellimas (the offline copy), the levers, the exit door, the rest shrine and the secret door had no name, so the attack code treated them as monsters with 20 HP. Anything a quest step uses or talks to is now never a monster.
- **The quest could stall at the secret door.** The door's creation was lost from the live capture, so the client never shows an object to click and the required step never fired. Walking into the doorway now fires it, as the key already did.
- The levers, exit door, rest shrine and chest are objects the client places itself; the server only moves them, so they are clickable.
- The Grotto's rooms are in `client_cell_1.dat`. The server reads them on your PC for floors; that file wasn't available to check here.

## Areas

`!tp <any area name>` enters any dungeon or interior area in the game data, empty (`areas.py`,
`docs/AREAS.md`). Who stands there, what they say, and quest scripts are server data.

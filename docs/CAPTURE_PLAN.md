# Targeted captures

Each capture below answers one open question. Keep each one short (2-5 minutes), do one thing, and
write down in the capture tool's notes what you did and when, so the packets can be matched to the
action. Use the DDO Capture tool on the live game as usual.

| # | Do this | Answers |
|---|---|---|
| 1 | Stand still 30 s, then walk in a straight line north for 10 s, then east for 10 s | the `0x10`/`0x20` correction floats; landblock crossings |
| 2 | Enter a dungeon, walk through 5-6 rooms slowly, then leave | room numbers in positions vs. the room list in `client_cell_1.dat` (checks [ROOMS.md](ROOMS.md)) |
| 3 | Open a door, pull a lever, open a chest, take the loot | door/lever/chest events and object creation |
| 4 | Walk into a trap, then disarm one (or watch a rogue do it) | trap and damage events |
| 5 | Accept a quest, finish one objective, finish the quest | quest state and journal updates |
| 6 | Talk to three different NPCs | NPC names and dialogue (creation packets) |
| 7 | Fight one monster with melee only, then one with a spell | attack, damage, spell and effect messages |
| 8 | Die (falling works), release, come back | death, release and respawn |
| 9 | Buy one item, sell one item | vendor messages |
| 10 | Level up or spend an action point, change one feat | character advancement |
| 11 | Swap weapons, equip and unequip armour | equipment and appearance updates |
| 12 | Jump down a ledge, jump on the spot, jump while running | falling and jumping (checks the jump fix) |

## How captures become world data

Asheron's Call's revival (ACE) built its whole world database from retail packet logs: every object
the server ever created, with its position, appearance and properties, was pulled out of thousands
of captures and merged into SQL tables. DDO Offline does the same on a smaller scale: the zone
importer turns each capture into a zone file (spawns, NPC moves, ground samples), and
`tools/fill_spawn_positions.py` fills the zone catalog. More captures of the same place make the
spawn lists and ground samples more complete; captures of new places add zones.

The capture tool scrubs account names, subscription names and login tickets before uploading.

# The Grotto quest: audit (December 2026)

How the Korthos opening (Shipwreck Shore → The Grotto → Korthos Village) behaves on DDO Offline,
compared with the real game in `captures/ddo_korthos.pcapng` and the quest as documented on DDO Wiki.

## How the real quest goes

1. **Shipwreck Shore**: wake on the beach, speak with Jeets Shimis, get a weapon from him, equip it,
   speak to him again, follow him to his camp (Talbron Tewn and Cellimas Villuhne are there).
2. **The Grotto** (solo dungeon, bestowed by Jeets, contact Cellimas Villuhne): a blade trap to the
   right of the door, locked doors, monsters, a chest, Cellimas's dialogue and weapon reward.
3. **Korthos Village** (snowy side): leave the Grotto and talk to Randall near the exit.

## Fixed in this branch

| Problem | Cause | Fix |
|---|---|---|
| Entering the Grotto loaded the beach again | `the_grotto` is the start zone (beach file `grotto_zone_spawn.json.gz`), so the dungeon handoff, beach portal and `!tp grotto` all resolved to the beach; the decoded dungeon (`data/zones/the_grotto.json.gz`) was never used | Dungeon has its own slug `the_grotto_dungeon`; `catalog_zone_slug()` maps spawns/portals |
| Falling through the map indoors | Physics replies in dungeons/interiors have a position-flags byte `0x08` + a u16 **room** (EnvCell). The server parsed every zone as outdoor, so indoor zones got a garbage spawn (~-4e12, 0, 2e19) and the room never changed | `parse_physics_75()` decodes both layouts; replies are built from each zone's captured template and match the real server byte-for-byte |
| Wrong room / floor as you walk | No room tracking; floor height from NPC positions | Room and floor height follow the real server's recorded path through the zone |
| Korthos Village position flag | Real replies use flag `0x01`; server always sent `0x00` | Per-zone template |
| Monster HP / deaths not showing | Monster updates used the player's sequence counter | Per-entity counters (see combat changes) |

## Still broken or missing (needs a decoded capture)

1. **Only the first 360 packets of each zone were imported.** The Grotto's server sent 4,218 packets
   in the real capture; 360 were kept. Everything later in the quest (monsters, traps, doors, the
   chest, Cellimas's scenes, quest updates) isn't in the server's data. Simply importing all of it
   would replay the whole walkthrough at once, so it needs splitting into "world state" vs.
   "scripted events triggered by the player".
2. **No names for anything in the Grotto (0 of 96 spawns).** Names come from `client_gamelogic.dat`
   on the player's PC. Without names, combat treats every Grotto NPC, including Cellimas, as a
   monster that can be attacked and fights back.
3. **Dialogue exists only for Jeets** (11 recorded steps). Talbron Tewn, Cellimas Villuhne and
   Randall have none; their real dialogue is in the capture beyond the imported window.
4. **No quest state**: no objectives/journal updates, no completion XP (Shipwreck Shore 470,
   The Grotto 304), no Cellimas reward choice, no transfer to snowy Korthos Village.
5. **Traps, locks and the chest** in the Grotto aren't handled.
6. **Jumping**: the server never handles a jump, and its physics replies always say "on the ground".
   Real replies carry extra velocity bits (`0x10`, `0x20`, `0x40`) that are seen in the Grotto and
   probably encode vertical motion. The client's jump input is in the Huffman-compressed movement
   frames, which need the codebook from `client_general.dat` to read.

## Next step

Record with the capture tool (`Record DDO Capture`, see README) and share the link:

- the **live game**: wake on the beach, talk to Jeets, Talbron and Cellimas, do the whole Grotto,
  talk to Randall; jump a few times on flat ground and on stairs (type `jump` as a note each time);
- **DDO Offline**: the same route, noting where things go wrong.

The uploads are already decompressed, so the missing pieces (names, dialogue, quest events, jump
input and replies) can be extracted from them without the game files.

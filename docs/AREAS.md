# Areas, NPC placement, traps and puzzles: what the client data holds

## Areas (880 of them)

- Every area is a 0x79 template with `Area_Name`, `Area_IsPublicSpace`, `Area_MaxPlayerCount`,
  teleport flags and its minimaps (`UI_Map_*_DBPC`, 0x78 records). Examples: The Harbor, Korthos
  Village, Reincarnation Grove (public, one player), Plains of Shavarath, Repository of the Eye of
  Shavarath, The Feywild, Crystal Cove, a dozen Night Revels variants, Night Revels Crypt.
- A minimap's `UI_Map_BlockOffsetX/Y` is the world block it covers; for a dungeon it is exactly the
  landblock (the Grotto: 0xa4/0xe3, cell 0x01e3a45f). Outdoor maps can be one block off.
- A position's landblock word is `<instance><Y><X><kind>`: kind 0x5f dungeons/interiors (then
  `08 <u16 room>`), 0xdf outdoors. The instance byte is arbitrary.
- The server tells the client its area with RPC interface `86aa`: method 02 (position + area id) and
  06 (area id).
- `areas.py` builds the catalog from the player's own files (cached as `area_catalog.json` next to the
  database) and makes a zone stream for any dungeon/interior area: the Wavecrest Tavern's entry with
  only the player kept, every position moved to the area's hub room, the area id swapped. In game:
  `!tp Reincarnation Grove`. Outdoor areas aren't handled yet.

## NPCs, monsters, chests: not in the client

Server-created objects link to a "static" id `<index> 00 00 <instance> <block u32>`, where the block
word is `0x04000000 | region << 20 | XXYY << 4 | kind`. Those indices (0x19-0x5c in the Hall of
Heroes) are not among the block's placed objects (which start at 390): spawn points are server data.
The client does have who an NPC is (weenie templates: name, look, stats) and, per quest, its giver
(`Quest_QuestBestower`) and areas (`Quest_AreaList`), but not where anyone stands.

## Traps, skills, puzzles

- Trap objects are server-created; their templates carry `Spell_SaveDC` (18 for the Grotto's blade
  traps and control panel) and `Toggle_CanBeDisabled`. Damage and trigger volumes are server data.
- A control panel's `Usage@Usable.m_didAction` is 0x7000019D "Disabling device..." (2 s, Disable
  Device, INT, not untrained). `skills.py` turns any such object use into the progress bar and a
  d20 + ranks + ability check against the DC (natural 1 or 5 below the DC: critical failure).
- Puzzle templates exist (`PuzzleWheel_Color`, `FloorPuzzle_*`, `Puzzle_Success_Count`) but their
  rules run on the server.

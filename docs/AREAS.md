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

## NPCs: the world places table has everyone with a map note

client_general.dat's world places table (0x0E000006) is the data behind minimap notes. Each entry
gives the area, object template, landblock, room, position, rotation and the note's label. Entries
whose template is an agent (template header script package 1177) are real NPCs: 3,351 placements
of 1,804 NPCs in 330 areas, among them every quest giver, trainer, vendor, banker and auctioneer
with a map note. Jeets Shimis's entry on Shipwreck Shore, (48.0, 125.9, 208.0) facing 200.8
degrees, is exactly where the live server spawned him in the recording.

`npc_places.py` builds the catalog from the player's files (cached as `npc_places.json`) and makes
the two spawn messages the live server sends: a position message (`53`) and a create message
(`80 83`) with the template and a static id `<u24 index> <instance> <block>`, block =
`0x04000000 | region << 20 | X << 12 | Y << 4 | kind` (kind 0 outdoors, 8 inside). For Jeets the
result is byte-identical to the recording apart from the object id and the server's ground snap.
Areas entered with `!tp` get their map-note NPCs, and recorded zones get the ones the recording
lacks (the recorded Harbor creates 12 objects; its area has 120 map-note NPCs).

NPC templates also carry what the NPC does: `Shop_Array` and `Creation_Array` (a vendor's stock,
with quantities), `Inventory_MaxShopSlots` (bankers), `Quest_BestowList` / `Quest_AdvanceList`,
`Title`, `Usage@Usable.m_didAction` (0x7000351C, the talk action).

`vendors.py` turns a vendor's template into its stock and prices: item value times the shop
table's `Shop_Sell_Modifier` (311 vendors, 17,653 stock entries). Until the shop window's messages
are recorded, `!shop` lists the selected vendor's stock and `!buy <number or name>` buys one item,
paid in gold and delivered to the backpack like store items.

Still server data: monsters, chests, and NPCs without a map note (ambient townsfolk, quest NPCs
inside dungeons); conversation trees for most NPCs (their lines are in the string tables, the order
isn't); the vendor buy/sell protocol (needs a recording of a purchase).

## Traps, skills, puzzles

- Trap objects are server-created; their templates carry `Spell_SaveDC` (18 for the Grotto's blade
  traps and control panel) and `Toggle_CanBeDisabled`. Damage and trigger volumes are server data.
- A control panel's `Usage@Usable.m_didAction` is 0x7000019D "Disabling device..." (2 s, Disable
  Device, INT, not untrained). `skills.py` turns any such object use into the progress bar and a
  d20 + ranks + ability check against the DC (natural 1 or 5 below the DC: critical failure).
- Puzzle templates exist (`PuzzleWheel_Color`, `FloorPuzzle_*`, `Puzzle_Success_Count`) but their
  rules run on the server.

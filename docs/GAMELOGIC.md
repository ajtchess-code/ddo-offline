# Game-logic data: what's decoded

December 2026, from the player's own install. Decoders in `ddo_offline/` unless noted.

| Data | Where | Status |
|---|---|---|
| Object templates (0x79), 206,593 | client_gamelogic.dat | Complete for 99.9% — [TEMPLATES.md](TEMPLATES.md) |
| Template headers (0x70) | client_gamelogic.dat | Script package (kind) and template links; rest not decoded |
| Property definitions (0x34000000), 51,035 | client_gamelogic.dat | Complete (`property_schema.py`) |
| Enum names (0x23), 560 tables / 50,855 names | client_general.dat | Complete (`enum_reader.py`) |
| Entity descriptions (0x47), 24,902 | client_gamelogic.dat | Complete: kind, visual description (0x1f), properties, movement preset (`gamelogic_records.parse_entity_desc`) |
| Movement / controller presets (0x78), 1,066 | client_gamelogic.dat | Complete (property records) |
| Script library (0x56000000) | client_gamelogic.dat | Container, section map and its 1,947 text strings; bytecode not decompiled |
| Node-graph scripts (0x07), 36,044 | client_gamelogic.dat | Text (designer comments, node names) and referenced properties; graph not decoded |
| Dialogue / logic graphs (0x0c), 21,524 | client_gamelogic.dat | Same as 0x07 |
| Rooms, room meshes, floors, walls | client_cell_N.dat, client_general.dat | Complete for collision — [ROOMS.md](ROOMS.md) |
| Terrain | client_cell_N.dat | Complete — [TERRAIN.md](TERRAIN.md) |
| 99×99 tiles (0x805N) | client_cell_N.dat | Layout only, see below |
| Objects placed in dungeon blocks | client_cell_N.dat | Partly, see [ROOMS.md](ROOMS.md) |
| Animations (0x05), meshes (0x06) | client_anim.dat (11,093), client_mesh.dat (1,971) | Readable since the reader fix below; formats not decoded |

## Script library (WLIB)

`u32 did, "BS", 2 bytes, u32 version (38), u32 checksum`, then sections, each
`u32 0xFEDC1234, u32 type, u32 size, data`:

| Type | Size | Contents |
|---|---|---|
| 1 | 1.26 MB | bytecode, 316,024 words |
| 2 | 167 KB | 1,947 UTF-16 string literals: log and error messages, admin and chat command help (372 lines of `/command` usage) |
| 16 | 717 KB | per-class tables of bytecode offsets (vtables) |
| 64 | 12 B | version numbers |
| 512, 1024 | 13 KB each | debug tables keyed by name hashes |

In `dndclient64.exe` (build 8200.0054.6064.4007) the loader is at `0x140c4fa40`: it checks
version 38 and the section marker, and hands each section to `0x140c4f410`. The opcode dispatch
hasn't been found yet (no bounds-checked switch over ~0xAF cases; probably a handler table).

It is the same interpreter family as Asheron's Call 2 (AC2RE's `ByteStream`), but DDO's version 38
has no function or class names (only hashes) and its own instruction numbering (opcodes up to 0xAE,
AC2 stops at 0x62). Decompiling it means reverse-engineering the interpreter in `dndclient64.exe`.
The string table already shows the admin command set (`/generator`, `/dungeonevent`, `/setXPScale`,
`/epicdestiny`, `/favor`, `/monstermanual` ...), useful for building the offline server's own.

## Node graphs (0x07, 0x0c)

Visual scripts: nodes with ports, length-prefixed designer comments and node names, and embedded
property lists. 0x07 drives effects, sound and music (e.g. "Place a mesh fx on each scriptlet port",
"14% chance to instantly kill"); 0x0c drives NPC dialogue and logic (option nodes with
`GCParam_*` skill checks, response text and end-conversation flags; "Check the 1st quest in the
Saga..."). Inside graphs some values are packed more tightly than in templates (a 64-bit field can
take one byte), so the embedded property lists don't decode with the template decoder yet.

### Dialogue

The node type is the byte after `01` at the start of each node, from the enum `0x230000d7`
(`gamelogic_records.SCRIPT_NODE_TYPES`: Conversation 52, Label 48, Goto 49, Switch 15,
SetProperty 24, GameCallback 20 ...). `gamelogic_records.dialogue_flow` lists a graph's labels,
NPC lines, player options and jumps in order. 813 graphs hold dialogue (about 4,700 lines and 480
options: tutorials, service menus, hub and some quest conversations). Most NPC conversation trees
aren't in the client: their text is in the string tables, but the order comes from the live
server, so captures are the source for those.

## 99×99 tiles (0x805N XXYY)

One per 3×3 block of landblocks (ids step by 3). `u32 did, u32 9801`, then 99 × 99 five-byte
samples — a smoothly varying u16 and three bytes that look like a unit normal (0x7F = 0, 0xFF = 1,
"up" in the second byte) — then a short tail with floats (bounds). The u16 doesn't line up with the
terrain grid at any spacing or orientation tried, so this is probably a lower-detail or pre-lit
terrain for far views. Not needed by the server.

## File reader fixes (December 2026)

- Directory nodes in files with 17 KB blocks (client_anim.dat, client_mesh.dat) link children
  bigger than the reader allowed, so it never left the root: 13 and 21 records instead of 11,093
  and 1,971.
- Records stored in several pieces weren't reassembled. Two layouts exist (see
  `TurbineDatArchive.read_contiguous_record`): a backward chain in client_local_*.dat (786 string
  tables, 13,319 strings recovered: 425,694 English strings in all) and a piece table in
  client_gamelogic.dat (the 0.1% of templates that didn't decode).

## Graphics, animation and world data (client_general.dat, client_anim.dat, client_mesh.dat)

Checked on exports of the player's own files (all of client_general.dat except render materials,
and samples of the others). Readers in `graphics_records.py` and `havok_tagfile.py`.

| Range | What (AC2 name) | Count | Status |
|---|---|---|---|
| 0x04 | setups: Havok `hkaSkeleton` (bone names, reference pose) + DDO tail (attachment points, bounds) | 14,734 | Skeleton 100%; tail not decoded |
| 0x05 | animations: `f32 duration, u32 tracks, u8, u32 size`, Havok `hkaSplineCompressedAnimation` / `hkaInterleavedUncompressedAnimation`, per-bone tail | 11,093 | Header and Havok fields for 95% of a 1,848 sample; no event markers |
| 0x2a | sound info (AC2 layout + max distance), pointing at 0x0a Ogg Vorbis files | 28,519 | 100% |
| 0x31 | material instances | 6,509 | 100% |
| 0x40 | render textures (mip levels of 0x41 surfaces) | 25,666 | 99% |
| 0x1f | visual descriptions | 14,700 | Links to setups only; layout differs from AC2 |
| 0x0e000006 | world places: area, object template and position of every map note, waypoint, random-encounter point, door, chest, prisoner, puzzle piece ... | 10,636 | 99.4% of entries (`parse_places_table`); tail (map-note text, icon) not decoded |
| 0x35000000 | game time: day length 7,347 s, 360-day year | 1 | Partly |
| 0x0e, 0x0f, 0x11, 0x12, 0x14–0x19 | name/places/taboo tables, regions, scene, terrain, encounter, sky, water, fog, property, block-map descriptions | a few each | Identified only |
| 0x01, 0x02, 0x06 | room meshes (collision decoded, render part not), scenes, meshes | 556 / 484 / 1,971 | |
| 0x1a, 0x1d, 0x20, 0x21, 0x28, 0x30, 0x32, 0x39, 0x42, 0x51 | day descriptions, keymaps, appearance tables, UI scenes, input mappers, material modifiers, motion interpolation, particle systems, fonts, action maps | | Identified only |
| 0x2b, 0x2d | render materials and shaders (compiled HLSL) | 375 / 4 | Identified only |
| 0x66 | unknown, 8,255 records of floats with no id header | | |

The places table gives positions for content we haven't captured: 3,987 random-encounter points,
555 points of interest, 258 waypoints and hundreds of named objects across 540 areas.

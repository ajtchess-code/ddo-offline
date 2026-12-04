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

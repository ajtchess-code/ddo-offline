# Game-logic data: what's decoded

December 2026, from the player's own install. Decoders in `ddo_offline/` unless noted.

| Data | Where | Status |
|---|---|---|
| Object templates (0x79), 206,593 | client_gamelogic.dat | Complete for 99.9% — [TEMPLATES.md](TEMPLATES.md) |
| Template headers (0x70), 206,593 | client_gamelogic.dat | Complete: typed 9B dependency links, WLIB package payload, 274,190 inventory containers, and 2,435,234 property override bindings (`gamelogic_records.parse_template_header_full`, 206,593/206,593) |
| Property definitions (0x34000000), 51,035 | client_gamelogic.dat | Complete (`property_schema.py`) |
| Enum names (0x23), 560 tables / 50,855 names | client_general.dat | Complete (`enum_reader.py`) |
| Entity descriptions (0x47), 24,902 | client_gamelogic.dat | Complete: kind, visual description (0x1f), properties, movement preset (`gamelogic_records.parse_entity_desc`) |
| Movement / controller presets (0x78), 1,066 | client_gamelogic.dat | Complete (property records) |
| Script library (0x56000000) | client_gamelogic.dat | Complete instruction set; all 12,316 functions disassemble and decompile to pseudo-code (`wlib_disasm.py`, `tools/wlib_dump.py`) |
| Node-graph scripts (0x07), 36,044 | client_gamelogic.dat | Complete node graphs via `script_graphs.parse_script_table` (~99.3%) + text/properties |
| Dialogue / logic graphs (0x0c), 21,524 | client_gamelogic.dat | Complete node graphs via `script_graphs.GraphReader` (~99.7%) + conversation lines |
| Rooms, room meshes, floors, walls | client_cell_N.dat, client_general.dat | Complete collision + full `0x01` BSP/portals/walls/properties/embedded `0x06` render meshes (`graphics_records.parse_room_mesh_full`, 556/556) — [ROOMS.md](ROOMS.md) |
| Terrain | client_cell_N.dat | Complete — [TERRAIN.md](TERRAIN.md) |
| 99×99 tiles (0x805N) | client_cell_N.dat | Layout only, see below |
| Objects placed in dungeon blocks | client_cell_N.dat | Partly, see [ROOMS.md](ROOMS.md) |
| Animations (0x05), 11,088 | client_anim.dat | Complete container (`parse_animation_container`: 11,088/11,088, including 591 dual-Havok records and per-bone float blend weights) + Havok metadata via `parse_animation` |
| Meshes (0x06), 1,971 | client_mesh.dat | Material tables, geometry, vertex attributes, welded topology, and spatial payload framing for all indexed records. |
| Map block metadata (0x801N), 260,100 | client_map_N.dat | Record lengths, block coordinates, and a verified Area_Data selector via `graphics_records.parse_map_block` |
| Narration cues (0x2a) | client_general.dat | The 32-byte form links to a media DID at byte offset 28 |
| Audio records (0x0a) | client_sound.dat, client_sound_aux_1.datx, client_local_English.dat | Ogg/RIFF payload follows DID + length; 8-byte trailer is `u32 format_enum` (`9`=WAVE, `10`=DMAP, `11`=Ogg/Vorbis) + `u32 0` |

On the December 2026 install, the two auxiliary DATX files have 32-bit
superblocks. Their declared 32-bit file lengths and directory roots match the
files. The archive reader checks the header before falling back to the suffix,
which exposes 4,359 records in the high-resolution auxiliary archive and 1,702
in the sound auxiliary archive.

Archive metadata record `0xFFFF0005` contains a 16-byte Windows-layout
GUID, a little-endian u32 zero-based volume index, and a u32 volume
count. Seventeen installed files carry the record and form 15 logical
archives. Sound and high-resolution textures each share their GUID with
an auxiliary volume at index 1. `client_mesh.dat` has no such record.

Primary-volume metadata `0xFFFF0001` begins with the current iteration
and its negation (both signed 32-bit), a u32 marker of 1, and a u32 entry
count. Each entry holds a u32 iteration and an eight-byte token. All 15
installed primary volumes with the record hold 11 ascending iterations
ending at the current one. Both auxiliary records start with three
32-bit words and end with an 11-entry history whose last iteration/token
pair matches the primary volume. Between the header and history count
is a signed word stream. A positive word names a single iteration. A
negative word specifies a run length, followed by its first iteration.
The decoded lists account for 269 absent iterations in high-resolution
textures and 91 in sound. All are absent from the respective directory
indexes. Seven other directory gaps are outside those lists. The
token calculation and full meaning of the auxiliary header remain open.

Use `tools/quest_dat_dump.py <install> 7000B56F --area 7000B569 --out <file>`
to inspect the Misery's Peak story and dungeon templates alongside island
placements, cell objects, and narration asset links. `DungeonEvent_ID` comes
from enum `0x23000129` in `client_general.dat`. Named placement matches and
entrance candidates describe what is present in the client files. Scripted
event producers and instance-layer activation still need tracing before those
records can drive a quest.

Use `tools/quest_catalog_dump.py <install> --out <directory>` for the
full quest template catalog. It joins package 359 headers to their
`0x79` properties, resolves English strings and enum values, and records
DID candidates with their property paths and archive locations. On the
installed build, all 2,586 quest templates decode through their declared
property count, including 752 marked as dungeon quests. Among direct
property reference candidates, 254 distinct IDs are absent from the
searched game logic, general, English, and sound archives. These are
150 sound cue IDs and 104 string table IDs. The catalog records static
references. It does not establish which instance script fires a condition.

## Mesh geometry

The material table is followed by one vertex group per material. A group begins
with a modifier DID and vertex count. Vertex positions are the first three
floats of each vertex. Six floats give the group's bounds, followed by a u32
count and that many metadata words. After all the vertex groups comes one
index group per material, each with a u32 count and u16 triangle indices.
The modifier selects the vertex layout independently for each group.

| Modifier word | Stride | Vertex data |
|---|---|---|
| `0x00000112` | 32 | Position, normal, UV |
| `0x30000112` | 56 | Position, normal, UV, tangent, bitangent |
| `0x30000152` | 60 | Same as the 56-byte form, with four color bytes before the UV |
| `0x30010112` through `0x30040112` | 61, 66, 71, 76 | Same as the 56-byte form, followed by 1–4 joint index bytes and then the same number of float weights |

The parser verifies stored bounds and triangle index ranges. The full archive
check found 223 mixed-stride meshes. It verified 498,261 weighted vertices
and matched the extra word count to the number of nonzero weights in all
1,165 groups with influences. The mapping represented by those extra words
remains open.

The render triangle groups are followed by a u32 section count, then 2,843
sections across the installed archive. Each section starts with a u32 kind,
a u32 descriptor count and 13-byte descriptors (`u8 tag, 3 × u32 group
references`). A presence byte introduces optional welded topology.

- The topology contains counted vertex references (`u8 group, u16 vertex`),
  triangle corners (`u16 welded vertex, u16 edge`, three per face), and edges
  (`u16 start vertex, u16 face, u16 end vertex, u16 opposite face`).
  The opposite face is `0xFFFF` on a boundary. Every corner-to-edge reference
  agrees with face orientation in the decoded archive. Render vertex references
  remain raw because some indices exceed their indicated group's vertex count.
- After topology, presence bytes describe an optional spatial payload. Its
  wrapper contains three origin floats, a scale float, a u32 byte length, and
  opaque code. The reader extracts 2,172 such blocks. It retains the occasional
  `01` between sections or at the record end without interpreting it.

The spatial code uses Havok MOPP opcodes. In the inspected
`dndclient64.exe`, Ghidra's cross-references to `hkpMoppCommands`
(`0x1412E3340`) identify a reflection descriptor at `0x1412E8B58`.
It points to 92 entries at `0x1412E7BF0`. Each entry consists of a
little-endian u32 opcode, four padding bytes, and a u64 name pointer.
Use `python tools/mopp_opcodes.py <client-exe> 1412E8B58` to extract the
table for this build. All 2,172 mesh payloads start with a reflected
double-cut opcode (2 X, 62 Y, and 2,108 Z). At the root, each axis
double cut is three bytes: opcode, lower byte, upper byte. The reader
consumed 6,326 root cuts across the archive. Each payload uses each
root axis at most once, and all lower bytes are at most their upper
bytes. The offline inspector walks both forward branches for the
supported split instructions and tracks terminal offsets. It verifies
the terminal indices against the welded face table for 1,737 payloads
with direct indices. Another 102 use grouped shape keys: upper bits
select the ordinal in the section's group descriptors, and the lower
20 bits select a triangle within that group. The decoder checks those
keys against independent render-group triangle counts and the welded
face total. Another 287 payloads point to valid triangles but omit some
faces from the tree. At least one omitted face has nonzero area.
Three more payloads have grouped keys that match their render-group
ranges even though the render groups and welded face table have
different totals. The 43 payloads with empty welded tables pass
against the render groups. These checks cover all 2,172 payloads,
but traversal does not evaluate spatial queries.

Root cut coordinates convert to mesh coordinates as
`axis_origin + encoded_byte * 65536 / scale`. The resulting interval
encloses the full referenced render-group bounds for 6,325 of 6,326
root cuts. The remaining cut is the Z interval of `0x0600622E`.
It encloses every triangle referenced by the tree. The render-group
vertices outside that interval belong to triangles omitted by the tree.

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
version 38 and the section marker, and hands each section to `0x140c4f410`.

It is the same interpreter family as Asheron's Call 2 (AC2RE's `ByteStream`), but DDO's version 38
has no function or class names (only hashes) and its own instruction numbering. The string table
shows the admin command set (`/generator`, `/dungeonevent`, `/setXPScale`, `/epicdestiny`,
`/favor`, `/monstermanual` ...), useful for building the offline server's own.

### Instruction set

The interpreter is a threaded loop at `0x140305850`: it reads a 32-bit word, advances 4 bytes and
jumps through a 224-entry handler table (image offset `0x30a434`, opcodes `0x00-0xdf`,
`0xc0-0xc3` unused). Each handler was read and named in `wlib_disasm.NAMES`.

- Word: opcode (bits 0-7), tag (8-15), signed immediate (16-31). Ten opcodes take 1-2 operand
  words; the four switch opcodes carry `default, count` and a case table.
- Stack cells are 8 bytes: a 32-bit value plus a type tag (1 object handle, 2 int, 3 float,
  0x82/0x83 halves of a 64-bit int/double). The null handle is -1.
- Most operations come in 32/64-bit pairs (`add` 0x17, `add64` 0x18 ...); float and double have
  their own (`fadd` 0x27, `dadd` 0x28 ...).
- `enter` (0x10) starts each function; its operand is `argument bytes << 16 | local bytes`. The
  last argument pushed is the receiver (`this`, slot -1); members are read with
  `load_self_member` (0x4c, `this.mN`) and `load_member` (0x4a, `obj.mN`). Member, index and
  dynamic-slot stores leave the value on the stack (assignment expressions).
- Branches are relative to the next word, in bytes. All 16,445 branch targets in the library land
  on instruction boundaries, which confirms the instruction lengths. 0xc4-0xd7 are fused
  compare-and-branch.
- `call` (0x16) takes a bytecode offset; `call_native` (0x15) takes a native id and the argument
  bytes in the immediate; `call_method` (0x14) calls a method by number on an object (the
  property system's typed getters use it).
- Natives are registered by the exe (3,206 of them, ids `group << 16 | index`; there are no names).
  Group 0x53 is the math library, named from the code (round, max, min, floor, pow ...).
  Group 0x102 holds the property setters.

### Pseudo-code

`wlib_disasm.pseudocode()` turns a function's stack code into statements and
`auto_names()` names 1,140 property getters, 34 setters and 36 `compute_*` functions from the
property ids they pass. Output reads like `local2 = this.m5.get_Combat_InnateArmorBonus()` /
`return math.max(local0, local2)`. For example, the armour part of AC (`@5f170`) works out as

    innate = round(Combat_InnateArmorBonus × (1 + Effect_Innate_Armor_Bonus_Adjustment))
    worn   = round((Combat_ArmorBonus + second item's armour bonus (probably the shield)
                    + Combat_EnhancementBonus)
                   × (1 + Effect_Item_Armor_Bonus_Adjustment))
    armour = max(worn, innate)      (innate alone when check fn_b6a10 fails, probably 'no armour')

so innate armour and worn armour don't stack. (Summarised here rather than quoted, since the
pseudo-code is derived from the client.)

Formulas found this way include total AC (10 + 14 terms, times `Effect_Armor_Class_Adjustment`),
blocking damage reduction (shield BAB/2 + 2, two weapons BAB/3 + 2, otherwise BAB/5 + 1),
maximum hit points and spell points (base + feats + ability + fate points from level 20 + reaper
bonus, then scalars), critical range, and attack bonus by weapon kind.

`python tools/wlib_dump.py 56000000.bin --props 34000000.bin --out wlib.txt` writes the whole
library (`--asm` for the instruction listing, `--grep` / `--function` to filter). The output is
derived from the client: keep it local.

`call_method` dispatches through the receiver's class method table. Section 16 holds those
tables (a count byte, then that many u32 bytecode offsets, -1 for abstract slots; found by
scanning, 1,219 tables). Overrides of one slot share a signature in most classes, so the
pseudo-code takes the most common one that fits the stack. Natives are named in groups from
how the bytecode uses them (`str.concat`, `prop.set`, `cmd.register` ...; `?` = less sure).
Switch targets count from the end of the case table.

`ddo_offline/rules.py` reimplements the formulas found so far (AC parts and total, blocking DR,
max HP / SP, attack bonus by weapon kind, critical threat range, save abilities) and reads weapon
numbers from each weapon's template; `world_combat` uses it. Saves, attack and damage bonuses
themselves are server-set properties: the client only shows them.

Not known yet: most native names, class names (section 16 has only offsets), and what a few
checks mean (e.g. the reduced-blocking condition).

## Named ids (0x28, client_general.dat)

The game's own names for about 2,600 records (`did_mapper.py`). 0x28000000 lists the categories,
each pointing at its own 0x28 record: EMAPPER names 263 enum tables (`AbilityType` 0x23000009,
`WeenieType`, `LogType` ...), UNIQUEDB 409 singletons (`WorldEntityDefaultProperties`,
`PlacesTable`, `MapNotes`), WEENIECONTENT 1,111 templates, FEAT 363 feats, plus string tables,
UI layouts, fonts, key maps, regions, music, and COMPRESSIONDICTIONARY (the network Huffman tables
0x0e010000-2). Format: repeated groups of `(u8, packed count, (u32 key, u32 did)...)` then
`(u8, packed count, (u32 key, packed length, name)...)`.

## Node graphs (0x07, 0x0c)

Visual scripts: nodes with ports, length-prefixed designer comments and node names, and embedded
property lists. 0x07 drives effects, sound and music (e.g. "Place a mesh fx on each scriptlet port",
"14% chance to instantly kill"); 0x0c drives NPC dialogue and logic (option nodes with
`GCParam_*` skill checks, response text and end-conversation flags; "Check the 1st quest in the
Saga..."). Inside graphs some values are packed more tightly than in templates (a 64-bit field can
take one byte), so the embedded property lists don't decode with the template decoder yet.

The client's reflection for `ConversationScriptNode` (registered at 0x14044f1c0) names a
conversation node's fields: `DefaultValue`, `DialogText` and `EndText` (StringInfo), `EmoteScript`
(DID) and `Speaker`. In the data a Conversation node reads `01 34 <u32 0x4ba> ff ff ff ff 00
<DialogText> 00 <EndText>`, each StringInfo as `<token> <table> 00 01 00`.

What else the client's reflection says about the graph format (registration functions in
`dndclient64.exe`, found from the class-name strings):

- `ScriptNode` (0x1404582c0), the base of every node, in serialized order: `DrivenProperties`,
  `ScriptletDrivenProperties` (property bundles, `01 <count> (u32 field id, u32 property)...`),
  `ScriptletParameters`, `UseParentIntensity` (bool), `IntensityMultiplier`,
  `IntensityMultiplierVariance`, `Probability` (f32), `Comment` (packed string), and a u32 node id.
  A node's own fields come first, then these; every node ends `... 00 00 80 3f 00 00 00 00 00 00 80
  3f <comment> <u32 id>`, followed by its ports (a leaf ends `00 00 00 00 00 00 00 00`).
- `ResponseScriptPort` (0x1404578c0), a player's answer: `ResponseText` (StringInfo, field 0x4b1),
  `EmoteScript` (0x4b2), `CallProperties` (property-to-property copies) and `Order` (0x4ba).
- `ScriptPort` (0x140458df0) adds one u32; ports either hold a list of targets or one target, and
  targets are nested inline (the graph is stored as a tree).
- `DrivenProperties` entries name which field a game property drives: a Conversation node's
  `01 01 b0 04 00 00 41 4f 00 10` makes `DialogText` (0x4b0) come from property 0x10004F41.

**Graph reader (December 2026).** `script_schema.py` reads every script class's field list
from the player's `dndclient64.exe` (87 node and port classes, with property ids and parents) by
byte patterns in each registration function; `script_graphs.py` walks whole graphs with it:

    graph := u8 root count, nodes, u32 dependency count, u32 dependency DIDs
    node  := u8 type, own fields, parent fields, ScriptNode fields (above), u32 id,
             one or more port lists (u32 count, ports)
    port  := u8 kind, the port class's fields + u32 kind (generic ports have neither),
             u8 target count, nodes

Port kinds come from each node's port factory (Conversation: 1 generic, 0x1A response; game
callbacks: 1 generic, 2 value, 4 target; when: 6). Target ports (kinds 4 and 0x13) hold
*script targets* instead of nodes: `u8 type` (enum 0x230000D8: Child, Link, Initiator,
Property, This, Monitor, Filter, Random, Fit, Sequence, Combination, DistanceFit, ThePlayer,
Parameter), the target class's fields, `u32 child count`, children. A switch's value port has
three layouts after its typed values: RampOut, Delay; names (u8 count + name ids), a u32 value,
operator, RampOut, Delay; or names (u8), values (u8 count + typed values), operator, RampOut,
Delay. While nodes hold typed value lists too. Run-script ports may hold script targets alone.

Field details found in the client: a *waveform* (data type 10) is a u32 wave type (None, Speed,
Noise, Sine, Square, Bounce, Perlin, Fractal, FrameLoop, Keyframe); None carries only the base
value, every other type carries ten floats (base, amplitude, phase, frequency and roughness, each
with its velocity). Data type 13 (cooldown timers and other `*_Time` properties) is an f64 here.
A typed value whose property id is 0 has no value. `UNIQUEID` is a 16-byte GUID. Fields that the
client registers without a name (CameraShake's Y and Z offsets, three Beam fields) are still
serialized; a component of the property before it follows that property. Particle nodes carry
one more byte (0 or 1) after the node id.

21,451 of the 21,524 0x0c graphs (99.7%) parse end to end (ports with one 4-byte value -- a
timer's time, a random port's weight, an order -- and run-script result ports included), among them six of the eight with NPC
lines: the guild account, the Silver Flame healer (cure, restoration, remove blindness /
disease / curse with prices), and the tutorial and services menus. `tools/conversation_dump.py`
prints them as NPC lines and player answers. No client record names which NPC uses which
graph: the server attaches them. `npc_conversations.py` plays a graph live for NPCs mapped to one
by hand (Brother Augustus of the Silver Flame, in the Harbor, uses the healer graph 0x0C00215E):
the client's own lines and answers, through gotos, labels and `Goto_Root`; side effects (gold,
healing) aren't run yet. 0x07 records
are script tables. Versions 1 and 2: `u32 version`, `u8 include count` + included table DIDs,
packed entry count, one packed key, entries (u32 event property, node list; an entry at the very end
may stop after its event), trailing tables, then the dependency list (absent when nothing follows
the entries). Version 4 holds no graphs: includes, `u32 0`, `u8 flag`, `u8 count`, then
(`u32 property`, `u32 n`, n DIDs) -- property-to-template/script lists. `parse_script_table`
reads 35,791 of the 36,044 (99.3%).

### Random encounters and crafting devices

The places table also holds 4,059 random-encounter points (templates of script package 2761,
`Name` RandomEncounter, with `Encounter_Monitor` boxes) and 93 crafting devices (package 2109).
What spawns at an encounter point is server data: the client's generator templates
(`Generator_IsAGenerator`, 24 of them) are generic and carry no spawn lists.

### Dialogue

The node type is the byte after `01` at the start of each node, from the enum `0x230000d7`
(`gamelogic_records.SCRIPT_NODE_TYPES`: Conversation 52, Label 48, Goto 49, Switch 15,
SetProperty 24, GameCallback 20 ...). `gamelogic_records.dialogue_flow` lists a graph's labels,
NPC lines, player options and jumps in order. 813 graphs hold dialogue (about 4,700 lines and 480
options: tutorials, service menus, hub and some quest conversations). Most NPC conversation trees
aren't in the client: their text is in the string tables, but the order comes from the live
server, so captures are the source for those.

## 99×99 tiles (0x805N XXYY)

One per 3×3 block of landblocks (IDs step by 3). All 7,381 records start with a DID and
a count of 9,801, followed by five bytes per sample. The first two bytes are a little-endian
word. The next three are unsigned normalized vector components in stored order, with the
middle component pointing up. Samples are stored in nine contiguous 33 × 33 blocks.
The sample word uses the standard terrain height scale, confirmed against the minimum and maximum
stored for all 66,429 primary landblock bounds.

The last six words provide up to three render textures, up to two render surfaces, and a
regional `0x27` record ID. All 7,458 distinct surface links and all regional links resolve.
Of 7,702 distinct texture links, 7,636 resolve in the general archive. The intervening payload contains per-landblock bounds and four render LOD index ranges.
There are 77 optional secondary grids, 888 water heights, and 83,806 instance records.
Each water height key resolves through the region descriptor's `0x16` water table.
The height floats match an 8-bit grid of `value × 1000 / 255` metres. Each water table entry
links to a `0x31` material and `0x47` entity description. All 61 pairs resolve.
All instance keys resolve in the associated regional companion. The last float and flag
in each instance still need interpretation. The 172 regional records contain 1,325 entries of `u32 key, u16 index, f32, f32`,
followed by two optional texture IDs and two floats. All 158 distinct companion textures resolve.
The semantics of the companion keys and float pairs remain open.

The corresponding `client_map_N.dat` water fields are an unsigned height byte and a water key
at payload offsets 4 and 5. All 7,172 nonzero keys resolve. Of 6,220 keyed landblocks covered
by a tile, 4,717 match an identical key and quantized height in the tile. Region 1 accounts for
2,212 matches out of 2,229 covered landblocks. Some map and tile values differ.

## Regional sky and day descriptions

The four `0x15` regional sky tables contain 323 sky-to-day links. Every day DID resolves,
including Korthos to `0x1A00002C`. The 169 day records contain 788 keyframes, 7,705 color
entries, and 23 extended waveforms. Each record ends with a counted sky-object table and a
final float. All 1,419 object references were extracted, and 1,417 resolve to an entity
description in the installed game-logic archive. Individual environment parameters and
object modifiers still need interpretation.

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
| 0x04 | setups: Havok `hkaSkeleton` (bone names, reference pose) + full DDO tail (bone-to-slot table, 52B hooks, optional 44B bone transforms, collision boxes/spheres/cylinders/OBBs, `0x66` collision mesh DID, bounds, and `0x06` render mesh DIDs) | 14,734 | 100% (`parse_setup` + `parse_setup_tail`; all 14,734 tails decode end-to-end) |
| 0x05 | animations: `f32 duration, u32 tracks, u8 has_secondary, u32 size`, 1–2 Havok tagfiles, packed per-bone float blend weights | 11,088 | 100% container (`parse_animation_container`: all 11,088 including 591 dual-Havok); Havok metadata via `parse_animation` |
| 0x2a | sound info (AC2 layout + max distance), pointing at 0x0a Ogg Vorbis files | 28,519 | 100% |
| 0x31 | material instances | 6,509 | 100% |
| 0x40 | render textures (mip levels of 0x41 surfaces) | 25,666 | 99% |
| 0x1f | visual descriptions: bitmask header (`parent_did`, `scale_xyz`, `scale_a`/`scale_b`, `0x20` appearance tables + float modifiers, `0x04` setup groups) | 14,700 | 100% (`parse_visual_description`; all 14,700 records decode end-to-end) |
| 0x0e000006 | world places: area, object template, position, rotation, label StringInfo, `0x41` icon DID, and flags of every map note, waypoint, random-encounter point, door, chest, prisoner, puzzle piece, NPC ... | 10,636 | 100% (`parse_places_table_exact`: all 10,636 entries / 977,940 bytes exact); NPC placements used by `npc_places.py` (see AREAS.md) |
| 0x35000000 | game time: day length 7,347 s, 360-day year | 1 | 100% (`parse_game_calendar`) |
| 0x0f | Region descriptors and linked regional tables | 4 | All eight links per descriptor resolve. Region 3 and 4 table suffixes vary by family. |
| 0x11 | Regional scene lookup tables (`key` → weighted `0x02` scene DIDs) | 4 | 100% (`parse_regional_scene_table`; all 463 scene references resolve) |
| 0x12 | Regional terrain biome tables (named terrain types + slope cosine threshold → `0x11` scene keys) | 4 | 100% (`parse_regional_terrain_table`) |
| 0x14 | Encounter descriptions | 4 | All four contain the label `No Encounter`. Remaining fields are preserved. |
| 0x15 | Regional sky tables (`local_sky` → `0x1A` day DIDs) | 4 | 100% (`parse_regional_sky_description`) |
| 0x16 | Regional water descriptions | 4 | All 61 entries resolve their material and entity references. Across this install, the flags and 16-byte parameter block are zero and the trailing float is always 24.0. |
| 0x17 | Regional fog profiles (default + counted 123B profiles) | 4 | 100% (`parse_fog_profiles`) |
| 0x18 | Regional property descriptions | 4 | All five value tables parse to the end. All 216 local-sky values resolve against enum `0x230001B8`, including `Korthos` in region 1. The 1,094 `Area_Data` values all resolve in the game-logic archive. Ceiling use, passability and encounter density are stored as additional value tables. The map block selects the Area_Data value through a u16 index at payload offset 9. Water height and key are at offsets 4 and 5. Other selectors and descriptor words remain open. |
| 0x19 | Named terrain materials and texture links | 4 | 1,417 named entries with resolving primary 0x40 texture DIDs. The optional second texture resolves for all 389 entries that carry it. Other per-entry fields remain open. |
| 0x1a | Sky day descriptions (keyframes, colors, waveforms, counted sky objects) | 169 | 100% (`parse_sky_day_description` + `parse_sky_day_objects`) |
| 0x02 | Recursive scene placement trees (bounds + `0x47` entity & child `0x02` scene nodes) | 484 | 100% (`parse_scene_record`; 8,633 nodes decoded across all 484 records) |
| 0x01, 0x06 | room meshes (collision shell + MOPP, BSP tree, portals, wall polygons, hull vertices, properties, embedded `0x06` render mesh + sections) and standalone meshes | 556 / 1,971 | 100% (`parse_room_mesh_full` 556/556; `0x06` 1,971/1,971) |
| 0x1d | Keymaps (name, GUID, DirectInput device GUIDs, modifier scancode masks, context action bindings) | 11 (+1 in English) | 100% (`parse_keymap`) |
| 0x20 | Appearance tables (slot groups of weighted `0x2B`/`0x30` materials, `0x06` meshes, `0x04` setups, and defaults) | 3,516 | 100% (`parse_appearance_table`; all 3,516 records decode end-to-end) |
| 0x21 | UI 3D scenes (character-select / chargen cameras, entities, lights, typed property bundles) | 7 | 100% (`parse_ui_scene`) |
| 0x22 | UI window/panel layouts in `client_local_English.dat` (canvas size, recursive widget trees, rects, `0x34` properties, states, animation/surface sub-items) | 232 | 100% (`parse_ui_window_layout`; 10,670 widgets decoded across all 232 layouts) |
| 0x33 | UI layouts (grouped `(x, y)` icon slots with normal/highlight `0x41` surfaces and property overrides) | 39 | 100% (`parse_ui_layout`) |
| 0x42 | Bitmap fonts (height, baseline, 11-byte glyph metrics, primary/secondary `0x41` atlas surfaces) | 55 | 100% (`parse_font_record`) |
| 0x51 | Input action maps (string table DID, action flags, context scale mappings, label tokens) | 2 | 100% (`parse_action_map`) |
| 0x08 | Camera presets (`entity_did`, clip planes, flags, mode 2/3/4 bodies) | 6 | 100% (`parse_camera_preset`) |
| 0x39 | Particle systems (multi-emitter waveforms including curve `wt=10`, keyframes + point clouds, bounds, `0x31` material DID) | 6,599 | 100% (`parse_particle_system`; all 6,599 records decode end-to-end) |
| 0x2b, 0x2d | Render materials (properties, 23,830 techniques, D3D9 SM1–3 / OpenGL GLSL + reflection / DXBC passes, texture stages, UV modifiers, 47B render state) and SM5 shaders | 375 / 4 | 100% (`parse_render_material` + `parse_glsl_shader_blob`: all 375 materials and 10,602 GLSL shaders; `parse_shader_record` for `0x2d`) |
| 0x0e, 0x28 | Places (`0x0e000006`), static Huffman trees (`0x0e010000..02`: 64,991 & 65,255 nodes), name rules (`0x0e200000`), taboo filter (`0x0ebada55`), named IDs (`0x28`) | | `0x0e000006` 100% (`parse_places_table_exact`); `0x0e010000..02` 100% (`parse_compression_table` + `parse_huffman_tree`); `0x0e200000` 100% (`parse_name_rules`); `0x0ebada55` 100% (`parse_taboo_filter`, 4,456 words); `0x28` 100% |
| 0x58000000 | Locale formatting rules in `client_local_English.dat` (digits, separators, grammar tags, default font `0x42000010`) | 1 | 100% (`parse_locale_rules`) |
| 0x43001000, 0x76 | Property group table (`0x43001000`) and WLIB package singletons (`0x7600009B`, `0x760000BB` chat macro tokens `;target`, `;loc`) in `client_gamelogic.dat` | 1 / 2 | 100% (`parse_property_group_table`, `parse_package_singleton` in `gamelogic_records.py`) |
| 0x66 | collision meshes: packed vertices, packed triangles, Havok MOPP spatial tree (`origin`, `scale`, bytecode) + optional trailing `0x01` marker | 8,255 | 100% (`cellmesh.parse_physics_mesh_full`, 8,255/8,255; 8,244/8,255 MOPP triangle terminals verified via `mopp.verified_triangle_terminals`) |
| 0x30 | Material modifier fields with numeric keys and typed payloads | 12,535 | All 12,535 records parse to the end, yielding 50,619 fields. The numeric keys and footer semantics need verification. |
| 0x32 | Render LOD class table keyed by enum 0x23000032 | 1 | All 22 rows decode. The eight values per row retain their stored order. |

The places table gives positions for content we haven't captured: 3,987 random-encounter points,
555 points of interest, 258 waypoints and hundreds of named objects across 540 areas.

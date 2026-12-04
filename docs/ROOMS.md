# Dungeon and interior rooms

Dungeons, taverns and other interiors (landblock words ending `..5f`, position flags `0x08`) have no
terrain. Their floors come from the rooms ("EnvCells", the Asheron's Call 2 name) the dungeon is built
from. Decoded December 2026 from the player's own install, using AC2RE's `CEnvCell` as the guide.

## Where they are

| Data | Where | Status |
|---|---|---|
| Room list per dungeon block | `client_cell_N.dat`, record `0x80 2N XX YY` (N = region) | Decoded: `ddo_offline/envcells.py` |
| Room meshes (walls, floors) | `0x01xxxxxx` records ("CellMesh" in AC2) in `client_general.dat` (545) | Collision shell decoded: `ddo_offline/cellmesh.py` |
| Dungeon map image | `client_cell_N.dat`, record `0x80 4N XX YY` → a `0x41xxxxxx` texture | Id only |

## Room record

zlib-compressed, little-endian:

```
u32 did, u32 version (1), u32 ?, u8 ?, packed room count (1 byte, or 2 with the top bit set)
per room:
  u16  room number (2, 3, 4 …; 1 is outdoors)
  u32  cell word   YY<<24 | XX<<16 | region<<8 | flags   (low bits 0x1b; 0x20 = rotation; region 1 also sets 0x40)
  u16  room number again
  f32  x, y, z     room origin, metres, in the block's frame
  f32  w, x, y, z  rotation, only with flags & 0x20
  u32  pack flags  1 seen outside, 2 has entities, 4 has properties
  u32  mesh id     0x01xxxxxx
  u32  doorway count, then 15 bytes each: u32 index, u16 other room, u16 other doorway, 6 bytes, u8
  u32  visible-room count, then u16 room numbers
  …    shared rooms, entities, properties (not decoded yet)
```

The u16 room number is the same `room` the server sends in dungeon positions, so the room a player
is in can be looked up directly.

Checks on regions 2-4 (the region files small enough to copy): 345 blocks, 68,586 rooms. Rooms sit
on a 7.5 m grid, rotations are multiples of 90°, and every doorway (1,776 in one 773-room block) has
a matching doorway back. The whole game uses only ~480 distinct room meshes in those regions, so
dungeons are built from a shared kit.

Most recorded dungeons (Heyton's Rest, Redemption, the Cannith Crystal, the Leaky Dinghy, the
Storehouse, the Wavecrest Tavern, Stopping the Sahuagin) are in region 1, whose file is too big to
copy; `dat_survey.py` reads it on the PC. The Hall of Heroes block (`0x80223b05`, 286 rooms) is in
region 2 and holds every room the recording walked through.

## Placed objects

After the last room, a block lists the objects placed in it (314 in one large region-3 block). Each
has an index, a header word, a position (x, y, z), a rotation and often a workbench name such as
`keep_dungeon_b` or `av_hum_low_res_scale_ref`. This matches AC2's `EntityGroupDesc` only loosely
and isn't decoded yet. These are the client's own decorations; the monsters, chests, doors and NPCs
the server creates come from captures, not from these lists.

## Room meshes and floors

A room mesh starts with its collision shell, in the room's own frame:

```
u32 did, u8 flags (1 = has a shell; 0 = bounding planes only), packed vertex count,
vertices (3 x f32), packed triangle count, triangles (3 x u16), then render data (not decoded)
```

A plain floor tile is 5 vertices and 4 triangles; furnished rooms have hundreds. Floors are the
triangles whose normal is near vertical (winding isn't consistent). `DungeonFloor` places every
room's shell at the room's origin and rotation and answers "what floor is under this point".

The room record for a dungeon position is `0x80 2N b1 b2`, where b1 and b2 are bytes 1 and 2 of the
position's landblock word (Heyton's Rest, `0x0208105f` → `0x80211008`). The region is found by
calibration: the one whose floors the recorded positions stand on.

Checked against recordings: Heyton's Rest 97% of recorded positions within 0.25 m of the decoded
floor, Redemption 85%, the Leaky Dinghy 61%, the Storehouse, the Grotto, the Marketplace interior
and the Cannith Crystal 100%, the Wavecrest Tavern 90%. Players stand 0.055 m above the mesh, like
the terrain. Hall of Heroes doesn't fit: its rooms are empty 30 m boxes and the hall is built from
placed objects. The server uses the room floors for ground height in dungeons and keeps a recorded
floor where one sits above them (a deck or crate placed as an object).

## Walls

The same shells give the walls: triangles whose normal is near horizontal. The server tests each
movement step at knee and chest height (0.7 m and 1.4 m) against them, with a 0.3 m body radius,
and stops the step or slides along the wall. None of the 486 steps in the eight recorded dungeons
crosses a wall (so doorways are open), while about half of 25 m moves out of a room hit one.

## Next

1. Placed objects (decks, crates, the Hall of Heroes): decode the block's object list and their
   models' collision.

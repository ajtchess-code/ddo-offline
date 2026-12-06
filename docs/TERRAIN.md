# Terrain: what's decoded and what's left

The server needs the real ground height to stop players floating or falling (today it estimates
the ground from positions seen in recordings). DDO's outdoor terrain is in the region files in the
game folder, `client_cell_1.dat` … `client_cell_4.dat`. Work so far, from the player's own install
(December 2026):

## Decoded

| What | Format |
|---|---|
| Region | `client_cell_N.dat` is region N. The recorded zones (Korthos, Stormreach, the House enclaves, the Gatekeepers' Grove) are in region 1. Region 2 has terrain at some of the same landblock numbers, but it's a different map. |
| Record id | One record per landblock of a 255 × 255 grid: `0x80 0N XX YY` (e.g. `0x8002678b` = region 2, X `0x67`, Y `0x8b`). Placeholders are 54-57 bytes; real terrain is 1.5-20 KB, zlib-compressed. |
| Landblock word in positions | `instance << 24 \| Y << 16 \| X << 8 \| layout`. Positions are metres inside the 160 m landblock. X grows east (crossing x = 160 → X + 1), Y grows north. The top byte is an instance number (it changes between visits to the same place), and the low byte sets how many bytes follow the position flags (see `position_extra_len`). |
| Terrain record | `u32 did, u32 room DID or 0, u32 0, u32 1089`, then a 33 × 33 grid of u16 heights. Next are an optional second 33 × 33 u16 grid, a counted 33 × 33 byte grid, and a counted 17 × 17 u32 grid. |
| Continuity | The east edge of one landblock equals the west edge of its east neighbour exactly, and the same north/south, so the u16 grid is a continuous height-like field. |

The layer parser reaches the end of the 17 × 17 grid in all 260,100 indexed terrain records.
There are 580 second height grids. In 53 records, the second height grid is followed by four
floats and a size-prefixed Havok MOPP collision tree.
The room header link matches the same region and coordinates in 5,981 records. It resolves to an
indexed room record in 4,706 cases. The byte and word grids are retained as raw values.

Following the 17 × 17 grid is a counted table of 17-byte material layers. Each row carries a
material key, optional surface DID, flag byte and four u16 values. All 57,735 keys resolve using
the 0x19 material table selected by the region descriptor. The four values give the starting
index, triangle count, smallest vertex index, and vertex span for each layer with triangles.

A counted triangle index buffer follows the table, then a counted 32 × 32 grid of material keys.
The grid uses the same east-major ordering as the height grid in Korthos Village, where all 1,024
keys match a material on a triangle in the corresponding tile. Other blocks may have a base
grid material whose layer contains no triangles.

After the primary material grid, all 580 records with a second height grid have a second
material table and geometry block. Another 3,754 records have a framed extension after the
last material grid. It contains four floats and a length-prefixed payload, the same framing
used by the extension near the height grids. The four floats are the MOPP origin (X, Y, Z)
and quantization scale. All 3,807 trees have every terminal ID from 0 through 2,047.
The root X/Y cuts span the 160 m block within one quantization step, and Z is within 0.018 m
of the matching height grid minimum minus 0.05 m. Terrain terminal IDs group two triangles
per square. The square is `terminal_id // 2`, with east index `square % 32` and north index
`square // 32`. The ordering matches all 3,807 root X splits and all 7,390 early Y splits
checked before local scale changes.

The MOPP reader can trace the first split separating each even/odd pair. In the installed
trees, 2,070,622 pairs first separate at an XY split and 1,434,442 at an X-minus-Y split.
The even ID takes the first branch in these cases. The split axis does not reliably
recover the rendered triangle diagonal. In Korthos Village, 47 X-minus-Y splits occur
on squares with the opposite render diagonal. The exact collision triangle orientation,
the remaining interior traversal rules, and the final byte's meaning remain open.

Other record types in a region file: `0x80 2N XXYY` (dungeon and interior rooms, see
[ROOMS.md](ROOMS.md)), `0x80 4N XXYY` (18 bytes, one per dungeon block: `00 01`, two u32 = 2292, and
a `0x41xxxxxx` texture id, probably the dungeon's map image), `0x80 5N XXYY` (1,063; 202 of them
~50-100 KB, header `0x2649` = 99 × 99, stepping 3 landblocks — a compressed 3 × 3-landblock tile,
**not zlib**), `0x27 0N ….` (per-region lists of floats).

## Height scale

**Height (m) = value × 2000 ÷ 65536** (a u16 over 0-2000 m), with each 5 m square split into two
triangles from its south-west to its north-east corner. Measured from the 30 region-1 landblocks
dumped on the player's PC (December 2026): with no fitting, 80-92% of the real server's ground
positions in open landblocks are within 0.5 m (Korthos Village, Korthos Island, Shipwreck Shore,
Gatekeepers' Grove, Marketplace). The real server keeps characters a constant ~6 cm above the
terrain (`HEIGHT_OFFSET_M`). Nearly all misses are people standing *above* the terrain on docks,
roofs and stairs; almost none are below it. Region 2's `value / 50` "match" was a coincidence:
region 2 is a different map at some of the same landblock numbers.

When a zone loads, the server picks the region its recorded ground positions (player and NPCs) stand
on (`terrain.calibrate`): at least 50% within 0.5 m and at most 10% below. Result for the recorded
zones: Korthos Village 91%, Gatekeepers' Grove 91%, Shipwreck Shore 86%, the zone-9023 Korthos area
82%, the Grotto beach 80%, Korthos Island 78%, Marketplace 78%, House Deneith 74%, Inspired Quarter
60%, the other House enclaves 50-54%. The Harbor (44%) and House Cannith (35%) are mostly docks and
raised streets, so they keep the old estimate. Dungeons and interiors (`..5f` landblocks) have no
terrain.

In play (`LiveZoneCombatState._terrain_ground`), outdoors the ground is the terrain height, except
where the real player or an NPC stood 0.4 m or more above it within 4 m and within 2.5 m of your
height (a dock, bridge or stairs), which is used instead.

Still open: the other sections in a terrain record, and the compressed 99 × 99 `0x80 5N` tiles.

## Checking progress on your PC

```powershell
python tools/terrain_probe.py "C:\Program Files (x86)\StandingStoneGames\Dungeons & Dragons Online" --output terrain_probe.json
```

It compares every zone's recorded ground positions with each region's terrain record and prints how
many fall within 0.5 m. The JSON holds only statistics. Add `--dump-grids terrain_grids.json` to also
save the raw height grids of the landblocks checked, for working out the exact formula.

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
| Terrain record | `<u32 did> <u32 0> <u32 0> <u32 1089>` then a 33 × 33 grid of u16 (index = east × 33 + north, 5 m spacing), then sections `00 <u32 1089> + 1089 bytes`, `ff <u32 289> + …` (17 × 17), `00 <u32 256> + …` (16 × 16). |
| Continuity | The east edge of one landblock equals the west edge of its east neighbour exactly, and the same north/south, so the u16 grid is a continuous height-like field. |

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

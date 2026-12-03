# Findings from the first live capture (2026-12-02)

Source: private `ddo-captures` repo, session `2026-12-02_1831_decode`. That's 66.6 minutes of the official
game on Shadowdale: Grotto, beach, Korthos Village, Heyton's Rest, Storehouse's Secret and about 6 more
areas. It has 81,167 packets, 81,118 of them decoded.

## Physics replies (`03 40 05 .. 75`)

- Layout: `00 <vel_flags> <u32 tick> <u32 landblock> <pos_flags> [u16 room if pos_flags&8] <x y z> <yaw> <seq>`
  then optional floats in bit order `0x02` vx, `0x04` vy, `0x10`, `0x20` (small horizontal corrections),
  `0x40` vz, then a 20-byte trailer.
- The byte after yaw is a **position sequence**: it counts 1, 2, 3 … 21 across the session, one step per area
  entered. It isn't a per-zone constant.
- Trailer, byte by byte: `10 01 00 00 00 [08|00] [10|00 moving] 00 00 [01 ground|03 airborne] [02-04] [04|0c|14] 04 00 00 00 <f32>`.
  The final float is `ffff7fff` (none), or the fall-start height while falling.
- 6 of 13 areas are indoor (room-based, `pos_flags` 0x08). Outdoor areas use 0x00 or 0x01.
- Reproduced byte-for-byte: **73%** of the 5,831 replies of the kinds the server models (2% before the
  per-zone templates). The rest differ in trailer state bytes (stance/mode) the server doesn't track yet.

## Jumping

- Jump input is action `0x1EB88F10` in the client's `27` movement frame. 95% of them are followed by
  airborne replies. Action `0x1E699410` (very common, 1,080 times) is something else (5%).
- Take-off vz +6.232 m/s; about −6.27 m/s on landing 0.49 s later; ~25.5 m/s² gravity, ~0.76 m apex.
- The real server replies only about every 0.5 s; the client simulates the arc itself.

## Dialogue

- Dialogue windows are `02 40 01 00 <seq> 01 80 bd <len>` with data starting `00 06 00 73 85 d8`. They
  carry string-token IDs (resolvable through `localized_strings`) and end with the NPC's 8-byte ID.
- 10 windows from 7 NPCs in this session. Inside the Grotto (t=571 s): "Hoy, that's a nasty trap. Lucky
  for you I'm here." (the blade-trap scene, missing from DDO Offline). Text matching by token is rough;
  verify before use.

## Still to extract

Quest state/journal updates, trap and door events, the chest, NPC names (creation packets), and the
`0x10`/`0x20` correction floats.

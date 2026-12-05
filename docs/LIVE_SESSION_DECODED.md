# What the live session taught the server

See also [PROTOCOL_MESSAGES.md](PROTOCOL_MESSAGES.md) for every message type identified so far and what's still unknown.

Source: the scrubbed live capture `2026-12-02_1831_decode` (Shipwreck Shore → Grotto → Korthos
Village → Heyton's Rest → Storehouse → Cannith Crystal → Wavecrest Tavern/The Collaborator → Korthos Island →
Stopping the Sahuagin). Everything below is checked against that capture.

## NPC / monster movement: `03 00 02 <u16 seq> <iid> 53 <u16 len>`

```
00 <flags> <f64 server_time> <mode>
   [u8 state   if flags & 0x08]
   [f32 vx     if flags & 0x10]   world frame, units/s
   [f32 vy     if flags & 0x20]
   [f32 vz     if flags & 0x40]
   [u32 ?      if flags & 0x01]   player characters only
   <u32 landblock> <u8 pos_flags> [u16 room if pos_flags & 8] <f32 x y z>
   <u8 yaw | f32x4 quaternion if mode & 0x10> <u8 pos_seq>
mode & 0x04: attached to a parent object (weapon in hand / item in inventory) instead
```
- **All 14,424** movement messages in the session parse exactly. `build_entity_move_53` rebuilds
  13,695 of them **byte for byte**. The other 46 are static objects with full rotations, which the server never builds.
- Yaw byte: `yaw = (90° − heading) / 360° × 256`, where heading = atan2(vy, vx) in world coordinates.
- Each entity has its **own** `03 00 02` sequence, separate from its `04 00` property channel, starting at #0.
- Sahuagin run at **9.27 units/s**, get an update every **~0.34 s**, and stop **~2–3 units** away to swing.
- Server: monsters now chase you (`_chase_step`), stop in melee range, and snap back to their post when they give up.

## Client requests (`02 40 … 80bd`, client → server)

| body start | meaning |
|---|---|
| `01 00 73 85 <i32 option> <u32 dialog>` | dialogue click (`-1` = the single/continue option) |
| `39 00 12 84 <iid>` | select / examine item |
| `33 00 12 84 <iid>` | take item from a chest |
| `21 00 12 84 <chest iid>` | close the loot window |
| `11 00 12 84 …` | move an item between inventory slots |
| `21 00 a9 83 <u32 n> <iid>` | equip / use item |
| `03 00 3b 8a <iid>` | clear / set target |
| `05 00 cb 86 <did>` | hover tooltip (asks for a DID's info) |
| `0b 00 26 8b <did>` | ask for an object's description when it comes into view |
| `09 00 9e 87 <did> <iid> …` | use a timed object (rest shrine: DID 0x7000257b) |
| `05 00 f6 86 <iid>` | pick the end-of-quest reward |
| `10 00 ad 86 …`, `04 00 aa 86 <did>` | quest entrance / difficulty panel |

The `41 85…`, `26 00…`, `1e 00…` and `40 db/dc/dd…` fragments that looked like actions are transport fields
(acks, time sync, telemetry) that the framing code already handles.

## Server → client feeds

- `01 40 80 bd 19 … af 85` (~7,000 per session): a **server-wide social/"who" feed** of other characters'
  IDs, levels and areas, with names in the `0xbb`/`0xb4` variants. Not needed offline, and it identifies
  real players, so `tools/strip_social_feed.py` removed all **1,743** of them from the shipped data and both builders drop it.
- Chat server (`:2900`): after login the live server sends only `81 2c` and `81 3a` (now sent byte for byte
  by `build_chat_setup_packet`), then keepalives (`81 3e` ping → `81 34` pong, already handled).
  The "Joining channel: …" lines come over the zone connection and are already in the zone data.

## Physics reply trailer

`10 01 00 00 00 [b5] [b6] 00 00 [b9] [b10] [b11] 04 00 00 00 <f32>`

| byte | meaning |
|---|---|
| b5 | `0x08` normally; cleared while busy with a timed action (Using/Searching/Opening/Resting) |
| b6 | `0x10` while moving |
| b9 | `01` on the ground, `03` airborne |
| b10 | player **Death_LifeState**: `04` alive, `02` dying, `03` dead (100% of 7,190 replies) |
| b11 | effect bits: `0x0c` during the Grotto, `0x04` once its quest buff ends, `0x14` from Korthos on |

## Server features built from this

- **Grotto quest** (`data/quests/the_grotto.json.gz`, `ddo_offline/quest_script.py`): 21 steps. Each is
  triggered by using an object, finishing a conversation, reaching an area, killing a group (the ambush,
  the High Priestess and her guards) or a timer. Each step replays exactly what the live server sent:
  objectives, banners, dialogue windows, door/lever/trap/chest state and the score card, with the original
  timing (e.g. *Resting...* → *Rested.* 12 s later). The chat channel is renumbered with no gaps. Your character's ID and
  name replace the recorded character's. Completing the quest awards 545 XP.
- **Grotto population**: the dungeon had 11 entities offline. It now has every one the live run showed
  (Jeets, the Sahuagin, Elite Guards, the High Priestess, chest, traps…). Five monsters whose creation
  packets were dropped by the Wi-Fi capture are recreated from a same-type template at the spot where they first appeared.
- **Real death**: at 0 HP you lie dead (life state 3, physics byte 10 = 3), monsters reset, and the
  Spirit Binder revives you after 10 s.
- **New zones**: The Cannith Crystal, Stopping the Sahuagin, The Wavecrest Tavern, The Collaborator, Korthos
  Island. Each is the full zone-in burst plus every entity seen later in the visit.
- **Portals**: taken from the doors and NPCs you actually used between zones. Village door IDs are
  `<index> 00 <instance> 78 16 04` with a fixed index (01 crypt, 04 storehouse, 03 Korthos Hall, 1d tavern,
  06 island). The shipped village's crypt door had been registered with **another instance's** ID, so it
  didn't work. All village doors are now registered for both shipped village instances.
- The zone catalog now **merges** into existing databases, so installed copies pick up new zones and
  portals without losing anything.

## Korthos quests (derived automatically)

`tools/build_quest_scripts.py` turns any quest visit in a capture into a script:
- Every objective or banner update the server sent becomes a step.
- Each step's trigger is inferred from what the player did just before: using an NPC plus clicking
  through dialogue (`conversation`), using an object (`use`), monsters dying (`kills`, covering everything
  killed since the previous step), or else arriving at that spot (`area`).
- XP is the step's share of the live Character_TotalXP increases. The live total itself is never replayed.

Checked on the Grotto, it finds the same conversations, kill groups and 545 XP as the hand-tuned script.

| quest | steps | XP (= live) |
|---|---|---|
| Heyton's Rest | 41 | 685 |
| The Storehouse's Secret | 29 | 850 |
| The Cannith Crystal | 21 | 611 |
| The Collaborator | 15 | 3,057 |
| Stopping the Sahuagin | 43 | 2,159 |

Each quest's zone is rebuilt from the same visit, so every object, NPC and monster a step refers to
exists with the same ID. Exits back to the village come from the doors actually used.

Loot and quest rewards are inventory item creations (`04 00 02 00 <seq> <iid> 80 83`). The server now
renumbers that channel too. Taking items from the Grotto chest (`33 00 12 84 <item>`) gives you the
items, and the end reward arrives when the quest completes, as it did live.

## Checking an offline playthrough

`tools/compare_sessions.py --db <strings db> <live session> <offline session> report.md` lines up the
quest messages of each zone the offline run visited with the live visit. It reports what share was
reproduced, the first live message the offline run never sent (with what the live player had just
done), messages only the offline run sent, side-by-side kills/deaths/movement/XP, and your notes.

## Rebuilding from a new capture

```
python tools/build_grotto_quest.py --names names.json <session dir>
python tools/build_zone_streams.py --db <db with full strings> --names names.json <session dir>
python tools/build_quest_scripts.py --db <db with full strings> --names names.json <session dir>
python tools/strip_social_feed.py
```
`names.json` maps entity iid → name, as produced by `capture_decode.EntityNamer` on the PC that has the game.

## Known gaps

- Data shipped from **earlier** captures still contains a few other players' and the earlier capturer's
  character names inside fragmented objects and world lists. Cutting individual fragments would corrupt those objects. A fresh
  capture per zone would fix this properly.
- The key in the Grotto had no creation packet in the capture, so walking up to it also counts as picking it up.

## Actions, breakables, movement speeds and store items (2026-12-03)

**Action scripts.** The client asks for an action with `5a 75 <did>` in its `0x27` movement frame; the
attack button always asks for the generic `0x700056B7`. The live server answers on the player's `04 40`
channel with, in one packet: `4e` ending the previous action's main script (`00 <script> <instance> <f64
time>`), `5f` `m_didCurrentAction` (`5a74`) = 0, then `5a74` and `m_didLastAction` (`69a5`) = the action it
chose, then one or two `4d` bundles (`00 <3-byte script> <80|hi lo instance> 1b 83 00 <player> <count>
<properties>`: action, speed, position + rotation quaternion after `64 8c`, target after `64 8d`, server
time). For an attack it picks the weapon's combo action: staff `0x70007BBA..BF`, handwraps/unarmed
`0x7003B0E8..ED`, thrown `0x700056DF`. A hit is followed ~0.3 s later by a further bundle (the hit effect).
The client plays whatever action the server runs, so without these the character never swung.
`tools/build_action_templates.py` extracts one template group per action (40 actions) into
`data/action_templates.json.gz`; `ddo_offline/action_script.py` fills them in.

**Breakables.** Smashing a barrel/crate/vase sends, on the object's own `04 00` channel (which starts at
#1 for zone objects): `Toggle_State` (`48b3`) = 1, `Physics_EtherealityType` (`020e`) = `0x00100000`
(walk-through), `Toggle_InTransition` (`5162`) = 1 then 0. No HP, no death state.

**Movement speeds** reported by the live server: forward 6.93 m/s, backpedal 4.95 (x0.714), strafe 6.93
(x1.0), forward+strafe 4.9/4.9. Some stretches run at 7.63 (x1.1, a speed bonus the server knew about) or
4.95 forward (slowed); the offline server does not model those yet.

**Inventory item creation.** `04 00 02 00 #0 <iid> 80 83 <body>` (body: `00 04 80 81 0d 00000000 <DID>
...`, owner after `5e ed`, source container after `53 37`), then `Container_Slot` (`07c7`) =
`0x80000000 | slot` and `0x10004A25` = 1 (new-item glow). Used to deliver store purchases.

# DDO protocol messages: what's identified and what isn't

Source: both live sessions in `ddo-captures` (`2026-12-02_1831_decode`, 66.6 min; `2026-12-03_1510_live`,
10 min; 95,457 decoded packets), re-split with the fixed splitter (`tools/resplit_session.py`). Property
names come from the game's own property schema (51,035 properties), text from the client's 412,375
English strings. Counts are for both sessions together.

## Packet splitting

99.998% of packets (95,455 of 95,457) now split exactly into sub-objects. Before this, ~1,700 (1.8%)
failed and were silently kept with no contents. The fixes:

| Form | Layout | Note |
|---|---|---|
| `04 10` / `04 14` | `<ch u16> <seq u16> <fidx> <fcnt> <iid 8>` + `[op if fidx 0]` + len | Index/count come **before** the iid. Fragment 0 (carrying the op) was always lost. |
| `04 04` | same as `04 00` | Used for `6c` (remove). |
| `02 50` / `04 50` | `<ch u16> <msg u16> <fidx varint> <fcnt varint>` | Variable length: `80 ea 80 eb` = fragment 234 of 235. |
| `01 50` | `<ch u16> <fidx> <fcnt>` + `[op]` + len | Short UI fragments. |
| `02 00` / `02 10` | `<ch u16> <msg u16> [<fidx> <fcnt>]` + `xx 04 00000000 0006` + op + len | Chat-server objects and their fragments. |
| `03 50` | `<ch> <seq u16> <fidx> <fcnt>` + `[op]` + len | Big client movement frames. |
| `01 04` / `01 06` | like `01 00` / `01 02` | |
| `f0 00` objects | `f0 00 <u16 subtype> <len>` | The word after the op is a subtype, not the length. Subtype `0x16` carries a JWT login token (now scrubbed from captures). |
| packet flag `0x10` (action byte 2) | 8-byte field before the latency/telemetry fields | |

Unsplit: 1 connection-control packet (action `002c0004`) and 1 `04 80 ..` fragment, once each.

Fragmented messages are now reassembled (`messages` / `spawn` notes): 654 in these sessions, including
**20 creations of other players** and **52 large NPC/object creations**.

## Packed numbers

`c0 xx xx xx` is a **4-byte** number (29 bits, big-endian), not 3: all 46 live Int32 values in that range
(`c0 02 fe ea` = 196,330 Currency_TotalValue). The server's encoder wrote 3 bytes for any value from
16,384 up, so the client misread everything after it (XP totals, currency, item values).

## Object operations

Every object has its own channel: `04 00 <channel u16> <seq u16> <iid> <op>`. Creation is sequence 0.
Removal is `04 04 <same channel> <next seq> <iid> 6c 01 00`. An object created again after removal uses
the **next channel number** at sequence 0. The player's own object uses `04 40` (no iid), and the
player's private properties use `02 40`.

| Op | Meaning | Evidence | Count |
|---|---|---|---|
| `80 83` | create | | 2,700 + 72 fragmented |
| `5f` | set property `00 <prop id> <value>` | schema | 20,000 |
| `61` | **clear property** `00 <u32 prop id>` | AI@NPC.m_iidCurrentTarget (99), Condition_Enraged, Death@Agent.m_eLastHitImbueType, loot restrictions, Condition_Helpless | 475 |
| `6c` | **remove object** (`04 04` form, body `00`) | Bursts of 80–140 on the zone a player just left; 58% never updated again; 4% re-created next (on a new channel) | 3,269 |
| `4d` | start an action/effect script `00 <3-byte script> <instance> ...` | docs/LIVE_SESSION_DECODED.md | 12,600 |
| `7a` | **script progress** `00 <3-byte script> <instance> <f32 0..1>` | Same script/instance layout as `4d`/`4e`; float spread 0–1 | 1,213 |
| `4e` | end a script `00 <script> <instance> <f64 time>` | | 2,400 |
| `80 ab` | **listener bitfields** (client class 0xab): `00 <u32 count>` then per entry `<u32 system> <u32 sub> <packed bit count> <bits> <f64 server time>`; the client routes each entry to a listener registered for (system, sub). Every capture uses system 0x1b, sub 1 | docs/EVENTS.md | 778 |
| `5e` (on `02 40`) | **set private property** | Conversation_TalkingToNPC, Ki_RegenRate, Combat_AttackBonus, Character_ClientIsLoading... all 1,390 parse exactly | 1,390 |
| `60` (on `02 40`) | **clear private property** `00 <u32 prop id>` | Combat_AttackBonus, Dungeon@Player_ActiveQuest, stat effects, saves | 145 |

## Other players

A live server shows other players with a different creation from the player's own. It's a
multi-fragment `80 83` whose property collection starts `00 <count>` with ~125–165 "remote view"
properties (89 in every player: run/attack speeds, cosmetic slots, Ki, stealth, HP), then a `74 <len>`
equipment section (`74 02000000 0000 0002 0e15` when nothing is worn). 18 of the 20 parse completely
(property types `EnumMapper` = 64-bit and `Vector3` were added). `data/coop_player_template.json` is
built from one with no equipment, with name, ids, chat rooms, currency, auctions and text removed.

## UI messages (`80 bd`, body `00 <u16 type> <u16 class> <u32 len> ...`)

Server → client, newly named (see `UI_MESSAGE_TYPES` in `capture_decode.py`):

| Type | Name | Evidence |
|---|---|---|
| `02` | action result | "Success", "Rested.", "Dead" |
| `08` | hail | player + NPC names |
| `0a` | dialogue close | 9 bytes, dialogue's class `73 85` |
| `0b` | death notice | "Death has claimed another! … was slain by … at level" |
| `0d` | description | reply to client `0b` (both class `26 8b`) |
| `0e` | socket info | "Bat Socket", "Crest of the Snake" |
| `1e` | examine | reply to client `1d` (both class `38 8a`) |
| `21` | companion command bar | companion order tooltips |
| `23` | item info | item names + descriptions |
| `3e` | quest list (`0x83b5/0x3e`) | DungeonMaster + quest names |
| `3f` | remove effect (`0x84fa/0x3f`) | `<u32 effect_id>` removes buff/effect icon (`effect_bar.py`) |
| `41` | objectives (`0x83b5/0x41`) | quest journal objective list |
| `41` | add effect (`0x84fa/0x41`) | 90B effect/buff icon (`Effect_ID`, `Effect_Duration`, `Effect_ApplicationTimestamp`, `Effect_StackSize`) |
| `42` | area info / quest summary | `0x83a5/0x42` area description; `0x83b5/0x42` quest summary |
| `44` | XP popup | "+ XP" |
| `46` | NPC speech | "Follow me.", "Go up the ladder…" |
| `4a`/`4b`/`4c`/`5e`/`62`/`8d` | target quest/flag clears (`0x83b5`) | WLIB static-ifun stubs clear target quest/toggle/decay/reward/feat properties on `u64` target |
| `b4` / `bb` / `c8` | social "who" feed | other players' names/guilds; not used offline |

Client → server: `0x8653/0x01` is **hover**, sent every ~0.34 s with the object under the cursor (`ffffffff` =
nothing). The rest are listed in `CLIENT_REQUEST_TYPES` / `CLIENT_RPC_REQUEST_TYPES` (`capture_decode.py`).

## Still unidentified

| What | Count | What we know | What would identify it |
|---|---|---|---|
| UI `10` (`0x8518/0x10`) | 910 | WLIB `fn_dce68 -> fn_5bc90` `(obj/str, u64)` -> `native_517_5` combat feedback | Combat log cross-reference |
| UI `0c` (`0x86aa/0x0c`), `8b` (`0x83ab/0x8b`) | ~400 each | WLIB `0x86aa/0x0c` (`fn_e8250`), `0x83ab/0x8b` (`fn_e3214` `(f32, obj/str, u64)` Fellowship/Quest) | Group/quest captures |
| UI `90`, `89`, `5d`, `49`, `07`, `28`, `33`, `22`, `38`, `43`, `32`, `31` | <500 each | WLIB static-ifun targets mapped (`tools/wlib_dump.py --rpc-table`) | Captures of trading, grouping, vendors |
| Client `07`, `0e`, `28`, `7b`, `2b`, `0d`, `25`, `84`/`85`, `5f`, `08`, `2d`, `12`, `06`, `23` | <100 each | `7b` always pairs with `1d` examine (same DID); `0e` is 1.2 KB | Notes in a capture at the moment of each action |
| Movement frame `act`/`extra`, action `0x1E699410` | 1,080 | Not jump (jump is `0x1EB88F10`) | |
| Physics reply speed bits `0x10`/`0x20`, trailer stance bytes | | Small position corrections | |
| Chat-server messages `81 3e`, `81 52`, `81 41`, `81 1c`, `81 09` | ~320 | `81 41`/`81 52` carry channel names ("Korthos Village)+General/Trade/Advice") and members | A capture joining/leaving chat channels |
| Login/world objects `8086`, `2b`, `2c`, `15`, `36`, `37`, `8107` | a few | Sent once per login; replayed byte for byte | |

Not recorded yet at all: grouping/parties, trading, vendors, the bank, crafting, multi-player dungeons,
anything beyond Korthos and the Stormreach harbor/marketplace areas.

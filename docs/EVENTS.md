# Login-channel events (client event classes)

The client keeps one small class per server-to-client "event" on the login
channel. Each class stores its event number at object offset 0x10, and that
number is the same byte the server puts on the wire as the data-object type
(`2C` WorldName, `36` CharSet, …). Every serializer starts with a one-byte
version (low byte of 0x300400, so `00`), then the fields below in order.

Shared field types:

- **StringInfo**: `u8 kind`. Kind 1 is a literal: a Turbine UTF-16 string.
  Any other kind is a table string: `u32 token`, `u32 string-table DID`
  (0x25xxxxxx). Then `u8 has_args`; if set, an argument list
  (`u32 count` + entries; `00000000` for none).
- **PropertyCollection**: the usual packed property list.
- **CharacterSummary**: name StringInfo, `u32`, two PropertyCollections, four
  `u32`s (the record `0x36` embeds for each roster slot).

| ID | Name (where the client names it) | Fields after the version byte |
|---|---|---|
| 0x1b, 0x20, 0x30000009 | (one class, empty) | none |
| 0x23, 0x24, 0x25, 0x15b | (one class) | u64 |
| 0x27 | ? | nested record |
| 0x2b | DisplayStringInfo | u64 type, StringInfo |
| 0x2c | WorldName | StringInfo |
| 0x31 | ? | u32, StringInfo |
| 0x32 | AccountBooted | u32, StringInfo |
| 0x33 | CharGenError | u32, u32 |
| 0x34 | CharGenSuccess | CharacterSummary |
| 0x35 | CharError | u32 |
| 0x36 | CharSet | CharacterSummary list, PropertyCollection |
| 0x37 | ? | none |
| 0x38 | ? | u64, u16, u16 |
| 0x4d | ? | two nested records |
| 0x4e | ? | u64 |
| 0x6c | ? | none |
| 0x74, 0xab | ? | nested record |
| 0x75 | ? | nested record |
| 0x7a | ? | u32 |
| 0x81 | ? | none |
| 0x84 | PlayerSessionStart_ServerToClient | u64 player IID, PropertyCollection |
| 0x9e | ? | u64, nested record |
| 0xa0, 0xed | ? | u32, u32 |
| 0xac | ? | nested record |
| 0xb6, 0xb7 | ? | nested record |
| 0xde, 0xdf | ? | nested record, u64 |
| 0xe3, 0x113 | ? | nested record |
| 0xe5, 0x114 | ? | none |
| 0xe9 | ? | none / u32 (two classes) |
| 0xec | ? | u64, 4 × u32, u64 |
| 0xee | ? | nested record |
| 0xef | ? | u32, nested record |
| 0xf1 | CharacterDeletedResult | u64, u32 |
| 0x103 | ? | nested record |
| 0x104 | ServerLastWords | StringInfo |
| 0x117 | ? | two classes |

## What this explains in our own packets

- The `2B` objects in phase 1 that we called "auth tokens" are
  DisplayStringInfo events: type `8`, then a table StringInfo whose token is
  the four "token" bytes and whose table is `0x2500002C`. They ask the client to
  show a localized string, so their content doesn't need to match retail.
- `2C` WorldName is `00` + literal StringInfo + no args, as we send it.
- `36` CharSet is `00` + the summary list + account properties, as we send it.

The table comes from reading the client's serializers (tools: `/tmp/ser`
scripts, kept local); it records layouts only, no client code.

## Handlers

Each class's handler casts the client's GlobalEventHandler and calls one method. For 0x81, 0x117,
0x1b/0x20, 0x23–0x25/0x15b, 0x38, 0x27, 0x9e, 0xed and 0x6c the handler makes no call at all, so
the login screen ignores them; the server doesn't need to send them. One 0xe9 handler turns on the
`WorldRender.DrawKynMap` console setting.

Function names used in the local Ghidra project: `Property_Serialize`, `TypedValue_Serialize`, `Bitfield_Serialize`, `ListenerBitfieldList_Serialize`, `Evt_SerializeVersionByte`, `Archive_SerializeBytes`,
`StringInfo_Serialize`, `WString_Serialize`, `PropertyCollection_Serialize`,
`CharacterSummary_Serialize`, `CharacterSummaryList_Serialize`, and `EvtNN_<Name>_Serialize` for the
named events.


## Every message class in the client

The same class layout (version byte at 0x14, event number at 0x10, serializer in vtable slot 7)
covers **208 message classes** across the client, not only the login screen. The event number is
the wire op everywhere: `5f` set property, `83` create, `6c` remove, `4d`/`4e`/`7a` scripts, `75`
physics reply, `27` the client's movement frame. So this table gives the client's own field layout
for every op, including ones the captures never explained.

- `TypedValue` = `u8 type` + a value whose size depends on the type; `Property` = one property
  (the body of `5e`/`5f`); `bitfield` = packed bit count + the bits; `struct@…` = a nested record not
  identified yet; `list` = a counted list.
- Counts are how often the two-byte ops appear at the end of a message header in the two shared
  captures (one-byte ops are left blank: too many false matches).
- One base constructor builds many classes, so a few IDs show two layouts.

| ID | wire op | fields after the version byte | seen S→C / C→S | meaning |
|---|---|---|---|---|
| 0x11 | `11` | struct@140313b90, u32 / u64, struct@140313b90, u32, list |  |  |
| 0x12 | `12` | struct@140313b90, u16 |  |  |
| 0x14 | `14` | u32, u32, struct@1403c1200 |  |  |
| 0x15 | `15` | u32, u32, u32 |  |  |
| 0x16 | `16` | u32, list, struct@1409f8510 |  |  |
| 0x18 | `18` | u8 |  |  |
| 0x1b | `1b` | u8 |  |  |
| 0x20 | `20` | u8 |  |  |
| 0x21 | `21` | PropertyCollection |  |  |
| 0x23 | `23` | u64 |  |  |
| 0x24 | `24` | u64 |  |  |
| 0x25 | `25` | u64 |  |  |
| 0x27 | `27` | struct@1404f6450 |  | client movement frame |
| 0x2b | `2b` | u64, StringInfo |  |  |
| 0x2c | `2c` | StringInfo |  |  |
| 0x31 | `31` | u32, StringInfo |  |  |
| 0x32 | `32` | u32, StringInfo |  |  |
| 0x33 | `33` | u32, u32 |  |  |
| 0x34 | `34` | CharacterSummary |  |  |
| 0x35 | `35` | u32 |  |  |
| 0x36 | `36` | CharacterSummary list, PropertyCollection |  |  |
| 0x37 | `37` | none |  |  |
| 0x38 | `38` | u64, u16, u16 |  |  |
| 0x4d | `4d` | struct@1406d3470, bitfield |  | start action/effect script |
| 0x4e | `4e` | u64 |  | end script |
| 0x52 | `52` | none |  |  |
| 0x53 | `53` | u8, u8, u8, struct@140318120, u32, struct@140318120, u8, TypedValue, struct@140394f10, struct@14031c780, struct@14039c9c0, u8, u8 |  | entity movement |
| 0x5e | `5e` | Property |  | set private property |
| 0x5f | `5f` | Property |  | set property |
| 0x60 | `60` | u32 |  | clear private property |
| 0x61 | `61` | u32 |  | clear property |
| 0x6b | `6b` | none |  |  |
| 0x6c | `6c` | u8 |  | remove object |
| 0x73 | `73` | PropertyCollection |  |  |
| 0x74 | `74` | struct@140478d80 |  |  |
| 0x75 | `75` | struct@1404f5090 |  | physics reply |
| 0x7a | `7a` | u32 |  | script progress |
| 0x81 | `80 81` | none | 4 / 0 |  |
| 0x83 | `80 83` | struct@1403016e0, u8, struct@140301430 | 2695 / 1 | create object |
| 0x84 | `80 84` | u64, PropertyCollection | 1 / 0 | PlayerSessionStart |
| 0x85 | `80 85` | u32 | 0 / 0 |  |
| 0x86 | `80 86` | Property | 8 / 0 |  |
| 0x92 | `80 92` | struct@1404d06b0 | 0 / 0 |  |
| 0x96 | `80 96` | struct@1404d06b0, TypedValue, TypedValue, struct@140318120, struct@140318120, u32 | 1 / 1 |  |
| 0x98 | `80 98` | struct@1404d06b0, TypedValue, u32, u32, struct@1402ef1c0 | 0 / 0 |  |
| 0x9a | `80 9a` | struct@1404d06b0, TypedValue, u32 | 8 / 0 |  |
| 0x9b | `80 9b` | struct@1404d06b0, struct@14055e2e0, struct@140318120, struct@140318120, struct@140318120, struct@140318120, TypedValue, TypedValue, u32 | 0 / 0 |  |
| 0x9e | `80 9e` | u64, struct@1406d3470 | 2 / 58 |  |
| 0xa1 | `80 a1` | struct@1404c2210, u64, u32 | 15 / 2 |  |
| 0xa3 | `80 a3` | list, list, u32 | 113 / 1 |  |
| 0xa4 | `80 a4` | struct@1402ef1c0, struct@1404d06b0, u32 / Property | 133 / 0 |  |
| 0xa8 | `80 a8` | struct@1402cf290 | 81 / 0 |  |
| 0xa9 | `80 a9` | struct@1402cf290 | 22 / 0 |  |
| 0xab | `80 ab` | listener-bitfield list | 774 / 0 | listener bitfields: u32 count, then (u32 system, u32 sub, bitfield, f64 time) per entry; routed to a registered listener (system 0x1b sub 1 in every capture) |
| 0xac | `80 ac` | struct@1406d3470 | 41 / 1 |  |
| 0xad | `80 ad` | none | 12 / 0 |  |
| 0xae | `80 ae` | struct@140586600 | 46 / 0 |  |
| 0xb0 | `80 b0` | struct@1404d06b0, struct@140318120, struct@140318120 | 60 / 1 |  |
| 0xb1 | `80 b1` | struct@1404c2210, u32 | 491 / 0 |  |
| 0xb2 | `80 b2` | struct@1402cf290 | 23 / 0 |  |
| 0xb3 | `80 b3` | struct@1404c2210, u32 | 8 / 1 |  |
| 0xb4 | `80 b4` | struct@1404d06b0 / struct@1404d06b0, TypedValue, u32 | 1 / 0 |  |
| 0xb5 | `80 b5` | struct@1404d06b0, TypedValue | 44 / 0 |  |
| 0xb6 | `80 b6` | struct@140586560 | 53 / 1 |  |
| 0xb7 | `80 b7` | struct@1402bb750 | 10 / 0 |  |
| 0xb8 | `80 b8` | struct@1404c2210 | 46 / 0 |  |
| 0xb9 | `80 b9` | u32 | 161 / 1 |  |
| 0xba | `80 ba` | struct@1404c2210, u8 | 50 / 0 |  |
| 0xbb | `80 bb` | u32 | 15 / 0 |  |
| 0xbf | `80 bf` | Property | 21 / 0 |  |
| 0xc0 | `80 c0` | struct@1404c2210 | 117 / 0 |  |
| 0xc2 | `80 c2` | struct@1404c2210 | 7 / 1 |  |
| 0xc3 | `80 c3` | struct@1402bb750 | 0 / 0 |  |
| 0xc7 | `80 c7` | struct@140313b90, u32 | 8 / 0 |  |
| 0xc8 | `80 c8` | none | 30 / 1 |  |
| 0xc9 | `80 c9` | u32, u32, struct@1402ef1c0 | 18 / 0 |  |
| 0xca | `80 ca` | u32, u32, u32 | 165 / 0 |  |
| 0xcb | `80 cb` | Property | 30 / 0 |  |
| 0xcc | `80 cc` | struct@1406d3470, u32 | 1 / 0 |  |
| 0xce | `80 ce` | struct@1403c1200 | 0 / 0 |  |
| 0xcf | `80 cf` | Property, Property | 2 / 0 |  |
| 0xd0 | `80 d0` | Property | 1 / 1 |  |
| 0xd1 | `80 d1` | struct@1403c1200 | 3 / 0 |  |
| 0xd2 | `80 d2` | none | 5 / 0 |  |
| 0xd4 | `80 d4` | u32, u32, u8 | 123 / 0 |  |
| 0xd6 | `80 d6` | struct@140313b90, u32 | 2 / 0 |  |
| 0xd7 | `80 d7` | struct@1402cf290 | 3 / 0 |  |
| 0xd8 | `80 d8` | none | 1 / 0 |  |
| 0xde | `80 de` | struct@14052a4e0, u64 | 48 / 0 |  |
| 0xdf | `80 df` | struct@14052a4e0, u64 | 7 / 1 |  |
| 0xe1 | `80 e1` | struct@140313b90, u16 | 1 / 2 |  |
| 0xe2 | `80 e2` | struct@1404c2210, u64, u32 / struct@14059ec60, u32 | 1 / 0 |  |
| 0xe3 | `80 e3` | struct@1402fe400 | 0 / 1 |  |
| 0xe4 | `80 e4` | PropertyCollection | 4 / 0 |  |
| 0xe5 | `80 e5` | u8 | 0 / 0 |  |
| 0xe9 | `80 e9` | none / u32 | 4 / 0 |  |
| 0xec | `80 ec` | u64, u32, u32, u32, u32, u64 | 1 / 0 |  |
| 0xed | `80 ed` | u32, u32 | 0 / 1 |  |
| 0xee | `80 ee` | struct@1404f4cd0 | 1 / 1 |  |
| 0xef | `80 ef` | u32, struct@1404f4a80 | 0 / 0 |  |
| 0xf1 | `80 f1` | u64, u32 | 10 / 0 |  |
| 0xf3 | `80 f3` | struct@140313b90 | 5 / 0 |  |
| 0xf4 | `80 f4` | struct@14055dbb0 | 1 / 0 |  |
| 0xf6 | `80 f6` | struct@140313b90 | 0 / 0 |  |
| 0xfb | `80 fb` | struct@1402ef1c0, struct@1404d06b0, struct@1405775b0, u32, u32, u32 | 0 / 1 |  |
| 0xfd | `80 fd` | struct@140313b90 | 0 / 1 |  |
| 0x101 | `81 01` | struct@140313b90 | 5 / 2 |  |
| 0x103 | `81 03` | struct@1402fe180 | 5 / 3 |  |
| 0x104 | `81 04` | StringInfo | 6 / 2 |  |
| 0x105 | `81 05` | u32, u32, u32, u16, bitfield, bitfield | 5 / 2 |  |
| 0x106 | `81 06` | bitfield, bitfield | 8 / 4 |  |
| 0x107 | `81 07` | PropertyCollection | 4 / 2 |  |
| 0x109 | `81 09` | TypedValue, u8, PropertyCollection | 2 / 2 |  |
| 0x10a | `81 0a` | TypedValue, Property | 2 / 2 |  |
| 0x10b | `81 0b` | TypedValue, u32 | 2 / 2 |  |
| 0x10e | `81 0e` | Property | 44 / 2 |  |
| 0x10f | `81 0f` | u32 | 3 / 3 |  |
| 0x110 | `81 10` | u32 | 3 / 2 |  |
| 0x113 | `81 13` | struct@1402fe400 | 2 / 2 |  |
| 0x114 | `81 14` | u8 | 2 / 2 |  |
| 0x117 | `81 17` | WString / list, struct@1402ceeb0, u64 | 3 / 1 |  |
| 0x11c | `81 1c` | u32, struct@1405c2b20, struct@1405c2b20, u32, struct@1402fe590 / u32, u32, u32, u64, struct@1402d1e30, WString | 2 / 5 |  |
| 0x11d | `81 1d` | u32, struct@1405c2b20 / u32, struct@1405c2b20, struct@1405c2b20, u32, struct@1402fe590 | 4 / 2 |  |
| 0x122 | `81 22` | u32, struct@1405c2b20 | 1 / 1 |  |
| 0x132 | `81 32` | u32, struct@1408cc7d0, u32 | 0 / 1 |  |
| 0x133 | `81 33` | u32, struct@1408cc7d0 | 0 / 2 |  |
| 0x139 | `81 39` | u32, struct@1405c2b20, struct@1405c2b20, u32, struct@1402fe590 | 0 / 2 |  |
| 0x141 | `81 41` | u32, struct@1405c2b20 / u32, struct@1408cc7d0 | 0 / 2 |  |
| 0x146 | `81 46` | none / u32, struct@1405c2b20, struct@1405c2b20, struct@1405c2b20, u32, struct@1402fe590, struct@1405c2b20, struct@1405c2b20, struct@1405c2b20 | 0 / 1 |  |
| 0x147 | `81 47` | u32, struct@1405c2b20, u32, u32 | 0 / 2 |  |
| 0x14b | `81 4b` | u32, struct@1405c2b20 | 0 / 0 |  |
| 0x151 | `81 51` | u32, struct@1408cc7d0 | 0 / 1 |  |
| 0x152 | `81 52` | u32, struct@1405c2b20, WString, u32, u32, u32 / u32, struct@1408cc7d0, struct@1408cc7d0, u32 | 0 / 1 |  |
| 0x158 | `81 58` | u64, u32, u16, u16, u32, TypedValue, u16, u16, u16, u16, u16, u16 | 0 / 394 | client report every 10 s: f64 time, then position and rotation |
| 0x159 | `81 59` | TypedValue, TypedValue, u16, u16 | 0 / 2 |  |
| 0x15a | `81 5a` | u8 | 413 / 437 |  |
| 0x15b | `81 5b` | u64 | 0 / 1 |  |
| 0x15e | `81 5e` | u32, u32 | 0 / 1 |  |
| 0x161 | `81 61` | u32, struct@1405754a0 | 0 / 2 |  |
| 0x30000009 | — | u8 |  |  |
| 0x3000000a | — | Property |  |  |
| 0x3000000c | — | list |  |  |
| 0x3000000d | — | Property, u32 / u32, WString, list |  |  |
| 0x3000000e | — | list |  |  |
| 0x30000010 | — | u32, u32, u32, u32, u8, u32, u32, u32, list |  |  |
| 0x30000011 | — | u64, WString, list |  |  |
| 0x30000014 | — | u32, WString, u32 |  |  |
| 0x30000016 | — | struct@1402bb750 |  |  |
| 0x30000019 | — | u8 |  |  |
| 0x30000020 | — | StringInfo |  |  |

## The client's movement frame (`27`) and action request (`9e`)

From the client's serializer for message 0x27 (the Huffman-compressed `03 40 02 … 27` frames):

- Header: u64, u64, u8, u32 tick.
- Four tick slots (the 4-tick ring buffer). Five fields follow, each as 4 bytes, one per slot:
  movement, **flags** (the decoder's `act`), yaw, a second yaw, pitch.
- Per slot, the flags byte says what follows:
  - bit `0x01`: a list of action bundles, each an action reference plus the same script bundle
    as server message `4d` (this is where `5a 75 <action DID>` comes from);
  - bit `0x10`: a property collection;
  - bit `0x80`: an interaction block: u64 object, u8, three u32s and a typed value
    (the `64 8d <object>` used to detect "use").
- Trailer: u32.

So the "act/extra" fields in decoded captures are this flags byte and the blocks it switches on.
Jumping is one of the action bundles; reading which action DID it carries needs a capture with jump notes.

Message `9e` (client → server, about 70 per session) is a u64 object plus one script bundle: the
client asking to start an action on an object.

## Decoded Nested Structs (`dndclient64.exe`)

All 35 `struct@140...` serializers above match exact virtual addresses in `dndclient64.exe`:

- **Physics `0x75` (`FUN_1404f5090`):** header bitmask `vel_flags` (`0x01` ground/bool flag, then
  `u32` + `vec3` (`FUN_140321650`) + `quat` (`FUN_140c619e0`) + `u8` contact), conditional `f32`
  fields in bit order `0x02`, `0x04`, `0x08`, `0x10`, `0x20`, `0x40`, then `u8` high byte + compressed
  `u32` + boolean bitfield + optional `0x80` (`u64 parent_iid` + `FUN_140318120`) + `u32 len` + `len`
  trailing stance/attachment bytes.
- **`0x140313b90`:** two `u32` fields (`*param_1`, `param_1[1]`).
- **`0x1403c1200`:** `u32 count` followed by `count * u32` vector entries (`FUN_1402bcfd0`).
- **`0x1402fe590`:** `u32 byte_len` followed by `byte_len` raw bytes.
- **`0x1402d1e30`:** internal refcounted `wchar_t*` string helper (zero wire bytes on its own; wire
  `WString` in `0x1405c2b20` uses `FUN_1402ccc70` after conditional `i32` / `i32` / `u64`).
- **`0x1408cc7d0`:** allocates `0x140`-byte chat metadata object (`FUN_1408cdf00`) via virtual codec.

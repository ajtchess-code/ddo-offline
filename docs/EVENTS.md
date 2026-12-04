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

Function names used in the local Ghidra project: `Evt_SerializeVersionByte`, `Archive_SerializeBytes`,
`StringInfo_Serialize`, `WString_Serialize`, `PropertyCollection_Serialize`,
`CharacterSummary_Serialize`, `CharacterSummaryList_Serialize`, and `EvtNN_<Name>_Serialize` for the
named events.

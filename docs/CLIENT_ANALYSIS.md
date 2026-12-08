# What the game client tells us

Static look at the player's own `x64/dndclient64.exe` (build `8200.0054.6064.4007.RELEASE`, December
2026) and its log, `dndclient64.log`. Only strings, imports and a few short disassembly snippets
were read; nothing from the client is copied into this project.

## Command-line options

The client prints these help texts; the option name follows each one in the string table.

| Option | Meaning | Used by DDO Offline |
|---|---|---|
| `-a`, `--account <name>` | account to log on with | yes |
| `-h`, `--host <host:port>` | server to talk to | yes (127.0.0.1) |
| `--glsticketdirect <ticket>` | login ticket | yes |
| `--chatserver <host:port>` | chat server | yes |
| `--rodat on` | no-op, kept for compatibility | yes |
| `--language <name>`, `--gametype <name>` | language; game type for support URLs | yes |
| `--port`, `--outport <1-65535>` | server port; local outgoing port | no |
| `--connspeed <0.0-640.0>` | connection speed in kbit/s (0 = detect) | no |
| `--prefs <file>`, `--keymap <file>` | preferences file; key map | no |
| `--user`, `--create <name>` | character to play; `create` doesn't make one | no |
| `--franchise <name>` | franchise name | no |
| `--debug <32-bit mask>` | which kinds of debug output are on | via `client_extra_args` |
| `--wfilelog <64-bit mask>` | log the chosen weenie event types to a file | via `client_extra_args` |
| `--wprintlog <64-bit mask>` | print the chosen weenie event types | via `client_extra_args` |
| `--safe`, `--voiceoff`, `--HighResOutOfDate`, `--resource-set`, `--cwd` | display, voice and resource settings | no |

`--wfilelog` and `--wprintlog` also take event-type names separated by commas; the client turns
them into bits with an enum mapper from the game data (`WLogSystem::ParseLogType … emapid`), so the
names are in the data files rather than the program. To try them, set for example
`"client_extra_args": "--wfilelog 0xFFFFFFFFFFFFFFFF"` in `config.json`; the extra options go at the
end of the client's command line.

## Wire-data hook

At start-up and when it connects, the client calls `LoadLibraryA("dndpl.dll")`, falling back to
`"plc.dll"` (`FUN_1408bf120`) or `"pl.dll"` (`FUN_1402c3b80`). If either loads, it looks up
`LogWireDataReceived` and `LogWireDataSent`, storing them into `net_conn + 0x1c0..0x1e0` via
`FUN_140ca2850`. Both hooks use the Win64 ABI (`RCX = const TurbineWirePacketInfo *pkt`,
`RDX = void *user_ctx`, returning `void`) and capture raw UDP datagrams (pre-decrypt `recvfrom` at
`0x140ca0585`; post-encrypt `sendto` at `0x140ca190e`). See `tools/dndpl_wire_hook_abi.h` for the
exact `TurbineWirePacketInfo` struct (`+0x00=0x40`, `+0x08=sockaddr*`, `+0x10=first_len`,
`+0x18=first_buf`, `+0x20=WSABUF*`, `+0x28=buffer_count`). This is only for the offline server
and the player's own client; it shouldn't be used against the live game.

## Libraries and middleware

| Library | What it tells us |
|---|---|
| Havok 2011.3.1 (packfile magic `57E0E057 10C0C010`) | physics and probably collision shapes in the data files |
| Kynapse / Kaim (`KynLandBlockMaps`) | navigation meshes per landblock, for monster pathing |
| `umbra.dll` | Umbra occlusion culling (precomputed visibility per dungeon) |
| `lua51.dll` | Lua (UI scripting) |
| `xerces-c_2_6.dll` | XML |
| `libcef.dll` | Chromium Embedded (in-game store and web pages) |
| `binkw64.dll` | Bink video |

## Source layout

The client keeps assert paths from `D:/Build/dnd/dnd_live/src/…`, which show the engine's module
names: `engine/shared/{cell,region,entity,script,objdesc,interp,pparser,property,places,taboo,…}`
and `engine/client/{render,ui,entity,ccell,smartbox,geometry,…}`, plus `game/client/ui`. These are
the same module names as Asheron's Call 2 (AC2RE's class comments use `CEnvCell`, `CLandBlockData`,
`SmartBox`, `CM_Physics`), which is why AC2RE is a reliable guide.

## Server-side text in the client

The client contains the help text for `rcmd <server id> <command> <arguments>` ("Runs a command on a
server in the server farm. All parsing happens server-side") and admin strings (`Admin %s [ %s ]`),
so some admin commands go to the server as plain text. Script-node names such as `DetectBoxMax`,
`UseLOS`, `RunOnSelf`, `RunForAll` and `ChildScriptTarget` belong to the data-driven scripts in
`client_gamelogic.dat`.

## What the log shows

`dndclient64.log` (in the game folder) lists every data file it opens with its version stamp
(engine 112, game 3; the cell and map files game 0), and errors that name data ids. They follow
the AC2 id ranges: `0x04xxxxxx` setups (skeletons: "the setup 0x04000379 has 57 bones") and
`0x05xxxxxx` animations. The log also reports `Attempting to set a NetSharedVisually or
NetSharedPrivately property (Usage_CanBeUsed / Av_Skin_Base_Color / Name) on the client`: these
properties are server-authoritative and the client only takes them from the server.

## Data id ranges

AC2RE's `DbTypeDef` gives the id range of every data type, and DDO's files match it where checked:

| Range | AC2 type | DDO file |
|---|---|---|
| `0x01xxxxxx` | CellMesh (room meshes) | `client_general.dat` (545), see [ROOMS.md](ROOMS.md) |
| `0x04xxxxxx` | Setup | log |
| `0x05xxxxxx` | Animation | `client_anim.dat` (log) |
| `0x07`, `0x0c`, `0x47`, `0x70`, `0x78`, `0x79` | `0x47` entity descriptions; `0x70`/`0x79` object templates and their properties, see [TEMPLATES.md](TEMPLATES.md); others not yet identified | `client_gamelogic.dat` |
| `0x23xxxxxx` | Enum mapper (names for enum values, incl. log types) | `client_general.dat` (560) |
| `0x34000000` | Master property list | `client_gamelogic.dat` |
| `0x56000000` | WLIB, the compiled game-logic script library (2.1 MB) | `client_gamelogic.dat` |
| `0x22xxxxxx` | UI layout | `client_local_English.dat` |
| `0x25xxxxxx` | String table | `client_local_English.dat` (135,134) |
| `0x41xxxxxx` | Render surface (texture) | `client_local_English.dat`, dungeon map ids |
| `0x58xxxxxx` | String state | `client_local_English.dat` |
| `0x80 0N XXYY` | landblock terrain | `client_cell_N.dat`, see [TERRAIN.md](TERRAIN.md) |
| `0x80 1N XXYY` | Per-landblock metadata, 24-byte record | `client_map_N.dat` |
| `0x80 2N XXYY` | rooms (EnvCells) | `client_cell_N.dat`, see [ROOMS.md](ROOMS.md) |
| `0x80 4N XXYY` | dungeon map texture id | `client_cell_N.dat` |
| `0x80 5N XXYY` | 99 × 99 compressed tiles | `client_cell_N.dat` |

`client_map_N.dat` holds 65,025 landblock records (`0x80100000..0x801fffff`, DBType `99` / `0x63`
registered by `FUN_1405b6860`). Each record has a little-endian `u32` DID, `u32` length (`16`), and
16 bytes stored in `uint8 data[16]` (`u32 metadata_words[4]`), queried as sub-word slices via
`FUN_1404aeb90(landblock, (len_code << 8) | offset, &out)` (`MapBlock.read_slice`). Byte `+6`
(`0x106`, `MapBlock.secondary_layer_flag`) enables secondary cell/minimap layers (`FUN_1405db070`,
`FUN_1404b37d0`), word 1 low bytes (`+4..+5`) hold water height/key, word 2 holds `area_index`, and
word 3 holds minimap RGBA-like color words. Map artwork lives in separate surface records.

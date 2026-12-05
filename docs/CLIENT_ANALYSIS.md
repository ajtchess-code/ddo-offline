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
`"pl.dll"`. If either loads, it looks up two exports with `GetProcAddress`, `LogWireDataReceived`
and `LogWireDataSent`, and hands them to its network layer. Neither DLL ships with the game, so
normally nothing happens. A small DLL with those two exports, placed next to the client, would be
handed every packet the client sends and receives: a capture that needs no packet sniffer and sees
exactly what the client sees. The argument layout still has to be worked out (the network layer
calls them through an object, so the call sites need tracing in a disassembler). This is only for
the offline server and the player's own client; it shouldn't be used against the live game.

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

`client_map_N.dat` holds 65,025 records per region. Each record has a little-endian
u32 DID, a u32 payload length of 16, and four metadata words. The DID encodes
region N and block coordinates XX, YY. The first three metadata words are
usually zero. The final word varies across nearby blocks. Its role and those
of the first three words remain open. The map artwork lives in separate
surface records.

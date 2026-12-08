# The UI/RPC channel (`80 bd`)

Most game traffic beyond movement and object state is **remote procedure calls** on numbered
interfaces, carried by message op `80 bd` in both directions:

```
00 <u16 method> <u16 interface> <u32 payload length> <payload>      (little endian)
```

Interface numbers all have the high bit set (`0x8573` is conversation). The client's script library
contains a generated stub for every client → server method: it writes the arguments in order, then
hands `interface << 16 | method` to the network natives (group `0x5b2`). There are **520 such methods
on 85 interfaces**. Server → client calls use the same interfaces with their own method numbers; the
client's receive stubs read the payload and call into the UI.

All 13 client requests documented from captures (`docs/LIVE_SESSION_DECODED.md`) are in this list
with matching arguments, which confirms the format.

Argument kinds: `u32`, `u64` (an object instance id or a data id pair), `u8`, and `props` (a
property bundle, variable length). `ddo_offline/client_rpc.py` parses calls and names the ones
below; the server logs every client call it doesn't handle as `[ZONE:RPC] Interface.method`.

How to use this for a new system (bank, trade, enhancements): record the live game doing it, run the
capture through `client_rpc.find_rpc`, and look the calls up here. The client side is already known;
the capture tells which interface is which and what the server answers.

Each interface record also lists every method number it has, in both directions. Taking away the
client's own requests leaves the **server → client methods**. `PTR_FUN_1410e27a8` (`0xbd`/`0x80bd`)
deserializes `(iface << 16) | method` via `FUN_1404cb2d0`, validates against `DAT_141904690 + 0x40`,
and dispatches through `FUN_14037c470` (`VM::CallStaticIFun`) into `WLIB.bin` Section 16 (`functions`,
1,240 populated packages indexed by `pkg_id = iface & 0x7FFF`). `wlib_disasm.parse_section16_packages`
and `tools/wlib_dump.py --rpc-table` recover all static-ifun targets and their `RPCBuffer` (`0x61`)
reader signatures directly.

Counts are from the two shared captures (client → server / server → client).

| Interface | Name | Client → server methods (arguments) | Server → client methods | Seen client → server | Seen server → client |
|---|---|---|---|---|---|
| `839e` |  | `8`(props,u32,u64), `17`(u32), `21`(u64,u32), `37`(u32,u64), `50`(u32,u64), `6a`(props), `74`(u32), `76`(u64), `7d`(u64,u32,u64), `87`(u32), `8a`(u32,u32), `12c`(props), `135`(), `136`(u32), `137`(u32), `138`(), `139`(), `13f`(), `140`(u32), `143`(props), `145`(u32,props), `146`(u32,props,props), `14c`(u32), `150`(), `152`(), `154`() | `39`, `b9`, `bf`, `ca`, `da`, `e7`, `ed`, `f1`, `fe`, `101`, `102`, `103`, `106`, `109`, `12b`, `12f`, `130`, `13a`, `13b`, `13c`, `13d`, `13e`, `141`, `142`, `144`, `147`, `148`, `14d`, `151`, `153`, `155` |  |  |
| `839f` |  | `23`(props), `29`(), `36`(u32,props), `3b`(u32,props), `3f`(props), `49`(props), `4b`() | `24`, `27`, `28`, `2a`, `2e`, `32`, `33`, `34`, `38`, `39`, `3a`, `3e`, `40`, `42`, `44`, `45`, `48`, `4a`, `4c`, `4d` | `23`×1 | `27`×1, `28`×37, `2e`×1, `32`×3, `33`×36, `44`×15, `45`×1 |
| `83a1` | Banner |  | `7`(u32 DID), `9`(u32 banner) |  | `7`×150, `9`×267 |
| `83a5` | GameText | `5`(props,props), `d`(props,u32), `49`(u32), `5e`(props), `6a`(props), `6b`(props), `76`(props,u32), `79`(props), `7d`(props,props), `82`(), `86`(props), `89`(props,props), `8e`(props,u64) | `18`, `19`, `1b`, `1f`, `21`, `25`, `2e`, `42`, `46`, `4a`, `5f`, `68`, `6c`, `6d`, `6e`, `6f`, `77`, `78`, `7a`, `7b`, `7c`, `7e`, `83`, `84`, `87`, `8b`, `8c`, `8d`, `8f`, `91` |  | `1b`×2216, `1f`×2, `42`×88, `46`×177, `6c`×2, `7c`×1 |
| `83a9` | UseItem | `21`(u32,u64), `31`(u64) | `23`, `24`, `2f`, `32` | `21`×36 | `23`×35 |
| `83aa` |  | `5`(u8), `6`(), `7`(), `b`(u64) | `4`, `8`, `9`, `a`, `c` |  | `4`×292 |
| `83ab` |  | `b`(u64), `13`(u64), `a6`(), `e3`(u32,props,u64), `e4`(props,u64), `ef`(u64), `f0`(), `f1`(), `f8`(u64), `103`(), `104`(), `110`(props), `122`(u32), `124`(u32), `125`(u32), `138`(props), `139`(props), `13e`(u32,u64), `142`(), `143`() | `20`, `24`, `26`, `7f`, `82`, `83`, `8b`, `a9`, `ac`, `bb`, `be`, `c5`, `c6`, `c8`, `ca`, `db`, `dc`, `e1`, `e5`, `e8`, `ea`, `eb`, `f3`, `f4`, `f5`, `f9`, `fa`, `ff`, `106`, `107`, `109`, `111`, `120`, `123`, `126`, `127`, `13a`, `13b`, `13c`, `141`, `144`, `145`, `148`, `149`, `14b`, `160`, `16a`, `16d` |  | `24`×2, `7f`×4, `82`×51, `83`×3, `8b`×410, `be`×3, `c5`×3, `c6`×3, `fa`×3 |
| `83b3` |  | `e`(props), `11`(u32,props,props), `51`(u32,props), `69`(u32), `6d`(u32), `6f`(u64,u32,props), `71`(u32), `75`(u32) | `1e`, `27`, `2e`, `33`, `52`, `59`, `62`, `63`, `6a`, `6e`, `70`, `72`, `76`, `7a` | `e`×16 | `62`×2, `63`×7 |
| `83b5` | TargetStatus | `43`(u32), `50`(props), `56`(), `59`(), `68`(u32), `71`(u32,u32), `7b`(u32), `87`(u32), `8b`(u32,u32), `92`(u32), `95`(props), `97`() | `3e`, `41`, `42`, `44`, `49`, `4a`, `4b`, `4c`, `4d`, `4f`, `57`, `58`, `5a`, `5d`, `5e`, `62`, `63`, `66`, `6b`, `6d`, `72`, `73`, `79`, `7c`, `7f`, `89`, `8a`, `8c`, `8d`, `90`, `91`, `94`, `96`, `98` | `56`×2, `7b`×81 | `3e`×11, `41`×232, `42`×70, `49`×11, `4a`×92, `4b`×620, `4c`×700, `4d`×2, `57`×2, `5d`×26, `5e`×671, `62`×647, `63`×59, `73`×29, `89`×26, `8d`×491, `90`×36 |
| `83c0` |  | `2`(u32,props), `c`(props,u64), `1a`(props,props,u32,props), `1b`(props,u32,props) | `6`, `f`, `10`, `11`, `12`, `15`, `1c`, `1d` |  |  |
| `8412` | Container | `11`(props), `12`(u64), `21`(u64), `27`(), `29`(u64), `2b`(), `2f`(u64,u64), `33`(u64), `39`(u64), `41`(u32), `4d`(), `51`(u64,u32), `52`(u64,u32), `53`(u64,u32), `54`(u64,u32), `55`(u64,u32), `5d`(u64), `67`(u64) | `d`, `e`, `15`, `17`, `24`, `25`, `26`, `28`, `2a`, `2c`, `32`, `34`, `3a`, `3b`, `40`, `42`, `4b`, `4e`, `4f`, `56`, `57`, `58`, `59`, `5a`, `5e`, `68`, `69` | `11`×4, `12`×1, `21`×10, `33`×38, `39`×109 | `24`×10, `25`×10, `4b`×27, `4f`×25 |
| `8441` |  | `6`(props) | `7`, `8`, `9`, `a` |  | `8`×6 |
| `84a6` |  | `11`(), `16`(u32), `28`(), `2d`() | `12`, `19`, `1a`, `1c`, `27`, `2e` | `11`×1, `2d`×1 |  |
| `84ae` |  | `1`(props,u32) | `2`, `4`, `5` | `1`×210 |  |
| `84b6` |  | `d`(u32), `f`(u32), `13`(u32), `14`(props), `1b`(), `1d`(props), `23`(u32), `27`(u32,u32), `29`(u32) | `7`, `a`, `c`, `10`, `12`, `15`, `16`, `1c`, `1e`, `1f`, `22`, `24`, `28`, `2a` |  | `22`×36 |
| `84da` |  | `1`(props,u64) | `6` |  |  |
| `84fa` | EffectBar | `12`(props,u64), `1b`(u32,u64), `27`(u64,u32,u64), `2d`(u32,u64), `47`(u32,u32), `5d`(u64), `6a`(props,u64) | `17`, `1d`, `28`, `30`, `3f`(u32 effect_id), `41`(PropertyCollection effect), `44`, `46`, `48`, `52`, `56`, `59`, `5a`, `5b`, `5e`, `6b` |  | `3f`×137, `41`×142 |
| `8518` | CombatFeedback | `1c`(u64), `1e`(u64) | `10`(obj/str, u64), `1b`, `1d` |  | `10`×797 |
| `853a` |  | `3`(u32) | `2`, `4` |  |  |
| `8573` | Conversation | `1`(u32,u32), `b`() | `5`, `6`, `a`, `c` | `1`×115 | `6`×89, `a`×57 |
| `85af` | SocialFeed | `23`(u64), `24`(u32,u32,u64), `25`(u64), `3b`(u32), `51`(props), `5f`(props), `64`(), `73`(u32), `75`(props,u32), `84`(), `85`() | `2b`, `2c`, `2d`, `2e`, `3c`, `43`, `48`, `4e`, `54`, `58`, `62`, `67`, `6a`, `6c`, `6e`, `74`, `76`, `7b`, `7d`, `87`, `88`, `a7`, `a9`, `ab`, `ac`, `b2`, `b4`, `b6`, `b7`, `bb`, `be`, `bf`, `c3`, `c6`, `c8`, `d4` | `5f`×2, `84`×3, `85`×2 | `7b`×2, `7d`×1, `ab`×2, `ac`×830, `b2`×2, `b4`×245, `b6`×675, `bb`×1015, `be`×79, `bf`×2, `c8`×7247 |
| `85cc` | GuildAirship | `3`(), `6`(props), `a`(), `17`(), `1e`(u64), `38`(u64), `4d`(props), `4f`(u64), `9d`(u64), `9f`(u64), `f1`(props), `f3`(props), `109`(props), `156`(u32), `157`(u32,u32), `15c`(), `172`(), `194`(u64), `1bf`(u64), `1c1`(u32), `1fb`(), `20d`(), `24b`(props,u32,u64), `25d`(u64,u32), `25e`(u64,u32) | `56`, `5b`, `60`, `61`, `64`, `65`, `66`, `69`, `75`, `9e`, `a0`, `d0`, `d1`, `d2`, `dc`, `de`, `f2`, `f4`, `108`, `10e`, `113`, `119`, `11b`, `125`, `129`, `12e`, `138`, `13d`, `151`, `154`, `158`, `159`, `15b`, `15d`, `160`, `161`, `174`, `175`, `17a`, `17b`, `197`, `1b1`, `1bb`, `1c0`, `1c2`, `1d8`, `1ea`, `1fa`, `1fc`, `200`, `20e`, `222`, `23a`, `240`, `24c`, `251`, `25b`, `25c`, `25f`, `260`, `265`, `273`, `275`, `27b` | `172`×6 | `129`, `138`, `13d`, `174`, `251`, `265`, `275` |
| `85ea` |  | `1`(u32,props), `2`(props), `6`(), `b`(props), `d`(), `13`(props) | `3`, `4`, `8`, `9`, `a`, `c`, `e`, `f`, `14` | `1`×2, `2`×3, `6`×1, `b`×1, `d`×2 | `9`×3 |
| `85ed` |  | `1`(u32,u32,u64), `2`(u32,u32,u64), `3`(u32,u64), `4`(u32,u64), `11`(u32,u64), `13`(u32,u64) | `5`, `6`, `7`, `8`, `12`, `14` |  |  |
| `85f8` |  | `3`() | `4` |  |  |
| `862b` |  | `3`(), `7`() | `4`, `5`, `6`, `8` | `3`×110 |  |
| `862d` |  | `1`(u64), `3`(), `4`(u64), `5`(), `6`(u32), `7`(u64), `11`(u32,u32) | `2`, `8`, `9`, `a`, `b`, `c`, `f`, `10`, `12` |  |  |
| `8648` | DungeonAlert | `5`(props) | `4`, `6`, `7` |  | `4`×441, `7`×1 |
| `8653` | CursorHover | `1`(props), `8`(u32) | `2`, `9` | `1`×863 |  |
| `865d` |  |  | ? |  | `2`×81, `4`×79 |
| `86aa` | QuestDifficulty | `3`(props,props,u32), `4`(u32) | `2`, `6`, `7`, `8`, `c`, `e`, `10`, `12`, `14`, `16`, `1a` | `3`×12, `4`×25 | `2`×14, `6`×22, `c`×395, `e`×14, `12`×4, `14`×4, `16`×4, `1a`×9 |
| `86ad` | QuestEntrance | `10`(u32,u32,u32,u32,u32,u32), `42`(u64,props), `6e`(), `91`(props), `9b`(props), `b1`(props,props,u64), `d7`(u32) | `39`, `4b`, `4f`, `57`, `58`, `73`, `92`, `9c`, `b4`, `d8` | `10`×13 | `4b`×10, `4f`×2 |
| `86b0` |  | `1`(u64,props) | `2` |  |  |
| `86c4` |  | `1`(), `2`(u64), `5`(u64,u64) | `3`, `4`, `6` |  |  |
| `86cb` | Tooltip | `1`(props), `5`(u32), `9`() | `2`, `4`, `6`, `8`, `a` | `5`×70 | `4`×55, `8`×1 |
| `86d1` |  | `2`(), `5`(u64), `6`(u64), `b`(u64), `d`(u64,props), `f`(u32), `11`(u64), `15`(props), `16`(props), `17`(props), `1b`(props), `1d`(props), `1f`(props), `21`(u32), `22`(u32), `26`(u32), `27`(props,u64), `29`(u32,props), `2b`(props), `2d`(u32,u64), `30`(props), `31`(props,props), `33`(props), `34`(props), `37`(u64), `39`(props), `3b`(u64,props), `3c`(props), `3f`(u8), `41`(props,props,u64), … (101 methods) | `3`, `4`, `7`, `8`, `c`, `e`, `10`, `12`, `13`, `14`, `18`, `19`, `1a`, `1c`, `1e`, `20`, `23`, `24`, `25`, `28`, `2a`, `2c`, `2e`, `2f`, `32`, `35`, `36`, `38`, `3a`, `3d`, `3e`, `40`, `42`, `44`, `48`, `4a`, `4e`, `50`, `52`, `54`, `56`, `5a`, `5c`, `5e`, `60`, `62`, `64`, `68`, `6e`, `6f`, `71`, `73`, `75`, `77`, `79`, `80`, `87`, `89`, `8c`, `8d`, `95`, `97`, `99`, `9f`, `a3`, `a5`, `a9`, `ab`, `ad`, `af`, `b1`, `b3`, `b5`, `ba`, `bb`, `bc`, `bd`, `bf`, `c0`, `c1`, `c3`, `c7`, `c9`, `cb`, `cd`, `cf`, `d3`, `d5`, `d7`, `d9`, `db`, `dd`, `e1`, `e3`, `e5`, `e7`, `e9`, `f3`, `f5`, `f7`, `f9`, `fb`, `fd`, `ff`, `101`, `104`, `105`, `107` |  |  |
| `86df` |  |  | ? |  | `3`×1 |
| `86f6` | QuestReward | `5`(u64), `7`(u64) | `1`, `2`, `6`, `8` | `5`×12 | `1`×6, `2`×1 |
| `86f9` |  | `7`(u64,u32), `8`(u32) | `9`, `a` |  |  |
| `8706` |  | `1`(props) | `2` |  |  |
| `8718` |  |  | ? |  | `1`×25, `2`×24, `b`×21 |
| `8738` |  | `4`(u32,u64,u32,props,props,props), `24`(u64), `2c`(u64), `42`(u64), `44`(u64) | `5`, `13`, `1d`, `25`, `2f`, `43`, `45`, `83`, `88`, `8a` |  | `88`×2, `8a`×2 |
| `8751` |  | `7`(props), `9`() | `1`, `5`, `8`, `a` | `7`×2 | `5`×1 |
| `875d` | AuctionHouse | `8`(u32,props), `16`(u32,props), `1b`(u32,u64), `25`(u32,u32,u32,props), `31`(u32), `32`(u32), `44`(u32,u64), `4e`(u32,u64), `52`(u64), `53`(u64), `56`(u32,u32,props,u32) | `1`, `4`, `9`, `a`, `10`, `14`, `15`, `19`, `1c`, `26`, `33`, `34`, `36`, `39`, `45`, `46`, `4b`, `4f`, `54`, `55`, `57` | `25`×4 | `1`, `4`, `9`, `10`×2 |
| `8772` |  | `3b`(u32,u32) | `c`, `13`, `14`, `15`, `17`, `34`, `38`, `3c`, `46` |  |  |
| `8774` |  | `13`(props), `15`() | `14`, `19`, `2c` |  |  |
| `879e` | TimedUse | `1`(u32,u64), `5`(u32,u64), `9`(u32,u64,u64,u64) | `2`, `6`, `8`, `a` | `9`×6 |  |
| `87f7` |  | `1`(u64,u64), `2`(u32,u32,u32,u64), `5`(u64), `9`(u32,u64), `b`(u32,u32,u64) | `3`, `4`, `6`, `a`, `c` |  |  |
| `87f9` |  | `1`(props) | `2` | `1`×144 |  |
| `883f` |  | `3`(u32,u32,props,props,u32,u64), `d`(u64,u32), `15`(u32), `1d`(u32,props,props,u32,u64), `23`(u32,u32), `2d`() | `4`, `5`, `8`, `e`, `12`, `13`, `16`, `1e`, `1f`, `24`, `25`, `28`, `2c`, `2e` |  | `8`×2 |
| `884e` |  | `13`() | `11`, `22`, `23`, `29` |  |  |
| `888c` |  | `3`(u64), `7`(), `8`(), `b`(u64,u64), `c`(u64) | `4`, `6`, `9`, `a`, `d`, `e` |  |  |
| `88a6` |  | `1`(props,u32), `5`(props,u8), `7`(props), `9`(u32) | `2`, `6`, `8`, `a` |  |  |
| `88b4` | HirelingCommand | `13`(u64), `15`(u64), `16`(u64), `17`(u64), `18`(u32,u64), `19`(u64), `21`(u64), `25`(u32,u64), `27`(u32,u64,u64,u64), `28`(u64,u64,u64), `2d`(u64), `39`(u64) | `1b`, `1c`, `1d`, `1e`, `1f`, `20`, `24`, `26`, `29`, `2a`, `2e`, `3a` | `28`×16 |  |
| `88be` | Hireling | `1`(u32), `2`(), `5`(u64), `6`(u64), `7`(u64), `d`(u64), `10`(props,u64,u64), `11`(u32,u64,u64), `1b`(u64), `1d`(u64,u64), `25`(u64), `2b`(u32,u64), `3b`(props), `4f`(u32,u32,u64,u64), `53`(u64), `5a`(u32,u32,u32,u64), `5d`(u32,u32,u64) | `3`, `4`, `8`, `9`, `a`, `16`, `17`, `18`, `1c`, `1e`, `1f`, `21`, `23`, `28`, `2c`, `31`, `32`, `38`, `3c`, `42`, `43`, `50`, `54`, `55`, `5c`, `5e` | `d`×3, `25`×3, `2b`×5, `3b`×6 | `21`×6, `23`×5, `31`×10, `32`×11, `38`×35, `42`×382, `43`×22 |
| `8924` |  | `8`(), `e`(), `1a`(), `1f`(u32), `21`(u32,props,u32) | `2`, `9`, `a`, `d`, `f`, `1c`, `20`, `22`, `26`, `27` | `8`×2, `21`×2 | `2`×1, `26`×3, `27`×3 |
| `8940` |  | `7`(props) | `8`, `9`, `b`, `c` |  |  |
| `895a` | Bank | `1`(props,u32,u64), `b`(u32,u32,u64,u64), `c`(u64,u32,u64), `13`(u64), `17`(u32), `18`(u32), `1b`(u32,u64), `1f`(u32,u64), `23`(u64,u32,u32,u64), `3c`(u32,u64), `3e`(props,u32,u32), `41`(u64,u32), `43`(u64,u32,u64), `45`(props,u64,u32), `67`(props,u32,u64) | `2`, `6`, `d`, `e`, `10`, `14`, `15`, `19`, `1a`, `21`, `22`, `24`, `39`, `3f`, `40`, `42`, `44`, `46`, `52`, `53`, `54`, `68` | `1`×8, `b`×2, `c`×2, `3c`×8, `67`×8 | `6`, `10`, `39` |
| `895b` |  | `1`(props,props), `8`(u64), `d`(u64), `e`(u64,u32), `43`(u32,u32,u32,u64) | `2`, `10`, `11`, `12`, `13`, `14`, `16`, `28`, `2c`, `30`, `42`, `44`, `4a`, `50` |  |  |
| `8984` |  | `f`(props,props), `19`(props,props) | `3`, `10`, `11`, `1a` |  |  |
| `89cb` |  | `9`(u64), `b`(u64), `d`(u32), `15`(props), `24`(u64), `3c`(u64), `3e`(u64), `44`(u32) | `a`, `c`, `e`, `16`, `25`, `30`, `31`, `33`, `3d`, `3f`, `45`, `46` |  |  |
| `8a38` | ItemInspection | `1d`(u32), `23`(props) | `1e`, `20`, `22`, `24` | `1d`×162, `23`×5 | `1e`×76, `22` |
| `8a3b` | Target | `3`(u64) | `2`, `4` | `3`×78 |  |
| `8a6a` |  | `1`(props), `5`(), `b`(u64), `11`(u32,u64), `13`(u32,u32), `15`(u32,u32), `1b`() | `2`, `4`, `6`, `c`, `d`, `12`, `14`, `16`, `1a`, `1c`, `1d`, `20` |  |  |
| `8a84` |  | `7`(props,u64) | `3`, `4`, `8` | `7`×46 |  |
| `8ab5` |  | `1`(), `5`(u32), `9`(u32), `b`(), `f`(u32,u32), `13`(props,u32), `1b`(u32,u32,u64) | `2`, `4`, `6`, `a`, `d`, `e`, `10`, `11`, `14`, `18`, `1c` | `1`×2, `b`×2 | `4`×2, `d`×1 |
| `8ac5` |  | `3`(u64), `5`(u64,u64), `9`(props) | `1`, `4`, `6`, `7`, `a` |  |  |
| `8ac8` |  | `1`(u64,props) | `2` |  |  |
| `8ae1` | Ability | `3`(props,u32), `9`(u32,u32), `b`(u32,u32), `15`(u32,u32), `1b`(props,u32), `1e`(u32,u32), `20`(u32,u32), `21`(u32,u32) | `1`, `2`, `4`, `6`, `7`, `a`, `c`, `e`, `f`, `11`, `13`, `16`, `18`, `19`, `1d`, `22`, `25`, `28`, `29`, `2a`, `2b`, `2c`, `2d`, `2e`, `2f`, `30`, `31` | `3`×7 | `6`×3, `7`×7, `e`×4, `13`×7, `28`×1 |
| `8ae7` |  | `5`(), `6`() | `3`, `7`, `8` |  |  |
| `8b10` |  | `1`(props,u32), `3`(u32), `7`(u32), `9`(u32,u32), `b`(u64,u32,u32), `f`(u64,u32,u32) | `2`, `4`, `5`, `8`, `a`, `c`, `e`, `10`, `11` |  |  |
| `8b1a` |  | `7`(u32), `a`(props,u64,u32,u32) | `8`, `b`, `c` |  |  |
| `8b26` | Description | `7`(u32), `b`(u32), `11`(u32) | `8`, `9`, `d`, `e`, `10`, `12` | `7`×6, `b`×502 | `9`×5, `d`×490, `10`×95 |
| `8b60` |  | `1`(), `5`(u32) | `3`, `4`, `6` |  |  |
| `8b6e` |  | `3`(u32), `6`(u64), `9`() | `2`, `4`, `5`, `a`, `e` | `9`×1 | `a`×1 |
| `8b85` |  | `1`(props,u32,u32) | `2`, `4` |  |  |
| `8b92` |  | `2`(u8,u8,u8,u32,u32,u64) | `1` |  |  |
| `8b9c` |  | `1`() | `2`, `4` |  | `4`×52 |
| `8bbf` |  | `1`(u64), `7`(props,u64), `9`(u64), `f`(u32,u32,u32,u64), `13`(u32,u32,u64), `19`(u32,u32,u32,u64), `1b`(u32,u32,u32,u32,u64), `1d`(u32,u32,u64) | `2`, `4`, `8`, `a`, `e`, `10`, `11`, `12`, `14`, `15`, `17`, `1a`, `1c`, `1e` |  |  |
| `8be8` |  | `5`() | `1`, `4`, `6` | `5`×2 | `4`×1 |
| `8bfa` |  | `1`(props,u64), `2`(u32,u64,u64), `b`(u64), `f`(u64), `10`(u64), `25`(u32,u64), `26`(u64,u32,u64) | `8`, `c`, `d`, `e`, `11`, `12`, `1e`, `1f`, `22`, `24`, `27`, `28`, `2c` |  |  |
| `8c15` |  | `1`(u32,u64) | `2` |  |  |
| `8c16` |  | `1`() | `2`, `4` |  |  |
| `8c4a` |  | `1`(u32,u64,u32), `2`(u32,u64,u32,u32), `5`(u32,u64,u64,u32), `10`(u64,u32,u64), `13`(u64,u64), `16`(u64,u64), `1b`(u64,u64) | `3`, `4`, `6`, `7`, `a`, `c`, `d`, `f`, `14`, `15`, `17`, `18`, `19`, `1a`, `1c`, `1e`, `20`, `21`, `27`, `28`, `29`, `2b` |  | `21`×8, `27`×3 |
| `8c60` |  | `1`(props) | `2` |  |  |
| `8cb2` |  |  | ? |  | `b`×1 |
| `8cc9` |  | `3`(u32), `4`() | `5`, `7`, `8` | `4`×1 | `5`×2 |
| `8ce5` |  | `4`(u32,u32), `5`(props,u32), `6`(u32,u32), `13`(u32,u32) | `3`, `7`, `8`, `d`, `e`, `f`, `11`, `12`, `14`, `15`, `16`, `17`, `18`, `19` |  | `7`×1 |
| `8d0a` |  |  | ? |  | `2`×1, `3`×7, `b`×48, `d`×48 |
| `8d45` |  | `1`(props) | `2` |  |  |

## Using an item

- Client: `UseItem.use` (`83a9` method `21`): u32 request counter, u64 item.
- Server, every time (live): `83a9` method `23`, payload `<u32 the same request counter>` followed by a
  block that starts `02 <u32 tick> <u32 tick>` (a start/end pair) and carries the item's state.
- The item template says what using it does: `Usage@Usable.m_didAction` is the action played
  (a tome: 0x7000B96E, a 10 s "Reading..." progress bar, "Interrupted!" if broken off), plus
  `Usage_IsDestroyedOnUse`, `Usage_MinLevel` and `Usage@Usable.m_bRequestConformation` (the client
  asks "are you sure?" itself before sending the request).
- Progress-bar actions (Resting, Using, Opening, Searching, Summoning, Reading) all use bar
  0x10000C5A and the same script bundle layout; the server builds unrecorded ones from the recorded
  Rest action (`action_script.derive_progress_template`).

## Conversation.show_dialogue (0x8573 / 06), fully decoded

`dialogue_builder.py` documents and builds the whole body: interaction range, the dialog's object
ids, one record per option (click value, dialog 29 / 7, closes flag, order, label StringInfo),
the NPC's line, a title line and the NPC's name, then the NPC's object id. Every recorded Jeets
step rebuilds byte for byte. The click (`0x8573 / 01`) sends back the option's value and dialog.

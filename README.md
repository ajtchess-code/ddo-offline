<p align="center">
  <img src="docs/img/banner.jpg" alt="DDO Offline — Open-Source Local Server for Eberron" width="100%">
</p>

<p align="center">
  <b>A single-player, offline local server for the unmodified Dungeons &amp; Dragons Online client — with a native DDO-styled launcher, built-in GitHub auto-updater, and web dashboard.</b>
</p>

<p align="center">
  <a href="https://github.com/ajtchess-code/ddo-offline/releases/latest"><img src="https://img.shields.io/github/v/release/ajtchess-code/ddo-offline?label=release&color=D9A441" alt="Latest Release"></a>
  <img src="https://img.shields.io/badge/Python-3.10%2B%20(stdlib)-3776AB?logo=python&logoColor=white" alt="Python 3.10+ stdlib">
  <img src="https://img.shields.io/badge/database-SQLite-003B57?logo=sqlite&logoColor=white" alt="SQLite">
  <img src="https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-161925" alt="Windows 10 | 11">
  <img src="https://img.shields.io/badge/zones-18%20zones%20%C2%B7%2019%20portals-9C1616" alt="18 Zones, 19 Portals">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-GPL--3.0-38C172" alt="GPL-3.0 License"></a>
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#features">Features</a> ·
  <a href="#in-game-commands">Commands &amp; tips</a> ·
  <a href="#updates">Auto-updates</a> ·
  <a href="#roadmap">Roadmap</a> ·
  <a href="#for-developers">Developers</a> ·
  <a href="#faq">FAQ</a> ·
  <a href="#legal">Legal</a>
</p>

---

## What is DDO Offline?

**DDO Offline** runs a clean-room Turbine v2 game server locally on `127.0.0.1` and launches your **unmodified Dungeons & Dragons Online client** (`dndclient64.exe`) against it. Play solo, completely offline, at your own pace: your client never contacts live servers, your characters are saved in a single portable SQLite file on your PC, and your official DDO installation is never patched or altered.

<table>
  <tr>
    <td width="33%" valign="top">
      <h3>⚔️ Eberron, offline</h3>
      Create any race, class, archetype, or iconic with all 507 VIP unlocks, explore 18 Stormreach &amp; Korthos zones with 19 live portals, talk to Jeets Shimis, and fight live monsters on the unmodified 64-bit client.
    </td>
    <td width="33%" valign="top">
      <h3>🛡️ Native DDO-styled launcher</h3>
      One-click <b>PLAY</b> with no login credentials required, a classic DDO patching screen for updates, quick-spawn world selection, an in-game Offline DDO Store (<code>Ctrl+S</code>, 0 DP), and a browser dashboard at <code>127.0.0.1:8080/ui</code>.
    </td>
    <td width="33%" valign="top">
      <h3>🔄 Self-updating &amp; zero setup</h3>
      No Admin rights, no Git, and no Python required — the Windows installer sets up a portable Python runtime automatically and every installed copy picks up new updates straight from GitHub while keeping your saves untouched.
    </td>
  </tr>
</table>

---

## Quick start

1. **Download [`DDO-Offline-Setup.exe`](https://github.com/ajtchess-code/ddo-offline/releases/latest)** from the Releases page and double-click it.
2. **Follow the setup wizard:** accept the GPL-3.0 license and confirm your existing Dungeons &amp; Dragons Online folder (auto-detected automatically for SSG, Steam, and custom paths).
3. **Click Play DDO Offline** from your Desktop or Start Menu.
4. **Press PLAY** on the DDO Offline launcher — the local server starts, `dndclient64.exe` launches directly into Character Select, and everything shuts down cleanly when you exit the game.

> Or install directly from PowerShell in one line:
> ```powershell
> irm https://raw.githubusercontent.com/ajtchess-code/ddo-offline/main/installer/Install-DDO-Offline.ps1 | iex
> ```

| You need | Details |
| --- | --- |
| **Windows 10 or 11 (64-bit)** | Installs cleanly to `%LOCALAPPDATA%\DDO-Offline` with **no Administrator prompt** |
| **Dungeons &amp; Dragons Online** | Not included. Use your own installed copy (`dndclient64.exe` + `.dat` archives) — never modified |
| **Python 3.10+** | *Optional* — if you don't have Python installed, the installer automatically downloads a self-contained portable Python 3.12 runtime (~10 MB) |
| **Zero pip dependencies** | 100% pure Python standard library + built-in SQLite |

---

## Features

| Area | What works today |
| --- | --- |
| **Protocol &amp; Server** | Clean-room GLS HTTP/SOAP auth (`:8080`), Turbine v2 UDP World (`:9000`), Zone (`:9001`), and Chat (`:2900`) servers with exact ISAAC cipher, split checksums, and C→S Huffman decompression from your local `client_general.dat`. |
| **Character Creation &amp; Unlocks** | All 15 classes, 10 archetypes, 30 races &amp; iconics, 32-point builds, 50 character slots, VIP + all 507 billing unlocks, full 3D head/hair/appearance splicing, character delete, and persistent SQLite roster. |
| **18 Zones &amp; 19 Live Portals** | The Grotto, Shipwreck Shore, Korthos Village, The Harbor, The Marketplace, Houses Jorasco / Kundarak / Cannith / Deneith / Phiarlan, Inspired Quarter, Gatekeepers Grove, Hall of Heroes, The Leaky Dinghy, Heyton's Rest, The Storehouse's Secret, and more — with live `00000802` zone handoffs. |
| **Movement &amp; Starter Quest** | Smooth 4-tick ring-buffer movement physics, 16-zone terrain heightmaps, and Jeets Shimis' full 11-step beach-to-camp quest (48-frame paced camp walk + all 7/7 starter weapons with real inventory icons). |
| **Live Combat, Spells &amp; Buffs** | Real `04 40` HP/SP/Ability Score sync, d20 melee &amp; spellcasting, spell cooldowns, timed buff spells (`Mage Armor`, `Heroism`, `Haste`, etc.), AoE spells (`Fireball`, `Web`, `Soundburst`, etc.) with Fortitude/Reflex/Will saving throws &amp; monster CC debuffs, out-of-combat passive HP/SP regeneration, real-time combat log chat, and monsters that notice you, steer round walls and each other, walk home when they give up, and fight by role (melee, ranged, casters that heal friends) with blows that land at the swing's hit frame. Server panel options for proximity aggro and the current game's hit-chance formula. |
| **Inventory, Bank, Vendors &amp; Quests** | SQLite persistence for backpack items, Kundarak bank vault (`!bank`, `!deposit`, `!withdraw`), trained enhancements (`!resetap`), and quest journal progress; interactive Vendor (`!shop`, `!buy`, `!sell`), Banker, Healer, Trainer (`!levelup`), and Korthos Quest Giver end-reward turn-ins (`!reward`, `!claim`). |
| **100% `.dat` Archive Decoding** | Pure-Python decoders covering all 18 installed `.dat`/`.datx` archives (54 record families, ~1.56M records): templates, room &amp; physics/MOPP meshes, Havok animations, exact world places, Huffman codebooks, name/taboo rules, UI layouts, materials/GLSL, particles, and audio. |
| **In-Game Offline DDO Store** | Press **`Ctrl+S`** in-game to open the native CEF Store redirected locally to `127.0.0.1:8080/store/` — every item costs **0 DDO Points**, delivers live in-game, and renders real official **105×105 artwork** decoded directly from your local `client_surface.dat`. |
| **Web Dashboard &amp; `.dat` Toolkit** | Live browser control panel at `http://127.0.0.1:8080/ui` for zone teleports, active UDP session telemetry, character sheets, rules DB search, `.dat` archive inspection, and `.pcapng` zone importing. |

---

## Launcher: Account, Panel and Co-Op

| Button | What it does |
| --- | --- |
| **COMMUNITY** / **SUPPORT** | Open the [DDO Offline Discord](https://discord.gg/ddo-offline) and its support channel |
| **ACCOUNT** | Your Co-Op account name (chosen during setup) and the link to your Discord account |
| **PANEL** | Server settings (experience and gold rates, DDO Points, VIP, expansions & packs) and a character editor with past lives, showing the game's own icons from your client |
| **CO-OP** | The players who added you to their session: green while they host, red when offline. Select one and press **PLAY** to join with your own characters; their progress comes home when you quit |

To host, turn on **Hosting** in the Co-Op list (or *Host Co-Op When I Play* in the ▼ menu), add your friends with **Add player...**, and press PLAY. Each player keeps their own experience rate and settings. The launcher asks your router to open the ports with UPnP; if it can't, forward **UDP 9000, 9001, 2900** and **TCP 9010** to your PC (or play over a LAN / VPN such as Tailscale). Guests on the same network connect directly.

---

## In-game commands

Type these in local **Say** chat while in-game:

| Command | Effect |
| --- | --- |
| `!tp <zone>` | Live Zone Handoff teleport — recorded zones (`!tp harbor`, `!tp marketplace`, `!tp korthos`, `!tp grotto`, `!tp hall`) or any DAT dungeon/outdoor area |
| `!rest` / `!heal` | Instantly restore 100% Hit Points and Spell Points |
| `!stats` / `!saves` | Print your live level, HP/SP, XP, gold, kills, saving throws (Fort/Ref/Will), Spell DC, and Effective AC |
| `!inv` / `!buffs` | View your tracked backpack items/sell values or active timed buffs |
| `!shop` / `!buy <item>` / `!sell <item>` | Browse, buy from, or sell backpack items to a targeted vendor |
| `!bank` / `!deposit <item>` / `!withdraw <item>` | Store and retrieve items in your persistent SQLite Kundarak bank vault |
| `!quest` / `!reward` / `!claim <#>` | Check active quest status, open pending quest end-reward offers, or claim a chosen reward |
| `!levelup` / `!resetap` | Check/apply heroic level advancement or refund all spent Enhancement Action Points |
| `!places` / `!zones` | List NPCs/services in the current area or quick-teleport zone aliases |
| `!help` | Print the full in-game offline command summary |
| `!mark <note>` | Drop a timestamped marker into `captures/ddo_udp_*.jsonl` for protocol analysis (start with `play --capture`) |
| `Ctrl+S` | Open the local **Offline DDO Store** (0 DP, live delivery) |

---

## Updates

Every installed copy automatically checks this repository whenever you open **Play DDO Offline**. When new commits are pushed to `main`, the launcher displays DDO's classic green patching screen, downloads the update, refreshes static zone data, and shows the latest commit notes right in the launcher news box.

<details>
<summary><b>How auto-updates work</b></summary>

<br>

- **Installed via Setup.exe / ZIP (no Git needed):** downloads the latest GitHub archive, replaces managed code (`ddo_offline/`, `installer/`, static `data/*.json*` &amp; `data/zones/`), prunes removed scripts, and re-seeds `data/zone_catalog.json.gz` into SQLite.
- **Cloned with Git (developer checkouts):** skips automatic overwrites when `.git/` is detected so your local work is never clobbered — use `git pull` (or pass `--force` to override).
- **Your personal data is never touched:** `config.json`, `data/ddo_offline.db` (your saved characters &amp; store history), `captures/`, and `runtime/` are strictly protected on every update.
- You can also update manually anytime from the Web Dashboard (**Check Updates**) or CLI:
  ```powershell
  python -m ddo_offline update --check
  python -m ddo_offline update
  ```

</details>

---

## Roadmap

DDO Offline is actively developed in the open. Contributions, packet analyses, and bug reports are very welcome!

<details>
<summary><b>What's next on the roadmap</b></summary>

<br>

1. **Inventory, Equipment &amp; Hotbar Manager** — general bag slot moves, weapon/armor equip visual swaps (`0x895A`), consumable potions/scrolls, and persistent inventory across relogs.
2. **Monster AI, Aggro &amp; Dungeon Scripting** — proximity aggro, NPC/monster pathing (`03 00 02 ... 53`), counter-attacks on a timer, dungeon doors/levers/traps, and full Grotto completion.
3. **In-Game Character Progression** — Class Trainers (level-up RPCs), Enhancement Tree AP spend/reset, and spellbook memorization at taverns &amp; rest shrines.
4. **Economy &amp; World Systems** — Vendors (buy/sell/repair), treasure chests &amp; loot windows, interactive rest/resurrection shrines, and shared bank storage.
5. **Procedural Zone Spawner** — decoding `client_cell_*.dat` / `client_gamelogic.dat` area layouts to spawn any dungeon or wilderness zone without needing a prior packet capture.

</details>

---

## Recording captures for bug reports

Found something broken (a jump, a dialogue, falling through the floor)? Record it and share it:

1. Start **Record DDO Capture** (Start Menu, the launcher's **▼** menu, or `installer\Capture-DDO-Offline.cmd`).
2. Choose **1** to record a session on DDO Offline, or **2** to record the official game for comparison
   (uses Windows' built-in `pktmon`; Windows asks for admin rights).
3. Give it a short name and say what you're testing, then play. Two ways to mark moments:
   - press **Ctrl+Alt+N** in the game (you'll hear a beep) and describe each marker when you finish, or
   - type a note in the capture window and press **Enter** (e.g. `lever did nothing`).

   The capture window's title shows the recording time, packet count and markers so far.
4. When the game closes, the tool decodes the recording with your local game data, scrubs known
   account and login identifiers, and saves the session with a manifest. Review the files listed in
   the export preview. If you approve the upload, the tool publishes the entire session in one commit
   to your **private** `ddo-captures` repository.

After decoding, the tool also:
- **checks the recording's quality** by counting the zone packets that never made it into the
  capture. Wi-Fi recordings of the official game often drop several percent, mostly in the burst when
  you enter a zone, which loses monsters and NPCs. **Record the live game over wired Ethernet if you can.**
- **names the zones and quests** it saw, and keeps a checklist of what's been recorded. Choose
  **5) What should I record next?** (or `capture --checklist`) to see it. Scripted quests need an
  offline run; the rest need a live one.
- **includes the game client's own log** (`dndclient64.log`, scrubbed), with its errors summarized in
  the session README. These explain why the client rejected something the offline server sent.

From a terminal: `python -m ddo_offline capture --offline|--live|--decode FILE|--upload FOLDER|--checklist`.

See the [research master document](docs/RESEARCH.md) for verified findings and open questions,
and the [documentation index](docs/README.md) to locate subsystem notes, tools, and tests.
Use the [Research Workbench guide](docs/research-workbench.md) to compare zone coverage and quest events,
review quest drafts, and verify changes with headless scenarios. Open **Research** in the local dashboard
to view or annotate the generated reports.

## For developers

```powershell
git clone https://github.com/ajtchess-code/ddo-offline.git
cd ddo-offline

# One-click: start local server & launch dndclient64.exe
python -m ddo_offline play --no-update

# Or run server and client in separate terminals (for live logs):
python -m ddo_offline serve
python -m ddo_offline launch

# Run the unit tests (zero external dependencies)
python -m unittest discover -s tests -v

# Rebuild dist/DDO-Offline-Setup.exe using built-in Windows .NET csc.exe
powershell -ExecutionPolicy Bypass -File installer\build_installer_exe.ps1
```

<details>
<summary><b>Architecture &amp; where your data lives</b></summary>

<br>

DDO Offline intentionally uses **pure Python 3 standard library + SQLite** with zero third-party `pip` packages so anyone can inspect, modify, test, and package the entire emulator in seconds.

| Path | Contents |
| --- | --- |
| `ddo_offline/` | Core GLS HTTP/SOAP server, Turbine v2 UDP protocol, combat/movement engine, `.dat` &amp; `0x41` icon decoder, Web UI/Store, and GitHub updater |
| `installer/` | Native DDO-styled Windows Setup Wizard, Launcher/Patcher, Uninstaller, and `Setup.exe` builder |
| `data/zones/` | Lightweight compressed zone load streams + `zone_catalog.json.gz` seed (auto-loaded on first run) |
| `data/ddo_offline.db` | Local SQLite database containing your saved characters (`offline_roster`), store history, and seeded zones (never committed to Git or overwritten by updates) |
| `config.json` | Your local DDO folder path, server name, ports, and `community_url` / `support_url` links |
| `captures/` | Local UDP packet capture logs (`ddo_udp_*.jsonl`), written by `serve` or `play --capture`, capped at 256 MB per session (gitignored) |
| `runtime/` | Optional portable Python 3.12 runtime downloaded by the installer if system Python isn't present |

</details>

---

## FAQ

<details>
<summary><b>Does this modify my official Dungeons &amp; Dragons Online installation?</b></summary>

<br>

**No.** Your DDO folder is opened strictly read-only. DDO Offline launches your unmodified `dndclient64.exe` with command-line arguments pointing it at `127.0.0.1` instead of live servers.

</details>

<details>
<summary><b>Why does the launcher look like DDO's native launcher without shipping DDO art on GitHub?</b></summary>

<br>

At runtime on your PC, `installer/Launch-DDO-Offline.ps1` reads the theme images directly from your own installed `<DDO>\themes\DDO\` folder (and the Store decodes item icons live from your own `client_surface.dat`). Nothing proprietary is stored in this repository.

</details>

<details>
<summary><b>Why does Windows SmartScreen show "Unknown publisher" on Setup.exe?</b></summary>

<br>

`DDO-Offline-Setup.exe` is an open-source, unsigned community executable compiled directly from [`installer/SetupApp.cs`](installer/SetupApp.cs) (no commercial code-signing certificate). Click **More info → Run anyway**, or inspect the source and compile it yourself in 1 second via `installer\build_installer_exe.ps1`, or run the transparent PowerShell one-liner above.

</details>

<details>
<summary><b>How do I uninstall DDO Offline without losing my characters?</b></summary>

<br>

Use **Uninstall DDO Offline** in your Start Menu or Windows **Add or Remove Programs**. When prompted, click **Yes** to automatically back up your saved characters (`ddo_offline.db`) and `config.json` to `Documents\DDO-Offline-Backup`.

</details>

---

## Community

- **Bug reports &amp; feature requests:** [GitHub Issues](https://github.com/ajtchess-code/ddo-offline/issues)
- **Discord:** Community &amp; Support Discord links will be wired directly into the launcher's `COMMUNITY` and `SUPPORT` buttons once open!

---

## Legal

DDO Offline is an independent, clean-room, open-source preservation project for personal offline use. It is **not affiliated with, endorsed by, or supported by** Standing Stone Games LLC, Daybreak Game Company, Wizards of the Coast LLC, or Hasbro, Inc.

*Dungeons &amp; Dragons Online*, the client executables, `.dat` archives, artwork, audio, and game text belong to their respective owners. This repository does not distribute any proprietary game client files, binaries, or `.dat` assets — all game assets are read locally at runtime from your own legally installed copy of the game. Do not use this software to interfere with or connect to official live servers.

All original source code in this repository is licensed under the **[GNU General Public License v3.0 or later (GPL-3.0-or-later)](LICENSE)**, provided *as is* without warranty of any kind.

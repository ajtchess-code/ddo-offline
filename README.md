# Dungeons & Dragons Online — Offline Edition

An open-source, clean-room local offline server emulator and Turbine asset toolkit for **Dungeons & Dragons Online (DDO)** written in pure Python 3 stdlib + SQLite.

Runs completely locally on `127.0.0.1` alongside your **unmodified** installed copy of DDO (`dndclient64.exe`).

---

## One-Click Windows Installation (Recommended)

1. Make sure you have **Dungeons & Dragons Online** installed on your PC.
2. Download **`DDO-Offline-Setup.exe`** from the [Latest Release](https://github.com/ajtchess-code/ddo-offline/releases/latest) and double-click it — **no admin rights, Python, or Git required!**
   - The DDO-themed setup wizard automatically detects your DDO folder, downloads a portable Python 3.12 runtime if you don't already have Python 3.10+, installs into `%LOCALAPPDATA%\DDO-Offline`, seeds all 18 zones, and creates **Play DDO Offline** shortcuts on your Desktop and Start Menu.

Or install directly from PowerShell in one line:
```powershell
irm https://raw.githubusercontent.com/ajtchess-code/ddo-offline/main/installer/Install-DDO-Offline.ps1 | iex
```

---

## Automatic Updates

Every installed copy automatically checks `github.com/ajtchess-code/ddo-offline` for new updates whenever you open **Play DDO Offline**:
- Downloads and applies updated server code and new zone data automatically.
- **Strictly preserves** your `config.json`, saved characters (`data/ddo_offline.db`), and local captures (`captures/`).
- You can also trigger an update manually anytime via the **Web Dashboard** (`http://127.0.0.1:8080/ui` → **Check Updates**) or CLI:
  ```powershell
  python -m ddo_offline update --check
  python -m ddo_offline update
  ```

---

## What Works Today

- **Local GLS Auth + Turbine v2 UDP Server** (`:8080` HTTP/SOAP, `:9000` World, `:9001` Zone, `:2900` Chat) with exact ISAAC cipher, split checksums, and C→S Huffman decompression (`client_general.dat`).
- **Full Character Select & Creation** — VIP + all 507 unlocks (all races, classes, archetypes, iconics, 32-point builds), 3D head/appearance splicing, character delete, and SQLite persistence.
- **18 Playable Zones & 19 Live Portals** — The Grotto, Shipwreck Shore, Korthos Village, The Harbor, The Marketplace, Houses Jorasco/Kundarak/Cannith/Deneith/Phiarlan, Hall of Heroes, and more. Type `!tp harbor` (or `!tp marketplace`, `!tp korthos`, `!tp grotto`) in local Say chat or teleport from the Web Dashboard.
- **Smooth Movement & Scripted Starter Quest** — 4-tick input ring-buffer physics integration, 16-zone terrain heightmap, Jeets Shimis 11-step beach-to-camp quest with all 7 starter weapons + real icons.
- **Live Combat & Vitals Prototype** — Real HP/SP/Abilities sync, d20 melee & spellcasting, monster HP/death, combat log, `!rest` / `!stats` / `!zones`.
- **In-Game Offline DDO Store (`Ctrl+S`)** — Redirected locally to `http://127.0.0.1:8080/store/` with official 105×105 artwork decoded live from your local `client_surface.dat` (0 DDO Points, live delivery).

---

## Developer / Source Usage

```powershell
git clone https://github.com/ajtchess-code/ddo-offline.git
cd ddo-offline

# One-click: auto-check updates, start server, launch dndclient64.exe
python -m ddo_offline play

# Or run server and client in separate terminals:
python -m ddo_offline serve
python -m ddo_offline launch

# Run the full unit test suite (zero external dependencies)
python -m unittest discover -s tests -v

# Rebuild the Windows .exe installer (uses built-in Windows iexpress.exe)
powershell -ExecutionPolicy Bypass -File installer\build_installer_exe.ps1
```

---

## Architecture

- **Language:** Pure Python 3.10+ standard library (zero third-party `pip` dependencies).
- **Storage:** Embedded SQLite (`data/ddo_offline.db`, auto-seeded from `data/zone_catalog.json.gz`).
- **Clean-Room & Legal Notice:** This project never modifies, patches, or redistributes proprietary Standing Stone Games / Turbine binaries, `.dat` archives, or artwork. All client textures, strings, and Huffman tables are read locally at runtime from your own DDO installation.

---

## License

Licensed under the **GNU General Public License v3.0 or later (GPL-3.0-or-later)**. See [LICENSE](LICENSE) for the full text.

"""Unified CLI for DDO Offline foundation toolkit."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Callable, Optional

from .config import DEFAULT_CONFIG_PATH, OfflineConfig
from .dat_reader import TurbineDatArchive, extract_printable_strings
from .ddobuilder_importer import import_ddobuilder_directory
from .enum_reader import iter_enum_entries
from .gls_server import LocalGLSServer
from .huffman import DDO_WORLD_C2S_GUID, DDO_WORLD_S2C_GUID, TurbineHuffmanDecoder
from .launcher import launch_offline_client
from .pcap_analyzer import analyze_capture
from .property_schema import PropertyDefinition, load_ddo_property_definitions
from .rules_db import OfflineRulesDB
from .string_table import iter_localized_strings
from .weenie_reader import load_weenie_from_dat
from .turbine_protocol import (
    LOTRO_SYNACK_TRAILER,
    NULL_SYNACK_TRAILER,
    TurbineHandshakeHandler,
)
from .udp_server import LocalUDPServer, inspect_turbine_datagram
from .web_ui import OfflineWebRouter


def _cmd_config(args: argparse.Namespace, cfg: OfflineConfig) -> int:
    if args.action == "show":
        detected = cfg.find_ddo_install()
        exe = cfg.find_client_executable()
        info = {
            "config_file": str(DEFAULT_CONFIG_PATH),
            "ddo_install_dir_configured": cfg.ddo_install_dir or "(auto)",
            "ddo_install_detected": str(detected) if detected else None,
            "client_executable": str(exe) if exe else None,
            "bind_host": cfg.bind_host,
            "gls_http_port": cfg.gls_http_port,
            "world_udp_port": cfg.world_udp_port,
            "chat_udp_port": cfg.chat_udp_port,
            "world_name": cfg.world_name,
        }
        print(json.dumps(info, indent=2))
        return 0

    if args.action == "set-ddo":
        p = Path(args.path)
        if not p.exists():
            print(f"Error: path does not exist: {p}", file=sys.stderr)
            return 1
        cfg.ddo_install_dir = str(p.resolve())
        cfg.save()
        print(f"Saved ddo_install_dir = {cfg.ddo_install_dir}")
        return 0

    return 1


def _resolve_synack_trailer(spec: str) -> bytes:
    s = spec.strip().lower()
    if s == "zeros":
        return NULL_SYNACK_TRAILER
    if s == "none":
        return b""
    if s == "lotro":
        return LOTRO_SYNACK_TRAILER
    if s == "didver":
        return bytes.fromhex("12121f5f3a68ae4b971a8166f9f34982")
    return bytes.fromhex(spec.replace("-", "").replace(" ", ""))


def _cmd_serve(args: argparse.Namespace, cfg: OfflineConfig) -> int:
    from .zone_importer import seed_zone_catalog_if_empty

    seed_zone_catalog_if_empty(db_path=cfg.resolve_path(cfg.database_path))
    from .wire_properties import PropertySchemaCache

    PropertySchemaCache.configure(cfg.find_ddo_install())
    from . import terrain as _terrain

    _terrain.configure(cfg.find_ddo_install())
    from . import cellmesh as _cellmesh

    _cellmesh.configure(cfg.find_ddo_install())
    from . import templates as _templates

    _templates.configure(cfg.find_ddo_install())
    from . import areas as _areas

    _areas.configure(cfg.find_ddo_install(), cfg.resolve_path(cfg.database_path).parent)
    from . import npc_places as _npc_places

    _npc_places.configure(cfg.find_ddo_install(), cfg.resolve_path(cfg.database_path).parent)
    from . import npc_conversations as _npc_conv

    _npc_conv.configure(cfg.find_ddo_install())
    udp = LocalUDPServer(cfg, quiet=args.quiet, verbose=getattr(args, "verbose", False))
    trailer = _resolve_synack_trailer(args.synack_trailer)
    huffman = None
    install_dir = cfg.find_ddo_install()
    if install_dir is not None:
        general_dat = install_dir / "client_general.dat"
        if general_dat.exists():
            huffman = TurbineHuffmanDecoder.from_client_general_dat(general_dat)
    handshake = None
    store_url = f"http://{cfg.bind_host}:{cfg.gls_http_port}/store/"
    if not args.passive:
        handshake = TurbineHandshakeHandler(
            server_id=0x00F1,
            world_name=cfg.world_name,
            synack_trailer=trailer,
            login_profile=args.login_profile,
            huffman_decoder=huffman,
            zone_bind_host=cfg.bind_host,
            zone_udp_port=cfg.zone_udp_port,
            start_zone=args.start_zone,
            store_url=store_url,
            quiet=args.quiet,
            verbose=getattr(args, "verbose", False),
        )
        handshake.marker_writer = udp.write_marker
        udp.register_handler(handshake.handle_packet)
        udp.register_tick_handler(handshake.on_tick)
    web_router = OfflineWebRouter(
        db_path=cfg.resolve_path(cfg.database_path),
        world_name=cfg.world_name,
        session_provider=handshake.get_active_sessions_snapshot if handshake else None,
        teleport_handler=handshake.request_zone_teleport if handshake else None,
        store_grant_handler=handshake.grant_store_item if handshake else None,
        ddo_install_dir=install_dir,
        udp_handler=handshake,
    )
    gls = LocalGLSServer(cfg, quiet=args.quiet, web_router=web_router)
    gls.start(background=True)
    udp.start(background=True)

    mode_label = (
        "Passive Capture"
        if args.passive
        else f"Active Turbine v2 Handshake (profile={args.login_profile}, trailer={args.synack_trailer})"
    )
    huff_label = f"Loaded ({huffman.leaf_count} leaves from client_general.dat)" if huffman else "Not loaded"
    print("============================================================")
    print(f"  DDO Offline Local Server Running ({cfg.world_name})")
    print("============================================================")
    print(f"  Mode          : {mode_label}")
    print(f"  C->S Huffman  : {huff_label}")
    print(f"  Web Dashboard : http://{cfg.bind_host}:{gls.port}/ui")
    print(f"  Offline Store : http://{cfg.bind_host}:{gls.port}/store/")
    print(f"  GLS HTTP/SOAP : http://{cfg.bind_host}:{gls.port}")
    print(f"  Health Check  : http://{cfg.bind_host}:{gls.port}/health")
    print(f"  World UDP     : {cfg.bind_host}:{udp.world_port}")
    print(f"  Zone UDP      : {cfg.bind_host}:{udp.zone_port} (Start Zone: {args.start_zone})")
    print(f"  Chat UDP      : {cfg.bind_host}:{udp.chat_port}")
    print(f"  Capture Log   : {udp.capture_file}")
    print(
        "  Console       : "
        + ("every packet (--verbose)" if getattr(args, "verbose", False) else "events only (add --verbose for packet dumps)")
    )
    from .ddo_world_flow import DEFAULT_DATA_DIR as _ddir

    if not (_ddir / "starter_weapons.json").exists():
        print("  Jeets weapons : crossbow only (run `python -m ddo_offline find-starter-weapons` once)")
    print("------------------------------------------------------------")
    print("  Press Ctrl+C to stop.")

    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\nShutting down local servers...")
    finally:
        udp.stop()
        gls.stop()
    return 0


def _cmd_launch(args: argparse.Namespace, cfg: OfflineConfig) -> int:
    try:
        cmd, proc = launch_offline_client(
            cfg,
            prefer_64bit=not args.x86,
            dry_run=args.dry_run,
        )
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print("Client command:")
    print("  " + " ".join(f'"{c}"' if " " in c else c for c in cmd))
    if proc is not None:
        print(f"Launched PID {proc.pid}. Watch the 'serve' console for incoming UDP packets.")
    return 0


def _cmd_update(args: argparse.Namespace, cfg: OfflineConfig) -> int:
    from .updater import check_for_updates, perform_update

    if args.check:
        res = check_for_updates(repo=args.repo, channel=args.channel)
        if not res.ok:
            print(f"Update check failed: {res.error}", file=sys.stderr)
            return 1
        print(f"Repository     : {res.repo} (channel={res.channel})")
        print(f"Installed      : v{res.local_version} ({res.local_commit[:7] or 'unknown'})")
        print(f"Latest on GitHub: v{res.remote_version} ({res.remote_commit[:7] or 'unknown'})")
        if res.remote_message:
            print(f"Latest commit  : {res.remote_message}")
        if res.update_available:
            print("Status         : UPDATE AVAILABLE! Run `python -m ddo_offline update` to install.")
        else:
            print("Status         : Up to date.")
        return 0

    res = perform_update(
        repo=args.repo,
        channel=args.channel,
        force=args.force,
        progress=print,
    )
    if not res.get("ok"):
        print(f"Update failed: {res.get('error')}", file=sys.stderr)
        return 1
    if res.get("message"):
        print(res["message"])
    elif res.get("updated"):
        print(
            f"DDO Offline updated to v{res.get('version')} "
            f"({str(res.get('commit_sha', ''))[:7]}) — {res.get('files_updated', 0)} file(s) updated."
        )
    # A fresh process runs the just-installed code (this one still has the previous version loaded).
    import subprocess

    subprocess.call([sys.executable, "-m", "ddo_offline", "rebuild-launcher"])
    return 0


def _cmd_rebuild_launcher(args: argparse.Namespace, cfg: OfflineConfig) -> int:
    from .launcher_build import APP_ROOT_DEFAULT, rebuild_launcher

    print(rebuild_launcher(APP_ROOT_DEFAULT, force=bool(getattr(args, "force", False))))
    return 0


# Older builds' string parser skipped ~98% of the 0x25 tables (all NPC/item/quest-name tables).
# A complete English import has ~400k strings; anything well below that gets re-imported once.
FULL_STRING_IMPORT_MIN = 300_000


def _refresh_strings_if_incomplete(cfg: OfflineConfig, install_dir: Optional[Path]) -> None:
    if install_dir is None:
        return
    dat_path = install_dir / "client_local_English.dat"
    if not dat_path.exists():
        return
    try:
        with OfflineRulesDB(cfg.resolve_path(cfg.database_path)) as db:
            if db.string_count() >= FULL_STRING_IMPORT_MIN:
                return
            print("[Server] Importing the full game string tables (one time, ~30 s) ...")
            batch: list[tuple[int, int, str]] = []
            total = 0
            for row in iter_localized_strings(dat_path):
                batch.append(row)
                if len(batch) >= 20000:
                    total += db.bulk_upsert_strings(batch)
                    batch.clear()
            if batch:
                total += db.bulk_upsert_strings(batch)
            print(f"[Server] {total:,} game strings imported (NPC, item and quest names)")
    except Exception as exc:  # never block play on this
        print(f"[Server] String import skipped: {exc}")


def _refresh_enums_if_missing(cfg: OfflineConfig, install_dir: Optional[Path]) -> None:
    """Import the client's enum tables once (account unlock names for billing roles and the PANEL)."""
    if install_dir is None:
        return
    dat_path = install_dir / "client_general.dat"
    if not dat_path.exists():
        return
    try:
        with OfflineRulesDB(cfg.resolve_path(cfg.database_path)) as db:
            if db.enum_count() > 0:
                return
            print("[Server] Importing the game's enum tables (one time) ...")
            batch: list[tuple[int, int, str]] = []
            total = 0
            for row in iter_enum_entries(dat_path):
                batch.append(row)
                if len(batch) >= 5000:
                    total += db.bulk_upsert_enums(batch)
                    batch.clear()
            if batch:
                total += db.bulk_upsert_enums(batch)
            print(f"[Server] {total:,} enum values imported (unlocks, races, classes)")
    except Exception as exc:  # never block play on this
        print(f"[Server] Enum import skipped: {exc}")


PLAY_LOG_DIR = Path(__file__).resolve().parent.parent / "logs"
_HIDDEN = False


def _pause_or_notify(message: str) -> None:
    """After a fatal error: wait for Enter in a console, or show a message box when running hidden."""
    if _HIDDEN:
        _message_box(message + f"\n\nDetails: {PLAY_LOG_DIR / 'play.log'}")
        return
    try:
        input("Press Enter to close...")
    except EOFError:
        pass


def _message_box(message: str, title: str = "DDO Offline") -> None:
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, message, title, 0x10)  # MB_ICONERROR
            return
        except Exception:
            pass
    print(message, file=sys.stderr)


def _run_hidden(fn: Callable[[], int]) -> int:
    """Run `fn` with stdout/stderr going to logs/play.log (previous run kept as play.prev.log)."""
    global _HIDDEN
    _HIDDEN = True
    PLAY_LOG_DIR.mkdir(parents=True, exist_ok=True)
    log = PLAY_LOG_DIR / "play.log"
    if log.exists():
        try:
            log.replace(PLAY_LOG_DIR / "play.prev.log")
        except OSError:
            pass
    old_out, old_err = sys.stdout, sys.stderr
    fh = open(log, "w", encoding="utf-8", buffering=1, errors="replace")
    sys.stdout = sys.stderr = fh
    try:
        return fn()
    except BaseException as exc:  # no console to show a traceback in
        import traceback

        traceback.print_exc()
        if not isinstance(exc, (KeyboardInterrupt, SystemExit)):
            _message_box(f"DDO Offline stopped because of an error:\n{type(exc).__name__}: {exc}\n\nDetails: {log}")
        return 1
    finally:
        try:
            fh.flush()
        finally:
            sys.stdout, sys.stderr = old_out, old_err
            fh.close()


def _cmd_account(args: argparse.Namespace, cfg: OfflineConfig) -> int:
    from . import coop

    if args.action == "status":
        def status():
            res = coop.account_status()
            res.setdefault("account", "")
            res["local_account"] = cfg.account_name
            return res

        print(coop.cli_json(status))
    elif args.action == "link":
        print(coop.cli_json(lambda: {"url": coop.account_link_url()}))
    elif args.action == "unlink":
        print(coop.cli_json(coop.account_unlink))
    else:
        print(coop.cli_json(lambda: coop.claim_account(args.name or cfg.account_name)))
    return 0


def _cmd_panel(args: argparse.Namespace, cfg: OfflineConfig) -> int:
    """Open the panel on the running game server, or start a panel-only server for it."""
    import urllib.request
    import webbrowser

    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{cfg.gls_http_port}/api/panel/ping", timeout=1.0) as resp:
            if resp.status == 200:
                if not args.no_browser:
                    webbrowser.open(f"http://127.0.0.1:{cfg.gls_http_port}/panel")
                return 0
    except Exception:
        pass
    from .panel import serve_panel

    _refresh_enums_if_missing(cfg, cfg.find_ddo_install())
    return serve_panel(cfg, port=args.port, open_browser=not args.no_browser)


def _cmd_coop(args: argparse.Namespace, cfg: OfflineConfig) -> int:
    from . import coop

    if args.action == "list":
        def listing():
            res = coop.coop_list()
            res["hosting_enabled"] = cfg.coop_host_enabled
            res["account"] = cfg.account_name
            return res

        print(coop.cli_json(listing))
    elif args.action == "add":
        print(coop.cli_json(lambda: coop.coop_add(args.name)))
    elif args.action == "remove":
        print(coop.cli_json(lambda: coop.coop_remove(args.name)))
    else:
        cfg.coop_host_enabled = args.action == "host-on"
        cfg.save()
        print(json.dumps({"ok": True, "hosting_enabled": cfg.coop_host_enabled}))
    return 0


def _cmd_join(args: argparse.Namespace, cfg: OfflineConfig) -> int:
    """Play on a friend's Co-Op host: bring your characters there, play, bring them home."""
    import dataclasses

    from . import coop

    db_path = cfg.resolve_path(cfg.database_path)
    print(f"[Co-Op] Joining {args.join}'s session...")
    try:
        joined = coop.join_session(args.join, cfg, db_path)
    except coop.CoopError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        _pause_or_notify(f"Couldn't join {args.join}: {exc}")
        return 1
    guest_cfg = dataclasses.replace(
        cfg,
        bind_host=str(joined["host"]),
        world_udp_port=int(joined.get("world_port") or cfg.world_udp_port),
        chat_udp_port=int(joined.get("chat_port") or cfg.chat_udp_port),
        subscription_name=str(joined["account"]),
    )
    print(f"[Co-Op] Your characters are on {args.join}'s server; launching DDO -> {joined['host']}")
    try:
        _cmd, proc = launch_offline_client(guest_cfg, prefer_64bit=not args.x86, dry_run=False)
        if proc is not None:
            proc.wait()
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        _pause_or_notify(f"Could not start the game: {exc}")
    except KeyboardInterrupt:
        pass
    finally:
        for attempt in range(3):
            try:
                n = coop.leave_session(joined, cfg, db_path)
                print(f"[Co-Op] Brought {n} character(s) home from {args.join}.")
                break
            except coop.CoopError as exc:
                print(f"[Co-Op] Couldn't bring your characters home yet ({exc}); retrying...", file=sys.stderr)
                time.sleep(3)
        else:
            _pause_or_notify(
                f"Your characters' progress from {args.join}'s session could not be brought home.\n"
                "Your characters from before the session are still here."
            )
    return 0


def _cmd_play(args: argparse.Namespace, cfg: OfflineConfig) -> int:
    """One-click player launcher: auto-update from GitHub -> start local server -> launch DDO."""
    import subprocess
    import urllib.request

    if getattr(args, "join", ""):
        return _cmd_join(args, cfg)

    if not args.no_update:
        from .updater import perform_update

        print("[Updater] Checking GitHub for updates...")
        try:
            upd = perform_update(channel=args.channel, progress=lambda m: print(f"[Updater] {m}"))
        except Exception as exc:  # never let a failed update stop the player from launching
            upd = {"ok": False, "updated": False, "error": f"{type(exc).__name__}: {exc}"}
        if upd.get("updated"):
            print("[Updater] Update installed! Restarting launcher with latest code...")
            relaunch_cmd = [sys.executable, "-m", "ddo_offline", "play", "--no-update", "--start-zone", args.start_zone]
            if args.x86:
                relaunch_cmd.append("--x86")
            if args.quiet:
                relaunch_cmd.append("--quiet")
            if getattr(args, "capture", False):
                relaunch_cmd.append("--capture")
            return subprocess.call(relaunch_cmd)
        elif upd.get("message"):
            print(f"[Updater] {upd['message']}")
        elif upd.get("error"):
            print(f"[Updater] Offline or check skipped ({upd['error']}); continuing with local build.")

    # Rebuild the launcher exe if its source changed. Done here (and not only in the updater) because
    # the update itself runs with the previous version's code, which may not know how to.
    from .launcher_build import APP_ROOT_DEFAULT, rebuild_launcher

    _lb = rebuild_launcher(APP_ROOT_DEFAULT)
    if "rebuilt" in _lb or "failed" in _lb:
        print(f"[Updater] {_lb}")

    from .zone_importer import seed_zone_catalog_if_empty

    seed_zone_catalog_if_empty(db_path=cfg.resolve_path(cfg.database_path))

    # Start local servers in background unless another DDO Offline instance is already healthy on this port
    health_url = f"http://{cfg.bind_host}:{cfg.gls_http_port}/health"
    server_already_up = False
    try:
        with urllib.request.urlopen(health_url, timeout=1.0) as resp:
            if resp.status == 200:
                health = json.loads(resp.read().decode("utf-8", errors="replace") or "{}")
                server_already_up = isinstance(health, dict) and "world_udp" in health
    except Exception:
        pass

    udp = None
    gls = None
    coop_host = None
    presence = None
    if not server_already_up:
        install_dir = cfg.find_ddo_install()
        huffman = None
        if install_dir is not None and (install_dir / "client_general.dat").exists():
            huffman = TurbineHuffmanDecoder.from_client_general_dat(install_dir / "client_general.dat")
        # Load the full DDO property schema now (from the DB, or once from client_gamelogic.dat) instead of
        # on the game thread the first time the player clicks Create.
        from .wire_properties import PropertySchemaCache

        PropertySchemaCache.configure(install_dir)
        from . import terrain as _terrain

        _terrain.configure(install_dir)
        from . import cellmesh as _cellmesh

        _cellmesh.configure(install_dir)
        from . import templates as _templates

        _templates.configure(install_dir)
        from . import areas as _areas

        _areas.configure(install_dir, cfg.resolve_path(cfg.database_path).parent)
        from . import npc_places as _npc_places

        _npc_places.configure(install_dir, cfg.resolve_path(cfg.database_path).parent)
        from . import npc_conversations as _npc_conv

        _npc_conv.configure(install_dir)
        n_props = len(PropertySchemaCache.get(cfg.resolve_path(cfg.database_path)))
        print(f"[Server] Property schema ready ({n_props:,} properties)")
        _refresh_strings_if_incomplete(cfg, install_dir)
        _refresh_enums_if_missing(cfg, install_dir)
        hosting = bool(getattr(args, "host", False))
        udp_cfg = cfg
        if hosting:
            import dataclasses

            # Guests reach the game ports from other PCs; the web dashboard/GLS stays on this PC only.
            udp_cfg = dataclasses.replace(cfg, bind_host="0.0.0.0")
        udp = LocalUDPServer(udp_cfg, quiet=args.quiet, verbose=False, capture=getattr(args, "capture", False))
        store_url = f"http://{cfg.bind_host}:{cfg.gls_http_port}/store/"
        handshake = TurbineHandshakeHandler(
            server_id=0x00F1,
            world_name=cfg.world_name,
            synack_trailer=NULL_SYNACK_TRAILER,
            login_profile="ddo",
            huffman_decoder=huffman,
            zone_bind_host=cfg.bind_host,
            zone_udp_port=cfg.zone_udp_port,
            start_zone=args.start_zone,
            store_url=store_url,
            quiet=args.quiet,
            verbose=False,
            local_account=cfg.subscription_name,
        )
        handshake.marker_writer = udp.write_marker
        if hosting:
            coop_host, presence = _start_coop_host(cfg, handshake)
        udp.register_handler(handshake.handle_packet)
        udp.register_tick_handler(handshake.on_tick)
        web_router = OfflineWebRouter(
            db_path=cfg.resolve_path(cfg.database_path),
            world_name=cfg.world_name,
            session_provider=handshake.get_active_sessions_snapshot,
            teleport_handler=handshake.request_zone_teleport,
            store_grant_handler=handshake.grant_store_item,
            ddo_install_dir=install_dir,
            panel_account=cfg.subscription_name,
            udp_handler=handshake,
        )
        gls = LocalGLSServer(cfg, quiet=args.quiet, web_router=web_router)
        try:
            gls.start(background=True)
            udp.start(background=True)
        except OSError as exc:
            msg = (
                f"Could not open the local server ports ({exc}). Another program (or another "
                f"DDO Offline window) is using them. Close it and try again."
            )
            print("Error: " + msg, file=sys.stderr)
            udp.stop()
            gls.stop()
            _pause_or_notify(msg)
            return 1
        print(f"[Server] Local server running on http://{cfg.bind_host}:{gls.port}/ui (Start Zone: {args.start_zone})")
    else:
        print(f"[Server] Reusing already-running DDO Offline server at {health_url}")

    try:
        cmd, proc = launch_offline_client(cfg, prefer_64bit=not args.x86, dry_run=False)
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        print("Check `ddo_install_dir` in config.json (e.g. C:\\Program Files (x86)\\StandingStoneGames\\Dungeons & Dragons Online).", file=sys.stderr)
        if udp:
            udp.stop()
        if gls:
            gls.stop()
        _pause_or_notify(f"Could not start the game: {exc}\n\nCheck ddo_install_dir in config.json.")
        return 1

    print(f"[Client] Launched DDO (PID {proc.pid if proc else '?'}) -> {cfg.world_name}")
    print("[Server] Close the game window (or press Ctrl+C here) when finished playing.")
    try:
        if proc is not None:
            proc.wait()
    except KeyboardInterrupt:
        print("\n[Server] Stopping DDO Offline...")
    finally:
        if coop_host is not None:
            coop_host.stop()
        if presence is not None:
            presence.stop()
        if udp is not None:
            udp.stop()
        if gls is not None:
            gls.stop()
    return 0


def _start_coop_host(cfg: OfflineConfig, handshake) -> tuple:
    """Open this PC to the players who added it: ticket-checked joins, presence, router ports."""
    import threading

    from . import coop

    host = coop.CoopHost(cfg, cfg.resolve_path(cfg.database_path), port=cfg.coop_http_port)
    try:
        host.start()
    except OSError as exc:
        print(f"[Co-Op] Couldn't open the Co-Op port {cfg.coop_http_port} ({exc}); playing without hosting.")
        return None, None
    handshake.coop_gate = host.is_allowed
    handshake.coop_lan_ip = coop.lan_ip()
    presence = coop.PresenceBeat(hosting=True, port=cfg.coop_http_port)
    presence.start()
    handshake.coop_public_ip = presence.public_ip
    print(f"[Co-Op] Hosting as {cfg.account_name} (LAN {handshake.coop_lan_ip or '?'}, internet {presence.public_ip or '?'})")

    def map_ports():
        ports = [("UDP", cfg.world_udp_port), ("UDP", cfg.zone_udp_port), ("UDP", cfg.chat_udp_port), ("TCP", cfg.coop_http_port)]
        done = coop.upnp_map_ports(ports)
        if done:
            print(f"[Co-Op] Router forwarded {', '.join(done)} (UPnP)")
        else:
            print("[Co-Op] The router didn't accept UPnP; guests outside your network need these ports forwarded: "
                  + ", ".join(f"{p} {n}" for p, n in ports))

    threading.Thread(target=map_ports, name="ddo-coop-upnp", daemon=True).start()
    return host, presence


def _cmd_dat(args: argparse.Namespace, cfg: OfflineConfig) -> int:
    dat_path = Path(args.file)
    if not dat_path.exists():
        print(f"Error: file not found: {dat_path}", file=sys.stderr)
        return 1

    with TurbineDatArchive(dat_path) as archive:
        if args.dat_action == "inspect":
            assert archive.superblock is not None
            print(json.dumps(archive.superblock.summary(), indent=2))
            print("\nSuperBlock Hexdump (0x100..0x190):")
            print(archive.read_header_hexdump(0x100, 0x90))
            return 0

        if args.dat_action == "list":
            count = 0
            for entry in archive.iter_entries(limit=args.limit):
                print(
                    f"{entry.did_hex}  offset=0x{entry.offset:08X}  "
                    f"size={entry.size:<8d}  flags=0x{entry.flags:08X}"
                )
                count += 1
            print(f"\nListed {count} entries.")
            return 0

        if args.dat_action == "extract":
            target_did = int(args.did, 16) if args.did.lower().startswith("0x") else int(args.did)
            entry = archive.find_entry(target_did)
            if entry is None:
                print(f"DID 0x{target_did:08X} not found in {dat_path.name}", file=sys.stderr)
                return 1
            payload = archive.read_entry_data(entry, decompress=not args.raw)
            if args.out:
                out_path = Path(args.out)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_bytes(payload)
                print(f"Wrote {len(payload)} bytes to {out_path}")
            else:
                print(f"Found {entry.did_hex}: {len(payload)} bytes")
            if args.strings:
                strings = extract_printable_strings(payload)
                print(f"Printable strings ({len(strings)} found):")
                for s in strings[:100]:
                    print(f"  {s}")
            return 0

        if args.dat_action == "import-properties":
            defs = load_ddo_property_definitions(dat_path)
            db_path = cfg.resolve_path(cfg.database_path)
            with OfflineRulesDB(db_path) as db:
                count = db.bulk_upsert_property_definitions(defs)
            typed = sum(1 for d in defs.values() if d.data_type != 0)
            print(
                f"Imported {count} DDO engine properties ({typed} with full type/enum metadata) "
                f"from {dat_path.name} into {db_path}"
            )
            return 0

        if args.dat_action == "import-strings":
            db_path = cfg.resolve_path(cfg.database_path)
            batch: list[tuple[int, int, str]] = []
            total = 0
            with OfflineRulesDB(db_path) as db:
                for row in iter_localized_strings(dat_path, limit_tables=args.limit_tables):
                    batch.append(row)
                    if len(batch) >= 5000:
                        total += db.bulk_upsert_strings(batch)
                        batch.clear()
                if batch:
                    total += db.bulk_upsert_strings(batch)
            print(f"Imported {total} localized strings from {dat_path.name} into {db_path}")
            return 0

        if args.dat_action == "import-enums":
            db_path = cfg.resolve_path(cfg.database_path)
            batch_e: list[tuple[int, int, str]] = []
            total_e = 0
            with OfflineRulesDB(db_path) as db:
                for row in iter_enum_entries(dat_path):
                    batch_e.append(row)
                    if len(batch_e) >= 5000:
                        total_e += db.bulk_upsert_enums(batch_e)
                        batch_e.clear()
                if batch_e:
                    total_e += db.bulk_upsert_enums(batch_e)
            print(f"Imported {total_e} DDO enum values from {dat_path.name} into {db_path}")
            return 0

        if args.dat_action == "weenie":
            did = int(args.did, 0)
            db_path = cfg.resolve_path(cfg.database_path)
            with OfflineRulesDB(db_path) as db:
                prop_defs = {
                    r["prop_id"]: PropertyDefinition(
                        prop_id=r["prop_id"],
                        name=r["name"],
                        data_type=r["data_type"],
                        group_id=r["group_id"],
                        usage_scope=r["usage_scope"],
                        enum_did=r["enum_did"],
                        flags=r["flags"],
                    )
                    for r in db.conn.execute("SELECT * FROM ddo_properties").fetchall()
                }
                str_map = {
                    (r["table_did"], r["token_id"]): r["text"]
                    for r in db.conn.execute("SELECT table_did, token_id, text FROM localized_strings").fetchall()
                }
            res = load_weenie_from_dat(dat_path, did, prop_defs, str_map)
            print(json.dumps(res, indent=2, ensure_ascii=False))
            return 0

        if args.dat_action == "index":
            db_path = cfg.resolve_path(cfg.database_path)
            with OfflineRulesDB(db_path) as db:
                indexed = 0
                for entry in archive.iter_entries(limit=args.limit):
                    sample = ""
                    if args.with_strings and entry.size <= 65536:
                        try:
                            data = archive.read_entry_data(entry)
                            strs = extract_printable_strings(data, min_len=4)
                            sample = " | ".join(strs[:5])[:250]
                        except Exception:
                            sample = ""
                    db.upsert_dat_entry(
                        archive_name=dat_path.name,
                        did=entry.did,
                        offset=entry.offset,
                        size=entry.size,
                        flags=entry.flags,
                        sample_text=sample,
                    )
                    indexed += 1
                db.commit()
            print(f"Indexed {indexed} entries from {dat_path.name} into {db_path}")
            return 0

    return 1


def _cmd_import_builder(args: argparse.Namespace, cfg: OfflineConfig) -> int:
    db_path = cfg.resolve_path(cfg.database_path)
    with OfflineRulesDB(db_path) as db:
        report = import_ddobuilder_directory(args.source_dir, db)
    print(
        json.dumps(
            {
                "database": str(db_path),
                "files_scanned": report.files_scanned,
                "files_failed": report.files_failed,
                "entities_imported": report.entities_imported,
                "by_category": report.by_category,
                "errors": report.errors[:10],
            },
            indent=2,
        )
    )
    return 0


def _cmd_inspect_capture(args: argparse.Namespace) -> int:
    cap_path = Path(args.file)
    if not cap_path.exists():
        print(f"Error: capture file not found: {cap_path}", file=sys.stderr)
        return 1
    seen: set[tuple[str, str]] = set()
    total = 0
    for line in cap_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        total += 1
        key = (row.get("channel", ""), row.get("raw_hex", ""))
        if args.unique and key in seen:
            continue
        seen.add(key)
        raw = bytes.fromhex(row["raw_hex"])
        rec = inspect_turbine_datagram(
            raw,
            channel=row.get("channel", "unknown"),
            remote_addr=(row.get("remote_ip", ""), int(row.get("remote_port", 0))),
            direction=row.get("direction", "C->S"),
        )
        print(
            json.dumps(
                {
                    "channel": rec.channel,
                    "direction": rec.direction,
                    "length": rec.length,
                    "flags": rec.flags,
                    "payload_length": rec.payload_length,
                    "client_cookie": rec.client_cookie,
                    "server_cookie": rec.server_cookie,
                    "connect_request": rec.connect_request,
                },
                indent=2,
            )
        )
    print(f"\nTotal packets in capture: {total} ({len(seen)} unique).")
    return 0


def _cmd_analyze_pcap(args: argparse.Namespace, cfg: OfflineConfig) -> int:
    cap_path = Path(args.file)
    if not cap_path.exists():
        print(f"Error: capture file not found: {cap_path}", file=sys.stderr)
        return 1
    general_dat = None
    install_dir = cfg.find_ddo_install()
    if install_dir is not None and (install_dir / "client_general.dat").exists():
        general_dat = install_dir / "client_general.dat"
    db_path = cfg.resolve_path(cfg.database_path)
    report = analyze_capture(
        capture_path=cap_path,
        general_dat_path=general_dat,
        db_path=db_path if db_path.exists() else None,
        port_filter=args.port,
        include_packets=args.all_packets or bool(args.out),
    )
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"Wrote full analysis report to {out_path}")

    summary = {k: v for k, v in report.items() if k != "packets"}
    print(json.dumps(summary, indent=2))
    return 0


def _cmd_db(args: argparse.Namespace, cfg: OfflineConfig) -> int:
    db_path = cfg.resolve_path(cfg.database_path)
    with OfflineRulesDB(db_path) as db:
        if args.db_action == "stats":
            print(
                json.dumps(
                    {
                        "database": str(db_path),
                        "entities": db.category_counts(),
                        "dat_archives": db.dat_counts(),
                        "ddo_properties": db.property_count(),
                        "ddo_enums": db.enum_count(),
                        "localized_strings": db.string_count(),
                        "characters": len(db.list_characters()),
                    },
                    indent=2,
                )
            )
            return 0
        if args.db_action == "props":
            matches = db.search_properties(args.query, limit=args.limit)
            for row in matches:
                tname = row.get("type_name") or f"Type{row.get('data_type', 0)}"
                enum_s = f" enum=0x{row['enum_did']:08X}" if row.get("enum_did") else ""
                print(f"0x{row['prop_id']:08X}  {tname:11s}  {row['name']}{enum_s}")
            print(f"\n{len(matches)} property match(es).")
            return 0
        if args.db_action == "strings":
            matches = db.search_strings(args.query, limit=args.limit)
            for row in matches:
                txt = row["text"].replace("\n", "\\n")
                print(f"[0x{row['table_did']:08X}:0x{row['token_id']:08X}] {txt[:140]}")
            print(f"\n{len(matches)} localized string match(es).")
            return 0
        if args.db_action == "enums":
            matches = db.search_enums(args.query, limit=args.limit)
            for row in matches:
                print(f"[0x{row['enum_did']:08X}] {row['value_id']:10d}  {row['name']}")
            print(f"\n{len(matches)} enum match(es).")
            return 0
        if args.db_action == "search":
            matches = db.search_entities(args.query, category=args.category, limit=args.limit)
            for row in matches:
                did_str = f" [DID 0x{row['dat_did']:08X}]" if row["dat_did"] else ""
                print(f"[{row['category']}] {row['name']}{did_str} ({row['source_file']})")
                if row["description"]:
                    print(f"    {row['description'][:120]}")
            print(f"\n{len(matches)} match(es).")
            return 0
    return 1


def build_parser() -> argparse.ArgumentParser:
    from .research import add_parser as add_research_parser
    parser = argparse.ArgumentParser(
        prog="ddo_offline",
        description="Dungeons & Dragons Online — Offline Server Foundation & Turbine Toolkit",
    )
    parser.add_argument("--config", type=str, default=None, help="Path to config.json")
    sub = parser.add_subparsers(dest="command", required=True)

    # config
    p_cfg = sub.add_parser("config", help="Show or update local configuration")
    cfg_sub = p_cfg.add_subparsers(dest="action", required=True)
    cfg_sub.add_parser("show", help="Display active config and auto-detected DDO install path")
    p_set = cfg_sub.add_parser("set-ddo", help="Set the DDO installation directory")
    p_set.add_argument("path", help="Full path to your Dungeons & Dragons Online install folder")

    # serve
    p_srv = sub.add_parser("serve", help="Start local GLS HTTP/SOAP + UDP World/Chat servers")
    p_srv.add_argument("--quiet", action="store_true", help="Suppress all packet/event logs")
    p_srv.add_argument(
        "--verbose",
        action="store_true",
        help="Print every packet with hex dumps (slow; only for protocol debugging)",
    )
    p_srv.add_argument("--passive", action="store_true", help="Capture only; do not send SYNACK replies")
    p_srv.add_argument(
        "--synack-trailer",
        default="zeros",
        help="SYNACK 16-byte GUID trailer: zeros (default, disables compression), none (28B), didver, lotro, or 32 hex chars",
    )
    p_srv.add_argument(
        "--login-profile",
        default="ddo",
        choices=("ddo", "probe-6d", "probe-blobseq", "lotro-raw"),
        help="Clean-room post-ACK login packet profile (default: ddo with 01 00 00 06 ServerTime)",
    )
    p_srv.add_argument(
        "--start-zone",
        default="the_grotto",
        help="Starting zone slug when clicking Enter World (default: the_grotto; see `python -m ddo_offline zones`)",
    )

    # launch
    p_launch = sub.add_parser("launch", help="Launch installed dndclient pointed at 127.0.0.1")
    p_launch.add_argument("--dry-run", action="store_true", help="Print command without launching")
    p_launch.add_argument("--x86", action="store_true", help="Prefer 32-bit dndclient.exe")

    # play (one-click auto-update + local server + launch client)
    p_play = sub.add_parser("play", help="Auto-update from GitHub, start local server, and launch DDO")
    p_play.add_argument("--no-update", action="store_true", help="Skip automatic GitHub update check")
    p_play.add_argument("--channel", default="main", choices=("main", "release"), help="Update channel (default: main)")
    p_play.add_argument("--start-zone", default="the_grotto", help="Starting zone slug (default: the_grotto)")
    p_play.add_argument("--x86", action="store_true", help="Prefer 32-bit dndclient.exe")
    p_play.add_argument("--quiet", action="store_true", help="Suppress server event logs")
    p_play.add_argument("--capture", action="store_true", help="Log every packet to captures/ (for bug reports)")
    p_play.add_argument(
        "--hidden",
        action="store_true",
        help="No console: write output to logs/play.log and show errors as message boxes (used by the launcher)",
    )
    p_play.add_argument("--host", action="store_true", help="Host a Co-Op session: players you added can join your world")
    p_play.add_argument("--join", default="", metavar="ACCOUNT", help="Join the Co-Op session hosted by ACCOUNT instead of playing locally")

    # account (Discord link + Co-Op account name; JSON output for the launcher)
    p_acct = sub.add_parser("account", help="Discord account link and Co-Op account name (JSON output)")
    p_acct.add_argument("action", choices=("status", "link", "unlink", "claim"))
    p_acct.add_argument("name", nargs="?", default="", help="Account name for `claim`")

    # panel (server settings & character editor in the browser)
    p_panel = sub.add_parser("panel", help="Open the PANEL (server settings & character editor) in your browser")
    p_panel.add_argument("--port", type=int, default=8081, help="Port for the panel when the game isn't running")
    p_panel.add_argument("--no-browser", action="store_true", help="Don't open a browser")

    # coop (friends list; JSON output for the launcher)
    p_coop = sub.add_parser("coop", help="Co-Op player list (JSON output)")
    p_coop.add_argument("action", choices=("list", "add", "remove", "host-on", "host-off"))
    p_coop.add_argument("name", nargs="?", default="", help="Account name for add/remove")

    # update
    add_research_parser(sub)
    p_capt = sub.add_parser("capture", help="Record a play session, decode it, scrub personal data and upload it for review")
    p_capt.add_argument("--offline", action="store_true", help="Record a session on the DDO Offline server")
    p_capt.add_argument("--live", action="store_true", help="Record the official live game (Windows pktmon; needs admin)")
    p_capt.add_argument("--decode", default=None, help="Decode (and upload) an existing .pcapng / .jsonl capture")
    p_capt.add_argument("--upload", default=None, help="Upload an already-decoded session folder")
    p_capt.add_argument("--label", default="", help="Short name for the session")
    p_capt.add_argument("--description", default="", help="What you're testing / what went wrong")
    p_capt.add_argument("--start-zone", default="the_grotto", help="Start zone for --offline (default: the_grotto)")
    p_capt.add_argument("--no-upload", action="store_true", help="Only decode and save locally")
    p_capt.add_argument("--auto-upload", action="store_true", help="Automatically upload without interactive confirmation")
    p_capt.add_argument("--task", default="", help="Capture task ID from data/capture_tasks.json")
    p_capt.add_argument("--task-category", default="", help="Capture task category label")
    p_capt.add_argument("--markers-file", default=None, help="JSON file of [{t, text}] timestamped markers")
    p_capt.add_argument("--repo", default="ddo-captures", help="Private repo name or owner/repo to upload to (default: ddo-captures)")
    p_capt.add_argument("--checklist", action="store_true", help="Show which zones/quests still need recording")
    p_capt.add_argument("--pause", action="store_true", help=argparse.SUPPRESS)

    p_rl = sub.add_parser("rebuild-launcher", help="Rebuild DDO-Offline-Launcher.exe from installer/LauncherApp.cs")
    p_rl.add_argument("--force", action="store_true", help="Rebuild even if the source didn't change")

    p_upd = sub.add_parser("update", help="Check for and install updates from GitHub")
    p_upd.add_argument("--check", action="store_true", help="Only check for updates without installing")
    p_upd.add_argument("--force", action="store_true", help="Force re-install even if already up to date or in a git repo")
    p_upd.add_argument("--channel", default=None, choices=("main", "release"), help="Update channel (main or release)")
    p_upd.add_argument("--repo", default=None, help="Override GitHub repository (owner/name)")

    # dat
    p_dat = sub.add_parser("dat", help="Inspect, list, extract, or index Turbine .dat archives")
    dat_sub = p_dat.add_subparsers(dest="dat_action", required=True)

    p_ins = dat_sub.add_parser("inspect", help="Show SuperBlock metadata and header hexdump")
    p_ins.add_argument("file", help="Path to a Turbine .dat / .datx file")

    p_lst = dat_sub.add_parser("list", help="List Data IDs (DIDs) in a .dat archive")
    p_lst.add_argument("file", help="Path to a Turbine .dat / .datx file")
    p_lst.add_argument("--limit", type=int, default=50, help="Maximum entries to display")

    p_ext = dat_sub.add_parser("extract", help="Extract a single Data ID from a .dat archive")
    p_ext.add_argument("file", help="Path to a Turbine .dat / .datx file")
    p_ext.add_argument("did", help="Data ID in hex (e.g. 0x0A000001) or decimal")
    p_ext.add_argument("--out", help="Output file path")
    p_ext.add_argument("--raw", action="store_true", help="Skip automatic zlib decompression")
    p_ext.add_argument("--strings", action="store_true", help="Print extracted printable strings")

    p_idx = dat_sub.add_parser("index", help="Index .dat DIDs into the local SQLite database")
    p_idx.add_argument("file", help="Path to a Turbine .dat / .datx file")
    p_idx.add_argument("--limit", type=int, default=5000, help="Maximum entries to index")
    p_idx.add_argument("--with-strings", action="store_true", help="Also scan small entries for sample text")

    p_props = dat_sub.add_parser("import-properties", help="Import all DDO engine properties from DID 0x34000000")
    p_props.add_argument("file", help="Path to client_gamelogic.dat")

    p_strs = dat_sub.add_parser("import-strings", help="Import localized UTF-16 strings from client_local_*.dat")
    p_strs.add_argument("file", help="Path to client_local_English.dat")
    p_strs.add_argument("--limit-tables", type=int, default=None, help="Optional cap on number of 0x25xxxxxx tables")

    p_enums = dat_sub.add_parser("import-enums", help="Import all 0x23xxxxxx EnumMapper tables from client_general.dat")
    p_enums.add_argument("file", help="Path to client_general.dat")

    p_weenie = dat_sub.add_parser("weenie", help="Decode a 0x79xxxxxx PropertyCollection game object from client_gamelogic.dat")
    p_weenie.add_argument("file", help="Path to client_gamelogic.dat")
    p_weenie.add_argument("did", help="0x79xxxxxx Data ID in hex (e.g. 0x79000010)")

    # import-builder
    p_imp = sub.add_parser("import-builder", help="Import Maetrim/DDOBuilderV2 XML DataFiles into SQLite")
    p_imp.add_argument("source_dir", help="Path to DDOBuilderV2's DataFiles directory")

    # inspect-capture
    p_cap = sub.add_parser("inspect-capture", help="Dissect a captured UDP JSONL session file")
    p_cap.add_argument("file", help="Path to captures/ddo_udp_*.jsonl")
    p_cap.add_argument("--all", dest="unique", action="store_false", help="Show duplicate retries too")

    # analyze-pcap
    p_pcap = sub.add_parser(
        "analyze-pcap",
        help="Offline Turbine v2 .pcap / .pcapng / .jsonl dissector (dual Huffman + ISAAC + opcodes + DDO properties)",
    )
    p_pcap.add_argument("file", help="Path to a .pcap, .pcapng, or .jsonl capture file")
    p_pcap.add_argument("--port", type=int, default=None, help="Optional UDP port filter (default: 9000-9100 & 2900-2910)")
    p_pcap.add_argument("--out", default=None, help="Write full JSON report (including all decoded packets) to file")
    p_pcap.add_argument("--all-packets", action="store_true", help="Include every packet in report")

    # import-zone (OpenOrbits-style zone & NPC spawn sniffer importer)
    p_iz = sub.add_parser(
        "import-zone",
        help="Import all zones, NPCs, monsters, objects & playable load streams from a .pcapng capture",
    )
    p_iz.add_argument("file", help="Path to a Wireshark .pcapng or .pcap capture file")
    p_iz.add_argument("--max-packets", type=int, default=360, help="Max load-stream packets per zone (default: 360)")

    # zones
    sub.add_parser("zones", help="List all imported offline zones and their NPC/spawn counts")
    p_fsw = sub.add_parser(
        "find-starter-weapons",
        help="Look up Jeets' starter weapon item IDs in client_gamelogic.dat (one-time setup)",
    )
    p_fsw.add_argument("--file", default=None, help="Path to client_gamelogic.dat (default: your DDO install)")
    p_fsw.add_argument(
        "--full-scan",
        action="store_true",
        help="Scan every item for weapons named from the same string table as the captured crossbow",
    )
    p_fsw.add_argument(
        "--dump",
        nargs=2,
        metavar=("FIRST_ID", "LAST_ID"),
        type=lambda v: int(v, 0),
        default=None,
        help="Just list item names for an ID range (e.g. --dump 0x70014A90 0x70014AD0) and exit",
    )
    p_fsw.add_argument(
        "--window",
        type=lambda v: int(v, 0),
        default=0x2000,
        help="How many IDs either side of the captured crossbow/bolts to search (default 0x2000)",
    )

    # db
    p_db = sub.add_parser("db", help="Inspect or search the local offline SQLite database")
    db_sub = p_db.add_subparsers(dest="db_action", required=True)
    db_sub.add_parser("stats", help="Show row counts across tables")
    p_search = db_sub.add_parser("search", help="Search imported feats, spells, items, etc.")
    p_search.add_argument("query", help="Search text")
    p_search.add_argument("--category", default=None, help="Filter by category (feat, spell, item, ...)")
    p_search.add_argument("--limit", type=int, default=25, help="Max results")

    p_dbprops = db_sub.add_parser("props", help="Search imported DDO binary property IDs (DID 0x34000000)")
    p_dbprops.add_argument("query", help="Property name substring or hex ID (e.g. Account_, CharSelect, 0x100041BB)")
    p_dbprops.add_argument("--limit", type=int, default=50, help="Max results")

    p_dbstrs = db_sub.add_parser("strings", help="Search imported localized DDO strings (client_local_English.dat)")
    p_dbstrs.add_argument("query", help="Substring to search")
    p_dbstrs.add_argument("--limit", type=int, default=30, help="Max results")

    p_dbenums = db_sub.add_parser("enums", help="Search imported DDO EnumMapper values (client_general.dat)")
    p_dbenums.add_argument("query", help="Name substring or hex enum DID (e.g. Longsword, 0x230001A6)")
    p_dbenums.add_argument("--limit", type=int, default=40, help="Max results")

    return parser


def _cmd_find_starter_weapons(args: argparse.Namespace, cfg: OfflineConfig) -> int:
    from .ddo_world_flow import DEFAULT_DATA_DIR
    from .starter_weapons import find_starter_weapons, save_starter_weapons

    if args.file:
        dat_path = Path(args.file)
    else:
        install = cfg.find_ddo_install()
        dat_path = (install / "client_gamelogic.dat") if install else Path("client_gamelogic.dat")
    if not dat_path.exists():
        print(f"client_gamelogic.dat not found at {dat_path}. Pass --file <path>.")
        return 1
    db_path = cfg.resolve_path(cfg.database_path)
    with OfflineRulesDB(db_path) as db:
        prop_defs = {
            r["prop_id"]: PropertyDefinition(
                prop_id=r["prop_id"],
                name=r["name"],
                data_type=r["data_type"],
                group_id=r["group_id"],
                usage_scope=r["usage_scope"],
                enum_did=r["enum_did"],
                flags=r["flags"],
            )
            for r in db.conn.execute("SELECT * FROM ddo_properties").fetchall()
        }
        str_map = {
            (r["table_did"], r["token_id"]): r["text"]
            for r in db.conn.execute("SELECT table_did, token_id, text FROM localized_strings").fetchall()
        }
    local_dat = dat_path.parent / "client_local_English.dat"
    if args.dump:
        from .starter_weapons import dump_item_names

        first, last = args.dump
        for ent, names in dump_item_names(
            dat_path, prop_defs, str_map, first, last, local_dat=local_dat if local_dat.exists() else None
        ):
            print(f"  0x{ent:08X}  {names[0]}")
        return 0
    if args.full_scan:
        from .starter_weapons import full_scan_starter_weapons

        print(f"Full scan of {dat_path} (several minutes) ...")
        res = full_scan_starter_weapons(
            dat_path, prop_defs, str_map, local_dat=local_dat if local_dat.exists() else None, progress=print
        )
        print(res["message"])
        for menu, items in (res.get("candidates") or {}).items():
            print(f"  {menu}: {', '.join(items) if items else '(none)'}")
        if res["ok"] and any(v.get("did") for k, v in res["weapons"].items() if k != "Light Crossbow and Bolts"):
            out = save_starter_weapons(res, DEFAULT_DATA_DIR)
            print(f"Saved {out}. Restart `serve` for Jeets to use it.")
        else:
            print("Nothing new saved (no single clear match per weapon).")
        return 0 if res["ok"] else 1
    print(f"Reading {dat_path} (this can take a minute) ...")
    result = find_starter_weapons(
        dat_path,
        prop_defs,
        str_map,
        window=args.window,
        progress=print,
        local_dat=local_dat if local_dat.exists() else None,
    )
    print(result["message"])
    for name, info in result["weapons"].items():
        print(f"  {name:<26} weapon={info.get('did')}  ammo={info.get('ammo_did')}  ({info.get('name')})")
    if result.get("near_misses"):
        print("Similar items that were NOT used (different name prefix):")
        for name, items in result["near_misses"].items():
            print(f"  {name}: {', '.join(items)}")
    if not result["ok"]:
        return 1
    out = save_starter_weapons(result, DEFAULT_DATA_DIR)
    print(f"Saved {out}. Restart `serve` for Jeets to use it.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cfg = OfflineConfig.load(Path(args.config) if args.config else None)

    if args.command == "config":
        return _cmd_config(args, cfg)
    if args.command == "serve":
        return _cmd_serve(args, cfg)
    if args.command == "launch":
        return _cmd_launch(args, cfg)
    if args.command == "play":
        if getattr(args, "hidden", False):
            return _run_hidden(lambda: _cmd_play(args, cfg))
        return _cmd_play(args, cfg)
    if args.command == "account":
        return _cmd_account(args, cfg)
    if args.command == "coop":
        return _cmd_coop(args, cfg)
    if args.command == "panel":
        return _cmd_panel(args, cfg)
    if args.command == "capture":
        from .capture_tool import main as capture_main

        return capture_main(args, cfg)
    if args.command == "research":
        from .research import main as research_main

        return research_main(args)
    if args.command == "rebuild-launcher":
        return _cmd_rebuild_launcher(args, cfg)
    if args.command == "update":
        return _cmd_update(args, cfg)
    if args.command == "dat":
        return _cmd_dat(args, cfg)
    if args.command == "import-builder":
        return _cmd_import_builder(args, cfg)
    if args.command == "inspect-capture":
        return _cmd_inspect_capture(args)
    if args.command == "analyze-pcap":
        return _cmd_analyze_pcap(args, cfg)
    if args.command == "import-zone":
        from .zone_importer import import_zones_from_pcap

        install = cfg.find_ddo_install()
        if install is None:
            print("Error: DDO installation not found. Run `config set-ddo <path>` first.", file=sys.stderr)
            return 1
        pcap_p = Path(args.file)
        if not pcap_p.exists():
            print(f"Error: capture file not found: {pcap_p}", file=sys.stderr)
            return 1
        zones = import_zones_from_pcap(
            pcap_p,
            ddo_install_dir=install,
            db_path=cfg.resolve_path(cfg.database_path),
            max_packets_per_zone=args.max_packets,
        )
        print(f"Imported {len(zones)} zone(s) from {pcap_p.name}:")
        for z in zones:
            print(
                f"  - {z.name:30s} slug={z.slug:26s} pkts={z.packet_count:3d} "
                f"spawns={z.spawn_count:4d} pos=({z.spawn_x:.1f}, {z.spawn_y:.1f}, {z.spawn_z:.1f})"
            )
        return 0
    if args.command == "find-starter-weapons":
        return _cmd_find_starter_weapons(args, cfg)
    if args.command == "zones":
        from .zone_importer import list_imported_zones

        zones = list_imported_zones(db_path=cfg.resolve_path(cfg.database_path))
        if not zones:
            print("No zones imported yet. Run: python -m ddo_offline import-zone <capture.pcapng>")
            return 0
        print(f"Imported Offline Zones ({len(zones)}):")
        for z in zones:
            print(
                f"  - {z.name:30s} slug={z.slug:26s} pkts={z.packet_count:3d} "
                f"spawns={z.spawn_count:4d}"
            )
        return 0
    if args.command == "db":
        return _cmd_db(args, cfg)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

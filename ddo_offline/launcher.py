"""Direct offline launcher for dndclient64.exe / dndclient.exe.

Constructs the standard Turbine command-line arguments pointing the client at
the local offline server on 127.0.0.1 instead of Standing Stone Games' servers.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Optional

from .config import OfflineConfig
from .gls_server import generate_offline_ticket


def build_client_command(
    client_exe: Path,
    config: OfflineConfig,
    ticket: Optional[str] = None,
) -> list[str]:
    """Build the command-line argv list for dndclient64.exe / dndclient.exe."""
    gls_ticket = ticket or generate_offline_ticket(config.account_name)
    login_host = f"{config.bind_host}:{config.world_udp_port}"
    chat_host = f"{config.bind_host}:{config.chat_udp_port}"
    return [
        str(client_exe),
        "-a",
        config.subscription_name,
        "-h",
        login_host,
        "--glsticketdirect",
        gls_ticket,
        "--chatserver",
        chat_host,
        "--rodat",
        "on",
        "--language",
        config.language,
        "--gametype",
        "DDO",
        *config.client_extra_args.split(),
    ]


def launch_offline_client(
    config: OfflineConfig,
    prefer_64bit: bool = True,
    dry_run: bool = False,
    ticket: Optional[str] = None,
) -> tuple[list[str], Optional[subprocess.Popen]]:
    """Locate the installed DDO client and launch it pointed at 127.0.0.1."""
    client_exe = config.find_client_executable(prefer_64bit=prefer_64bit)
    if client_exe is None:
        raise FileNotFoundError(
            "Could not find dndclient64.exe or dndclient.exe. "
            "Set 'ddo_install_dir' in config.json to your Dungeons & Dragons Online folder."
        )

    cmd = build_client_command(client_exe, config, ticket=ticket)
    if dry_run:
        return cmd, None

    # Launch with cwd set to the root DDO install folder so client_*.dat files resolve cleanly
    install_dir = config.find_ddo_install() or client_exe.parent
    proc = subprocess.Popen(cmd, cwd=str(install_dir))
    return cmd, proc

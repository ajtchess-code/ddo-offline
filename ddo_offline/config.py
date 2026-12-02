"""Configuration management and Windows DDO installation discovery."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.json"


def default_db_path() -> Path:
    """Player save database. `DDO_OFFLINE_DB_PATH` overrides it (the test suite uses this so
    running tests never writes into a real install's `data/ddo_offline.db`)."""
    override = os.environ.get("DDO_OFFLINE_DB_PATH", "").strip()
    if override:
        return Path(override)
    return Path(__file__).resolve().parent.parent / "data" / "ddo_offline.db"

COMMON_DDO_PATHS = [
    Path(r"C:\Program Files (x86)\StandingStoneGames\Dungeons & Dragons Online"),
    Path(r"C:\Program Files\StandingStoneGames\Dungeons & Dragons Online"),
    Path(r"C:\Program Files (x86)\Steam\steamapps\common\Dungeons & Dragons Online"),
    Path(r"C:\Program Files\Steam\steamapps\common\Dungeons & Dragons Online"),
    Path(r"C:\Program Files (x86)\Turbine\DDO Unlimited"),
    Path(r"C:\Games\Dungeons & Dragons Online"),
    Path(r"D:\SteamLibrary\steamapps\common\Dungeons & Dragons Online"),
    Path(r"D:\Games\Dungeons & Dragons Online"),
]


@dataclass
class OfflineConfig:
    ddo_install_dir: str = ""
    ddobuilder_data_dir: str = ""
    world_name: str = "Offline Eberron"
    account_name: str = "offline_hero"
    subscription_name: str = "DDO_OFFLINE_SUB"
    language: str = "EN"
    bind_host: str = "127.0.0.1"
    gls_http_port: int = 8080
    world_udp_port: int = 9000
    zone_udp_port: int = 9001
    chat_udp_port: int = 2900
    database_path: str = "data/ddo_offline.db"
    capture_dir: str = "captures"
    community_url: str = "https://github.com/ajtchess-code/ddo-offline"
    support_url: str = "https://github.com/ajtchess-code/ddo-offline/issues"

    @classmethod
    def load(cls, path: Optional[Path] = None) -> "OfflineConfig":
        cfg_path = Path(path) if path else DEFAULT_CONFIG_PATH
        if not cfg_path.exists():
            return cls()
        raw = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
        valid_fields = {f for f in cls.__dataclass_fields__}
        filtered = {k: v for k, v in raw.items() if k in valid_fields}
        return cls(**filtered)

    def save(self, path: Optional[Path] = None) -> Path:
        cfg_path = Path(path) if path else DEFAULT_CONFIG_PATH
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(json.dumps(asdict(self), indent=2) + "\n", encoding="utf-8")
        return cfg_path

    def resolve_path(self, relative_or_abs: str, base_dir: Optional[Path] = None) -> Path:
        p = Path(relative_or_abs)
        if p.is_absolute():
            return p
        root = base_dir if base_dir else DEFAULT_CONFIG_PATH.parent
        return (root / p).resolve()

    def find_ddo_install(self) -> Optional[Path]:
        if self.ddo_install_dir:
            p = Path(self.ddo_install_dir)
            if p.exists():
                return p
        for candidate in COMMON_DDO_PATHS:
            if candidate.exists() and (
                (candidate / "dndclient.exe").exists()
                or (candidate / "x64" / "dndclient64.exe").exists()
                or (candidate / "dndclient64.exe").exists()
            ):
                return candidate
        return None

    def find_client_executable(self, prefer_64bit: bool = True) -> Optional[Path]:
        install = self.find_ddo_install()
        if not install:
            return None
        candidates = (
            [
                install / "x64" / "dndclient64.exe",
                install / "dndclient64.exe",
                install / "dndclient.exe",
            ]
            if prefer_64bit
            else [
                install / "dndclient.exe",
                install / "x64" / "dndclient64.exe",
                install / "dndclient64.exe",
            ]
        )
        for exe in candidates:
            if exe.exists():
                return exe
        return None

"""Open an opt-in support report from the native launcher."""

from __future__ import annotations

import ctypes
import json
import os
import platform
import re
import secrets
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from . import __version__
from .config import DEFAULT_CONFIG_PATH, OfflineConfig
from .updater import load_install_meta


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _endpoint() -> str:
    configured = os.environ.get("DDO_SUPPORT_URL", "").strip()
    if not configured:
        config = Path(DEFAULT_CONFIG_PATH)
        if config.is_file():
            configured = str(json.loads(config.read_text(encoding="utf-8-sig")).get("support_api_url", "")).strip()
    endpoint = urlsplit(configured)
    if endpoint.scheme != "https" or not endpoint.hostname or endpoint.username or endpoint.password or endpoint.path not in {"", "/"} or endpoint.query or endpoint.fragment:
        raise ValueError("Set DDO_SUPPORT_URL or support_api_url to the HTTPS origin of the DDO Offline support service.")
    return f"https://{endpoint.netloc}"


def _device_key() -> str:
    folder = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "DDOOffline"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "support-device.key"
    try:
        with path.open("x", encoding="ascii") as stream:
            stream.write(secrets.token_urlsafe(32))
    except FileExistsError:
        pass
    key = path.read_text(encoding="ascii").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", key):
        raise ValueError("The launcher support link is invalid. Delete support-device.key to reconnect.")
    return key


def _client_build(executable: Path | None) -> str:
    if not executable or os.name != "nt":
        return "Unknown"
    version = ctypes.windll.version
    file_name = str(executable)
    size = version.GetFileVersionInfoSizeW(file_name, None)
    if not size:
        return "Unknown"
    buf = ctypes.create_string_buffer(size)
    if not version.GetFileVersionInfoW(file_name, 0, size, buf):
        return "Unknown"
    pointer = ctypes.c_void_p()
    length = ctypes.c_uint()
    if not version.VerQueryValueW(buf, "\\", ctypes.byref(pointer), ctypes.byref(length)) or length.value < 16:
        return "Unknown"
    fixed = (ctypes.c_uint32 * 4).from_address(pointer.value)
    if fixed[0] != 0xFEEF04BD:
        return "Unknown"
    return ".".join(str(part) for word in fixed[2:4] for part in (word >> 16, word & 0xFFFF))


def _log_excerpt() -> str:
    log = Path("logs") / "play.log"
    if not log.is_file():
        return ""
    with log.open("rb") as stream:
        stream.seek(max(log.stat().st_size - 24000, 0))
        text = stream.read(24000).decode("utf-8", "replace")
    text = re.sub(r"\b(?:token|password|secret|authorization|login_ticket|api[_ -]?key)\s*[:=]\s*[^\r\n]*", "[redacted credential]", text, flags=re.I)
    text = re.sub(r"\b(?:Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+", "[redacted authorization]", text, flags=re.I)
    text = re.sub(r"\b(?:github_pat_[A-Za-z0-9_]+|gh[pousr]_[A-Za-z0-9_]+|mfa\.[A-Za-z0-9_-]+)\b", "[redacted token]", text)
    text = re.sub(r"\b[A-Z]:\\Users\\[^\\\r\n]+", "[local user directory]", text, flags=re.I)
    return re.sub(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b", "[redacted email]", text)


def start_report(include_log: bool = False) -> str:
    """Return an expiring HTTPS report URL for the browser."""
    endpoint = _endpoint()
    try:
        executable = OfflineConfig.load().find_client_executable()
        build = _client_build(executable)
    except (OSError, ValueError, TypeError, AttributeError):
        build = "Unknown"
    meta = load_install_meta()
    installed_release = str(meta.get("version") or __version__)
    commit = str(meta.get("commit_sha") or "")
    if re.fullmatch(r"[0-9a-fA-F]{40}", commit):
        installed_release += f" ({commit[:12]})"
    data = {"version": installed_release, "build": build, "platform": platform.platform(terse=True), "device": _device_key()}
    if include_log:
        data["log"] = _log_excerpt()
    request = Request(f"{endpoint}/launcher/intake", data=json.dumps(data, ensure_ascii=False).encode("utf-8"),
                      headers={"Content-Type": "application/json"}, method="POST")
    with build_opener(NoRedirect()).open(request, timeout=10) as response:
        result = json.loads(response.read(8192))
    url = urlsplit(str(result.get("url", "")))
    if f"{url.scheme}://{url.netloc}" != endpoint or not re.fullmatch(r"/launcher/report/[A-Za-z0-9_-]{43}", url.path) or url.query or url.fragment:
        raise ValueError("The support service returned an unexpected link.")
    return url.geturl()


def launcher_report(include_log: bool = False) -> str:
    """A single stdout result for the WinForms launcher."""
    try:
        return start_report(include_log)
    except ValueError as error:
        return f"ERROR: {error}"
    except OSError:
        return "ERROR: The support endpoint could not be reached. You can report the bug through Discord."

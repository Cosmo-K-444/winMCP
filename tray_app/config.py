"""Non-secret settings. The token is NEVER stored here.

Token lives only in the OS secret store (one account per module):
  Windows: DPAPI-encrypted blob, see secrets_windows.py
  macOS:   Keychain generic password, see secrets_macos.py
This file holds the servers list (host/port per module) plus a
boolean per module saying whether a token is stored — never the
token itself. The top-level host/port/token_present keys are kept in
config.json for backward compatibility with the single-server format;
they mirror the platform module.
"""
from __future__ import annotations

import json
import platform
from pathlib import Path

from . import modules
from .modules import PLATFORM_KEY, ModuleSpec

APP_NAME = "MacMCP" if platform.system() == "Darwin" else "winMCP"
# The display name follows the platform: winMCP on Windows, MacMCP on
# macOS. The storage identities below are deliberately NOT renamed
# (see WINDOWS_CONFIG_DIRNAME / MAC_CONFIG_DIRNAME and the Keychain /
# DPAPI service "MCP-Tray") so saved settings and tokens survive.
# Windows folder keeps the name from the original spec.
WINDOWS_CONFIG_DIRNAME = "WindowsMCP-Tray"
MAC_CONFIG_DIRNAME = "MCP-Tray"

DEFAULT_HOST_WINDOWS = "127.0.0.1"  # change to the PC's Tailscale IP for remote access
DEFAULT_HOST_MAC = "127.0.0.1"  # change to the Mac's Tailscale IP for remote access
DEFAULT_PORT = 8082

# Fixed default: the server is always OFF when the tray app starts.
# There is intentionally no setting to change this.
DEFAULT_OFF_ON_STARTUP = True


def config_dir() -> Path:
    system = platform.system()
    if system == "Windows":
        base = Path(__import__("os").environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
        return base / WINDOWS_CONFIG_DIRNAME
    if system == "Darwin":
        return Path.home() / "Library" / "Application Support" / MAC_CONFIG_DIRNAME
    # Linux: verification only, never a production target.
    return Path.home() / ".config" / "mcp-tray"


def log_path() -> Path:
    system = platform.system()
    if system == "Windows":
        return config_dir() / "tray.log"
    if system == "Darwin":
        return Path.home() / "Library" / "Logs" / "MCP-Tray" / "tray.log"
    return config_dir() / "tray.log"


def server_log_path(module_key: str) -> Path:
    """Per-server output file, tailed by that module's output window.
    Kept next to the main tray log; the name is stable per module."""
    system = platform.system()
    if system == "Darwin":
        return Path.home() / "Library" / "Logs" / "MCP-Tray" / f"server-{module_key}.log"
    return config_dir() / f"server-{module_key}.log"


def config_path() -> Path:
    return config_dir() / "config.json"


def _default_host() -> str:
    return DEFAULT_HOST_WINDOWS if platform.system() == "Windows" else DEFAULT_HOST_MAC


class Settings:
    """The servers list plus autostart. `token_present` per module is a
    cached hint only; the secret store is the source of truth (see
    secrets.has_token_for()). `host`/`port`/`token_present` are
    convenience properties for the platform module, kept so existing
    callers keep working."""

    def __init__(self, host: str | None = None, port: int = DEFAULT_PORT,
                 autostart: bool = False, token_present: bool = False,
                 servers: list[ModuleSpec] | None = None):
        if servers is not None:
            self.servers = list(servers)
        else:
            self.servers = modules.default_modules(
                host or _default_host(), port, token_present)
        self.autostart = bool(autostart)

    def platform_module(self) -> ModuleSpec:
        for spec in self.servers:
            if spec.key == PLATFORM_KEY:
                return spec
        # Should not happen (defaults always include it); repair.
        spec = modules.default_modules(_default_host(), DEFAULT_PORT)[0]
        self.servers.insert(0, spec)
        return spec

    def module(self, key: str) -> ModuleSpec | None:
        for spec in self.servers:
            if spec.key == key:
                return spec
        return None

    @property
    def host(self) -> str:
        return self.platform_module().host

    @host.setter
    def host(self, value: str) -> None:
        self.platform_module().host = value

    @property
    def port(self) -> int:
        return self.platform_module().port

    @port.setter
    def port(self, value: int) -> None:
        self.platform_module().port = int(value)

    @property
    def token_present(self) -> bool:
        return self.platform_module().token_present

    @token_present.setter
    def token_present(self, value: bool) -> None:
        self.platform_module().token_present = bool(value)

    def to_dict(self) -> dict:
        return {"host": self.host, "port": self.port,
                "autostart": self.autostart,
                "token_present": self.token_present,
                "servers": [spec.to_dict() for spec in self.servers]}

    @classmethod
    def load(cls) -> "Settings":
        try:
            data = json.loads(config_path().read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return cls()
        except (OSError, ValueError):
            return cls()
        # Legacy top-level values (also the platform module's values).
        host = data.get("host") or ""
        try:
            port = int(data.get("port", DEFAULT_PORT))
        except (TypeError, ValueError):
            port = DEFAULT_PORT
        if not 1 <= port <= 65535:
            port = DEFAULT_PORT
        token_present = bool(data.get("token_present", False))
        platform_host = str(host) if isinstance(host, str) and host.strip() else _default_host()
        servers = modules.modules_from_saved(
            data.get("servers"), platform_host, port, token_present)
        return cls(autostart=bool(data.get("autostart", False)), servers=servers)

    def save(self) -> None:
        path = config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")

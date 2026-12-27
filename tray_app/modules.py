"""Server module definitions (the modular multi-server design).

Each module is one MCP server the tray can start/stop:
  platform — Windows-MCP on Windows, macOS-MCP on macOS (the server
             this tray was originally built for).
  ableton  — Ableton MCP, via mcp-proxy in front of the stdio-only
             mcp-server-ableton-live.
  resona   — Resona MCP, via mcp-proxy in front of the stdio-only
             `resona-lab mcp` (macOS only — Resona Lab is a Mac app).
  funnel   — Windows-MCP Funnel (Windows only): a second Windows-MCP
             on 127.0.0.1:8086 behind sigbit/mcp-auth-proxy on
             127.0.0.1:8085, published by Tailscale Funnel with
             Google login. See funnel.py. Its token_account holds
             the internal backend token; the Google client secret
             has its own account (funnel.GOOGLE_SECRET_ACCOUNT).

A module's token lives in the OS secret store under its own account
(DPAPI on Windows, Keychain on macOS, service "MCP-Tray") and is
passed to the server ONLY via its auth env var, never on the command
line and never in a file. Both mcp-proxy modules (Ableton and Resona)
use the env var name MCP_PROXY_AUTH_TOKEN — that is the name
mcp-proxy itself reads, so there is no other name to use — but each
mcp-proxy process gets its OWN environment, so the same name carries
a different token per module, and the stored tokens are separate
accounts (ableton-mcp-auth-token / resona-mcp-auth-token). The
--auth-bearer-token flag is deliberately not used, so the token never
shows in a process listing (upstream README: "Prefer the environment
variable because local process tools may show command-line
arguments").
"""
from __future__ import annotations

import platform
from dataclasses import dataclass

PLATFORM_KEY = "platform"
ABLETON_KEY = "ableton"
RESONA_KEY = "resona"
FUNNEL_KEY = "funnel"

PLATFORM_TOKEN_ACCOUNT = "mcp-auth-token"
ABLETON_TOKEN_ACCOUNT = "ableton-mcp-auth-token"
RESONA_TOKEN_ACCOUNT = "resona-mcp-auth-token"
FUNNEL_TOKEN_ACCOUNT = "funnel-internal-token"

ABLETON_PORT = 8083
ABLETON_AUTH_ENV = "MCP_PROXY_AUTH_TOKEN"
ABLETON_NOTE = (
    "Live must be running with the AbletonMCP control surface enabled — "
    "the proxy talks to Live's Remote Script on port 9877 and hangs without it."
)

RESONA_PORT = 8084
# Same env var name as Ableton (mcp-proxy reads exactly this name);
# a different token per module, because each proxy process has its
# own environment (see the module docstring).
RESONA_AUTH_ENV = "MCP_PROXY_AUTH_TOKEN"
RESONA_NOTE = (
    "Resona Lab must be installed (/Applications/ResonaLab.app) — the "
    "server is the resona-lab binary inside it. The SDK is bundled at "
    "/Applications/ResonaLab.app/Contents/Resources/sdk."
)
RESONA_BINARY = "/Applications/ResonaLab.app/Contents/MacOS/resona-lab"

FUNNEL_PROXY_PORT = 8085
FUNNEL_BACKEND_PORT = 8086
FUNNEL_PUBLIC_PORTS = (443, 8443, 10000)
FUNNEL_DEFAULT_PUBLIC_PORT = 8443
FUNNEL_TOOL_SETS = ("A", "B", "C")
FUNNEL_DEFAULT_TOOL_SET = "A"


def platform_id() -> str:
    system = platform.system()
    if system == "Windows":
        return "windows"
    if system == "Darwin":
        return "macos"
    return "other"


def resona_available() -> bool:
    """Resona Lab / Creator Lab is macOS only — there is no Windows
    equivalent, so the module is not offered on Windows (and never
    built into a Windows command)."""
    return platform_id() == "macos"


def funnel_available() -> bool:
    """The Funnel module is Windows only: it publishes a second
    Windows-MCP instance, and the pinned mcp-auth-proxy binary
    bundled with winMCP is the Windows build."""
    return platform_id() == "windows"


def platform_name() -> str:
    pid = platform_id()
    if pid == "windows":
        return "Windows-MCP"
    if pid == "macos":
        return "macOS-MCP"
    return "MCP"


def platform_auth_env() -> str:
    return "WINDOWS_MCP_AUTH_KEY" if platform_id() == "windows" else "MACOS_MCP_AUTH_KEY"


@dataclass
class ModuleSpec:
    """One startable MCP server. Mutable: Settings edits host/port/
    token_present in place so the ServerController holding a reference
    to this spec sees the change."""

    key: str
    name: str
    host: str
    port: int
    auth_env: str
    token_account: str
    kind: str  # "platform", "ableton", "resona" or "funnel"
    note: str = ""
    token_present: bool = False
    # Funnel module only (ignored by the other modules). The Google
    # client secret itself is never stored here — only whether one
    # is saved, like token_present.
    tool_set: str = FUNNEL_DEFAULT_TOOL_SET
    public_port: int = FUNNEL_DEFAULT_PUBLIC_PORT
    google_client_id: str = ""
    allowed_email: str = ""
    google_secret_present: bool = False

    def to_dict(self) -> dict:
        # The name is derived from the platform/kind, so it is not
        # stored (it would go stale); only the per-module settings are.
        data = {"key": self.key, "host": self.host, "port": self.port,
                "token_present": self.token_present}
        if self.kind == "funnel":
            data.update({
                "tool_set": self.tool_set,
                "public_port": int(self.public_port),
                "google_client_id": self.google_client_id,
                "allowed_email": self.allowed_email,
                "google_secret_present": bool(self.google_secret_present),
            })
        return data


def default_modules(platform_host: str, platform_port: int,
                    platform_token_present: bool = False) -> list[ModuleSpec]:
    """The modules shipped by default. The Ableton and Resona hosts
    default to the platform server's host (they are independently
    configurable afterwards, see modules_from_saved). Resona is
    macOS-only (see resona_available) and is not offered on Windows."""
    plat = ModuleSpec(
        key=PLATFORM_KEY, name=platform_name(), host=platform_host,
        port=int(platform_port), auth_env=platform_auth_env(),
        token_account=PLATFORM_TOKEN_ACCOUNT, kind="platform",
        token_present=bool(platform_token_present))
    abl = ModuleSpec(
        key=ABLETON_KEY, name="Ableton MCP", host=platform_host,
        port=ABLETON_PORT, auth_env=ABLETON_AUTH_ENV,
        token_account=ABLETON_TOKEN_ACCOUNT, kind="ableton",
        note=ABLETON_NOTE, token_present=False)
    mods = [plat, abl]
    if funnel_available():
        mods.append(ModuleSpec(
            key=FUNNEL_KEY, name="Windows-MCP Funnel", host="127.0.0.1",
            port=FUNNEL_BACKEND_PORT, auth_env="WINDOWS_MCP_AUTH_KEY",
            token_account=FUNNEL_TOKEN_ACCOUNT, kind="funnel",
            token_present=False))
    if resona_available():
        mods.append(ModuleSpec(
            key=RESONA_KEY, name="Resona MCP", host=platform_host,
            port=RESONA_PORT, auth_env=RESONA_AUTH_ENV,
            token_account=RESONA_TOKEN_ACCOUNT, kind="resona",
            note=RESONA_NOTE, token_present=False))
    return mods


def modules_from_saved(saved, platform_host: str, platform_port: int,
                       platform_token_present: bool = False) -> list[ModuleSpec]:
    """Merge a saved servers list over the defaults. Unknown keys are
    ignored; a module missing from the file is restored from its
    default. The Ableton / Resona hosts follow the platform host only
    when the file saved no host of their own. A module that is not
    offered on this platform (Resona on Windows) is ignored even if
    the file saved one — the saved entry is not lost, it is just not
    loaded here."""
    modules = default_modules(platform_host, platform_port, platform_token_present)
    by_key = {m.key: m for m in modules}
    if not isinstance(saved, list):
        return modules
    for entry in saved:
        if not isinstance(entry, dict):
            continue
        spec = by_key.get(entry.get("key"))
        if spec is None:
            continue
        host = entry.get("host")
        if isinstance(host, str) and host.strip():
            spec.host = host.strip()
        try:
            port = int(entry.get("port", spec.port))
        except (TypeError, ValueError):
            port = spec.port
        if 1 <= port <= 65535:
            spec.port = port
        spec.token_present = bool(entry.get("token_present", spec.token_present))
        if spec.kind == "funnel":
            # Loopback host and backend port are fixed for the
            # Funnel module, whatever an older or edited file says.
            spec.host = "127.0.0.1"
            spec.port = FUNNEL_BACKEND_PORT
            if entry.get("tool_set") in FUNNEL_TOOL_SETS:
                spec.tool_set = entry["tool_set"]
            try:
                public_port = int(entry.get("public_port",
                                            spec.public_port))
            except (TypeError, ValueError):
                public_port = spec.public_port
            if public_port in FUNNEL_PUBLIC_PORTS:
                spec.public_port = public_port
            if isinstance(entry.get("google_client_id"), str):
                spec.google_client_id = entry["google_client_id"].strip()
            if isinstance(entry.get("allowed_email"), str):
                spec.allowed_email = entry["allowed_email"].strip()
            spec.google_secret_present = bool(
                entry.get("google_secret_present",
                          spec.google_secret_present))
    return modules

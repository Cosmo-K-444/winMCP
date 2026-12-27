"""Extend PATH at startup so the tray app can find uvx / mcp-proxy.

Root cause (diagnosed 5 Dec 2026): when MacMCP is launched from
Finder / Applications, macOS gives it a minimal GUI PATH that lacks
/opt/homebrew/bin, so Start fails with "uvx was not found on PATH".
The earlier build only worked because it was launched via the Mac MCP
server from Terminal, inheriting the shell's PATH. A GUI app must not
depend on how it was launched — it adds the usual install locations
to its own PATH at startup, before any server start or tool lookup.

On Windows this is a no-op (uv is found through the installer's PATH
there, and these POSIX directories do not exist). Only directories
that actually exist are added, and the call is idempotent.
"""
from __future__ import annotations

import os
import platform
import shutil
from pathlib import Path

# Usual install locations for uv / uvx / mcp-proxy on macOS (and Linux).
POSIX_EXTRA_DIRS = (
    "/opt/homebrew/bin",   # Homebrew on Apple Silicon (uv installed here)
    "/usr/local/bin",      # Homebrew on Intel, manual installs
    "/opt/local/bin",      # MacPorts
    "~/.local/bin",        # uv's own install location, pip --user
    "~/.cargo/bin",        # cargo installs (mcp-proxy via cargo)
)


def extra_path_dirs() -> list[str]:
    """The extra directories to add, for this platform. Windows: none
    (no-op). POSIX: the usual install locations."""
    if platform.system() == "Windows":
        return []
    return list(POSIX_EXTRA_DIRS)


def ensure_tool_path() -> list[str]:
    """Prepend the missing extra directories (that exist on disk) to
    os.environ["PATH"]. Returns the directories actually added.
    Idempotent: calling it twice adds nothing the second time."""
    added: list[str] = []
    current = os.environ.get("PATH", "")
    parts = [p for p in current.split(os.pathsep) if p]
    to_add: list[str] = []
    for raw in extra_path_dirs():
        expanded = os.path.expanduser(raw)
        if not expanded or expanded in parts or expanded in to_add:
            continue
        if not Path(expanded).is_dir():
            continue
        to_add.append(expanded)
    if to_add:
        # Prepend in listed order, so /opt/homebrew/bin (first) wins.
        parts = to_add + parts
        os.environ["PATH"] = os.pathsep.join(parts)
        added = to_add
    return added


def find_tool(name: str) -> str | None:
    """Resolve a tool name using the extended PATH (calls
    ensure_tool_path first, so a lookup never depends on how the tray
    app was launched)."""
    ensure_tool_path()
    return shutil.which(name)

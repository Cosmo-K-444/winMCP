"""Autostart for the TRAY APP only — never for the MCP server.

Windows: a shortcut in the user's Startup folder (shell:startup),
created via PowerShell + WScript.Shell (no pywin32 dependency).
macOS: a LaunchAgent plist in ~/Library/LaunchAgents, loaded with
launchctl. The plist runs the tray app at login; the server stays OFF
until the user turns it on from the tray (default-off rule).
"""
from __future__ import annotations

import os
import platform
import subprocess
import sys
from pathlib import Path

def _plist_label() -> str:
    """LaunchAgent label: com.macmcp.app on macOS, com.winmcp.app
    elsewhere. Computed at call time so tests can patch the platform."""
    return "com.macmcp.app" if platform.system() == "Darwin" else "com.winmcp.app"


PLIST_LABEL = _plist_label()
PLIST_NAME = f"{PLIST_LABEL}.plist"


def _tray_target() -> str:
    """What autostart should launch: the exe when frozen, else the script."""
    if getattr(sys, "frozen", False):
        return sys.executable
    # Running from source: launch via the system python + run-tray.py
    here = Path(__file__).resolve().parent.parent
    return str(here / "run-tray.py")


# ---------------------------------------------------------------- Windows
def _windows_startup_dir() -> Path:
    return Path(os.environ.get(
        "APPDATA", Path.home() / "AppData" / "Roaming")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def _windows_shortcut_path() -> Path:
    return _windows_startup_dir() / "winMCP.lnk"


def windows_autostart_enabled() -> bool:
    return _windows_shortcut_path().exists()


# Stale autostart entries from the pre-rename tray ("MCP Tray" /
# "MCP-Tray" -> the venv pythonw). If one survives next to
# winMCP.lnk, both launch on every boot and fight over the server
# port (6 Dec 2026). Removed whenever autostart is touched.
STALE_WINDOWS_SHORTCUTS = ("MCP Tray.lnk", "MCP-Tray.lnk")


def _remove_stale_windows_shortcuts() -> None:
    for stale in STALE_WINDOWS_SHORTCUTS:
        try:
            (_windows_startup_dir() / stale).unlink()
        except OSError:
            pass


def set_windows_autostart(enable: bool) -> None:
    _remove_stale_windows_shortcuts()
    shortcut = _windows_shortcut_path()
    if not enable:
        try:
            shortcut.unlink()
        except OSError:
            pass
        return
    shortcut.parent.mkdir(parents=True, exist_ok=True)
    target = _tray_target()
    workdir = str(Path(target).parent)
    # WScript.Shell via PowerShell: creates a real .lnk.
    if getattr(sys, "frozen", False):
        # Frozen exe: target is the exe itself.
        ps = (
            "$s = New-Object -ComObject WScript.Shell; "
            f"$l = $s.CreateShortcut('{shortcut}'); "
            f"$l.TargetPath = '{target}'; "
            f"$l.WorkingDirectory = '{workdir}'; "
            "$l.Description = 'winMCP - Windows-MCP / macOS-MCP launcher (server OFF by default)'; "
            "$l.Save()"
        )
    else:
        # From source: launch pythonw with the script so no console appears.
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        ps = (
            "$s = New-Object -ComObject WScript.Shell; "
            f"$l = $s.CreateShortcut('{shortcut}'); "
            f"$l.TargetPath = '{pythonw}'; "
            f"$l.Arguments = '\"{target}\"'; "
            f"$l.WorkingDirectory = '{workdir}'; "
            "$l.Description = 'winMCP - Windows-MCP / macOS-MCP launcher (server OFF by default)'; "
            "$l.Save()"
        )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                   check=True, capture_output=True, text=True, timeout=30)


# ------------------------------------------------------------------- macOS
def _mac_plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{_plist_label()}.plist"


def mac_autostart_enabled() -> bool:
    return _mac_plist_path().exists()


def _mac_plist_text(target: str) -> str:
    # ProgramArguments: [python3, run-tray.py] from source, or [exe] frozen.
    if getattr(sys, "frozen", False):
        args = f"    <string>{target}</string>"
    else:
        args = f"    <string>/usr/bin/python3</string>\n    <string>{target}</string>"
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{_plist_label()}</string>
  <key>ProgramArguments</key>
  <array>
{args}
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><false/>
  <key>StandardOutPath</key><string>{Path.home()}/Library/Logs/MCP-Tray/tray.log</string>
  <key>StandardErrorPath</key><string>{Path.home()}/Library/Logs/MCP-Tray/tray.log</string>
</dict>
</plist>
"""


def set_mac_autostart(enable: bool) -> None:
    plist = _mac_plist_path()
    if not enable:
        subprocess.run(["launchctl", "unload", str(plist)],
                       capture_output=True, timeout=15)
        try:
            plist.unlink()
        except OSError:
            pass
        return
    plist.parent.mkdir(parents=True, exist_ok=True)
    plist.write_text(_mac_plist_text(_tray_target()), encoding="utf-8")
    subprocess.run(["launchctl", "load", "-w", str(plist)],
                   check=True, capture_output=True, text=True, timeout=15)


# ----------------------------------------------------------------- generic
def autostart_enabled() -> bool:
    system = platform.system()
    if system == "Windows":
        return windows_autostart_enabled()
    if system == "Darwin":
        return mac_autostart_enabled()
    return False


def set_autostart(enable: bool) -> None:
    system = platform.system()
    if system == "Windows":
        set_windows_autostart(enable)
    elif system == "Darwin":
        set_mac_autostart(enable)
    else:
        raise RuntimeError(f"Autostart is not supported on {system}")

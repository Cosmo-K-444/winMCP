"""Windows-only Tailscale UI helper (v1.2.0 startup sequence).

The Tailscale *service* (tailscaled) autostarts at boot and runs the
tunnel, but on the ROG the Tailscale *UI* (tailscale-ipn.exe) does
not reliably autostart — its Startup-folder shortcut does not fire
when the device boots into the Xbox full-screen experience first,
so the tunnel stays unconnected and winMCP's server cannot bind to
the Tailscale IP. Launching the UI tells the already-running service
to connect, which assigns the IP.

This module only ever launches the UI *app*; it never starts the
Windows service itself (that needs admin rights, and winMCP runs
non-elevated). The service is assumed to autostart on its own. The
UI is launched minimized (tray icon only, no visible window — the
UI starts in the tray by default, and winMCP also asks for a
minimized window state so nothing pops up).

Everything here is a no-op off Windows: `ensure_tailscale_ui`
returns (True, ...) without doing anything, so the Mac path is
unaffected. No token or secret is involved.
"""
from __future__ import annotations

import platform
import subprocess

TAILSCALE_UI_EXE = r"C:\Program Files\Tailscale\tailscale-ipn.exe"
TAILSCALE_UI_PROCESS = "tailscale-ipn.exe"


def is_windows() -> bool:
    return platform.system() == "Windows"


def is_tailscale_ui_running() -> bool:
    """True if tailscale-ipn.exe is running. Off Windows this is
    always True (there is no Tailscale UI to start there, so the
    caller treats it as 'already running' and does nothing)."""
    if not is_windows():
        return True
    try:
        out = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {TAILSCALE_UI_PROCESS}", "/NH"],
            capture_output=True, text=True, timeout=10)
    except Exception:
        return False
    text = (out.stdout or "")
    # tasklist prints "INFO: No tasks are running which match the
    # specified criteria." when the process is absent; that line does
    # not contain the process name, so the name appearing means the
    # process is running.
    return TAILSCALE_UI_PROCESS.lower() in text.lower()


def _minimized_startupinfo():
    """STARTUPINFO asking Windows to start the process minimized.
    Returns None off Windows (or where STARTUPINFO is unavailable,
    e.g. tests on Linux) — the caller then launches without it.
    tailscale-ipn starts in the tray by default anyway; this is
    belt-and-braces so no window ever pops up."""
    try:
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_SHOWMINIMIZED
        return startupinfo
    except AttributeError:
        return None


def launch_tailscale_ui_minimized() -> tuple[bool, str]:
    """Launch the Tailscale UI minimized (tray icon only, no visible
    window). Returns (ok, message). Off Windows this is a no-op that
    returns True."""
    if not is_windows():
        return True, "Tailscale UI is Windows-only; skipping."
    kwargs: dict = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    startupinfo = _minimized_startupinfo()
    if startupinfo is not None:
        kwargs["startupinfo"] = startupinfo
    try:
        subprocess.Popen([TAILSCALE_UI_EXE], **kwargs)
    except FileNotFoundError:
        return False, (f"Tailscale UI not found at {TAILSCALE_UI_EXE} — "
                       "is Tailscale installed?")
    except OSError as e:
        return False, f"Could not launch the Tailscale UI: {e}"
    return True, "Tailscale UI launched (minimized)."


def ensure_tailscale_ui() -> tuple[bool, str]:
    """Ensure the Tailscale UI is running: if it is already running
    do nothing; otherwise launch it minimized. Returns (ok, message).
    Off Windows this is a no-op that returns True."""
    if not is_windows():
        return True, "Tailscale UI is Windows-only; skipping."
    if is_tailscale_ui_running():
        return True, "Tailscale UI is already running."
    return launch_tailscale_ui_minimized()

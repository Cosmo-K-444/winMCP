"""Windows TaskbarCreated listener (best-effort, Windows only).

When Explorer restarts, Windows broadcasts a registered message
"TaskbarCreated" to all top-level windows, and every tray icon is
gone until its owner re-adds it (NIM_ADD). pystray gives the tray app
no hook for this, so this module creates a tiny message-only window
on a daemon thread and calls the supplied callback when the
broadcast arrives.

Everything here is best-effort and defensive: any failure just means
the listener does not start (returns None) and the watchdog in
tray_ui.py is the fallback. The callback is invoked on its own thread
so the message loop never blocks. This module must never be imported
on non-Windows — the caller guards with platform.system() ==
"Windows", and start_taskbar_created_listener() returns None there.
"""
from __future__ import annotations

import platform
import threading
import time

# How long TrayUI waits at startup for an interactive desktop with a
# notification area before creating the tray icon anyway.
DESKTOP_READY_TIMEOUT_SECONDS = 60.0
DESKTOP_READY_POLL_SECONDS = 1.0


def start_taskbar_created_listener(on_taskbar_created):
    """Start listening for TaskbarCreated. Returns a stop callable, or
    None if the listener could not be started (or not on Windows)."""
    if platform.system() != "Windows":
        return None
    try:
        import ctypes
        from ctypes import wintypes
    except Exception:
        return None

    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
    except Exception:
        return None

    try:
        taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")
        if not taskbar_created:
            return None
    except Exception:
        return None

    WNDPROC = ctypes.WINFUNCTYPE(
        wintypes.LRESULT, wintypes.HWND, wintypes.UINT,
        wintypes.WPARAM, wintypes.LPARAM)

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", wintypes.UINT),
            ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HCURSOR),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
        ]

    CLASS_NAME = "MCP_Tray_TaskbarCreated_Listener"
    state = {"hwnd": None, "atom": None, "stop": False, "wndproc": None}

    def _wndproc(hwnd, msg, wparam, lparam):
        try:
            if msg == taskbar_created:
                # Don't block the message loop: re-assert on a thread.
                threading.Thread(target=on_taskbar_created, daemon=True).start()
                return 0
        except Exception:
            pass
        try:
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)
        except Exception:
            return 0

    # Keep a reference so ctypes never garbage-collects the callback.
    state["wndproc"] = WNDPROC(_wndproc)

    def _loop():
        try:
            hinstance = kernel32.GetModuleHandleW(None)
            cls = WNDCLASSW()
            cls.style = 0
            cls.lpfnWndProc = state["wndproc"]
            cls.cbClsExtra = 0
            cls.cbWndExtra = 0
            cls.hInstance = hinstance
            cls.hIcon = None
            cls.hCursor = None
            cls.hbrBackground = None
            cls.lpszMenuName = None
            cls.lpszClassName = CLASS_NAME
            atom = user32.RegisterClassW(ctypes.byref(cls))
            if not atom:
                return
            state["atom"] = atom
            # HWND_MESSAGE (-3): message-only window, never visible.
            hwnd = user32.CreateWindowExW(
                0, CLASS_NAME, "MCP Tray TaskbarCreated Listener",
                0, 0, 0, 0, 0, -3, None, hinstance, None)
            if not hwnd:
                return
            state["hwnd"] = hwnd
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
                if state["stop"]:
                    break
        except Exception:
            pass
        finally:
            try:
                if state.get("hwnd"):
                    user32.DestroyWindow(state["hwnd"])
                if state.get("atom"):
                    user32.UnregisterClassW(CLASS_NAME, kernel32.GetModuleHandleW(None))
            except Exception:
                pass

    try:
        thread = threading.Thread(target=_loop, daemon=True,
                                  name="taskbar-created-listener")
        thread.start()
    except Exception:
        return None

    def _stop():
        state["stop"] = True
        try:
            if state.get("hwnd"):
                # WM_NULL (0x0000) wakes GetMessage so the loop can exit.
                user32.PostMessageW(state["hwnd"], 0, 0, 0)
        except Exception:
            pass

    return _stop


# ------------------------------------------------- desktop readiness
# The icon can only be shown once Explorer's notification area
# exists. Two launches hit this:
#   * a launch from a non-interactive session (e.g. via the MCP
#     server's PowerShell): the icon is "created" per the log but
#     nothing ever appears on the user's desktop;
#   * autostart at login on the ROG, which boots into the Xbox
#     full-screen experience first — Explorer's tray starts ~23 s
#     after boot, so an icon created at autostart time is lost.
# Waiting for the desktop before creating the icon fixes both; the
# watchdog keeps re-asserting it afterwards in any case.
#
# v1.2.1: readiness is Shell_TrayWnd existing, and nothing else.
# v1.2.0 also required is_interactive_session(), but that check
# reported non-interactive for an interactive Explorer launch on
# the ROG (Dec 2026: the 60 s wait timed out even though
# Shell_TrayWnd existed, and the icon never appeared). A
# non-interactive session has no Shell_TrayWnd on its desktop, so
# FindWindowW finding it is itself sufficient evidence the
# notification area is available. is_interactive_session() is kept
# for diagnostics only — it no longer gates icon creation.


def _safe_log(log, message: str) -> None:
    try:
        log(message)
    except Exception:
        pass


def _session_facts() -> dict:
    """Raw desktop/session facts for diagnostics. Returns a dict
    with:
      session_id — this process's session, or None if unreadable
      active_console_session_id — WTSGetActiveConsoleSessionId(),
        or None if unreadable
      window_station — the window-station name, None if unreadable,
        False if the process has no window station at all
    Off Windows the dict reports the fail-open values (no session
    ids, station "WinSta0"). Never raises."""
    facts: dict = {"session_id": None,
                   "active_console_session_id": None,
                   "window_station": "WinSta0"}
    if platform.system() != "Windows":
        return facts
    facts["window_station"] = None
    try:
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.windll.kernel32
        user32 = ctypes.windll.user32
        session = wintypes.DWORD()
        if kernel32.ProcessIdToSessionId(kernel32.GetCurrentProcessId(),
                                         ctypes.byref(session)):
            facts["session_id"] = session.value
        facts["active_console_session_id"] = (
            kernel32.WTSGetActiveConsoleSessionId())
        station = user32.GetProcessWindowStation()
        if not station:
            facts["window_station"] = False
            return facts
        name_len = wintypes.DWORD()
        user32.GetUserObjectInformationW(station, 1, None, 0,
                                         ctypes.byref(name_len))
        buf = ctypes.create_unicode_buffer(name_len.value or 32)
        if user32.GetUserObjectInformationW(station, 1, buf,
                                            ctypes.sizeof(buf),
                                            ctypes.byref(name_len)):
            facts["window_station"] = buf.value
        # If the name cannot be read, window_station stays None
        # (undetermined — the caller fails open).
    except Exception:
        pass
    return facts


def is_interactive_session(log=None) -> bool:
    """True if this process runs on the interactive desktop (the
    active console session's WinSta0). Off Windows this is always
    True. When the session cannot be determined the answer is True
    (fail open — icon creation proceeds as before).
    v1.2.1: diagnostics only — desktop_ready() no longer calls
    this. When `log` is given and the answer is False, the failing
    check and the session/station facts are logged, so the next
    "not interactive" on the user's machine leaves evidence
    instead of a bare timeout."""
    facts = _session_facts()
    if platform.system() != "Windows":
        return True
    session_id = facts["session_id"]
    if session_id is None:
        return True  # could not be determined: fail open
    if session_id != facts["active_console_session_id"]:
        if log is not None:
            _safe_log(log, f"Not an interactive session: process session "
                           f"{session_id} != active console session "
                           f"{facts['active_console_session_id']}.")
        return False
    station = facts["window_station"]
    if station is False:
        if log is not None:
            _safe_log(log, "Not an interactive session: process has no "
                           "window station.")
        return False
    if station is None:
        return True  # station name unreadable: fail open
    if station != "WinSta0":
        if log is not None:
            _safe_log(log, f"Not an interactive session: window station "
                           f"is {station!r}, not 'WinSta0'.")
        return False
    return True


def tray_window_exists() -> bool:
    """True if Explorer's notification area (the Shell_TrayWnd
    window) exists. Off Windows this is always True."""
    if platform.system() != "Windows":
        return True
    try:
        import ctypes
        user32 = ctypes.windll.user32
        return bool(user32.FindWindowW("Shell_TrayWnd", None))
    except Exception:
        return True


def session_diagnostics() -> dict:
    """Best-effort snapshot of the facts desktop readiness depends
    on: the process session id, the active console session id, the
    window-station name, whether the session counts as interactive,
    and whether Shell_TrayWnd exists. Never raises — any fact that
    cannot be read is None. Off Windows every fact reports ready.
    Used to log the real cause when the tray wait does not become
    ready (v1.2.1: the 1.2.0 wait kept timing out on the ROG with
    no evidence of which check was lying)."""
    facts = _session_facts()
    facts["platform"] = platform.system()
    facts["interactive"] = is_interactive_session()
    facts["tray_window_exists"] = tray_window_exists()
    return facts


def log_session_diagnostics(log) -> None:
    """Log the session/station/tray facts once (see
    session_diagnostics), plus which readiness check is failing,
    if any. Called once when a tray wait first finds the desktop
    not ready — never on every poll, so the log is not spammed."""
    try:
        facts = session_diagnostics()
    except Exception:
        return
    _safe_log(log, "Desktop diagnostics: session_id=%s, "
                   "active_console_session_id=%s, window_station=%r, "
                   "interactive=%s, tray_window_exists=%s." % (
                       facts.get("session_id"),
                       facts.get("active_console_session_id"),
                       facts.get("window_station"),
                       facts.get("interactive"),
                       facts.get("tray_window_exists")))
    reasons = []
    if not facts.get("interactive"):
        reasons.append("is_interactive_session() is False")
    if not facts.get("tray_window_exists"):
        reasons.append("Shell_TrayWnd not found")
    if reasons:
        _safe_log(log, "Desktop not ready because: "
                       + "; ".join(reasons) + ".")


def desktop_ready() -> bool:
    """True when Explorer's tray window (Shell_TrayWnd) is present.
    v1.2.1: the session check is no longer part of readiness (see
    the note above) — a non-interactive session has no
    Shell_TrayWnd on its desktop, so FindWindowW finding it is
    sufficient evidence the notification area is available."""
    return tray_window_exists()


def wait_for_desktop_ready(timeout: float | None = DESKTOP_READY_TIMEOUT_SECONDS,
                           interval: float = DESKTOP_READY_POLL_SECONDS,
                           is_ready=None, log=None, log_every: float = 30.0) -> bool:
    """Wait until the desktop is ready for a tray icon (Explorer's
    Shell_TrayWnd present — v1.2.1: readiness is the tray window
    alone, see desktop_ready), polling every `interval`.
    Returns True once ready, False if the timeout expires — the
    caller then creates the icon anyway (best effort) and the
    watchdog keeps re-asserting it.
    `timeout=None` waits indefinitely, but only in an interactive
    session: a non-interactive session never gets a desktop, so the
    wait is capped at DESKTOP_READY_TIMEOUT_SECONDS there (the old
    60 s behaviour). The session check is used only for that cap
    decision, never to judge readiness. During a long wait a "still
    waiting" line is logged every `log_every` seconds, so the log
    shows it is waiting rather than hung; when the wait starts
    unready, the session/station facts are logged once (see
    log_session_diagnostics) so a wait that never becomes ready
    leaves its cause in the log. `is_ready` is injectable for
    tests; `log` gets a line when the wait starts and if it times
    out."""
    check = is_ready or desktop_ready
    if check():
        return True
    if log is not None:
        try:
            log("Waiting for the desktop shell before creating the tray icon…")
        except Exception:
            pass
        # v1.2.1: log the facts once — a wait that never becomes
        # ready used to leave only a bare timeout line.
        log_session_diagnostics(log)
    if timeout is None:
        # Indefinite only on the interactive desktop; a
        # non-interactive session never gets one.
        try:
            interactive = is_interactive_session()
        except Exception:
            interactive = True
        effective_timeout = None if interactive else DESKTOP_READY_TIMEOUT_SECONDS
    else:
        effective_timeout = max(0.0, timeout)
    start = time.monotonic()
    last_log = start
    while True:
        if effective_timeout is not None and time.monotonic() - start >= effective_timeout:
            if log is not None:
                try:
                    log("Desktop shell did not become ready in time — creating the tray icon anyway.")
                except Exception:
                    pass
            return False
        time.sleep(interval)
        if check():
            return True
        if log is not None and time.monotonic() - last_log >= log_every:
            try:
                log("Still waiting for the desktop shell…")
            except Exception:
                pass
            last_log = time.monotonic()


def wait_for_tray_available(log=None, is_ready=None, interval: float = DESKTOP_READY_POLL_SECONDS,
                            log_every: float = 30.0) -> bool:
    """Wait indefinitely for the desktop to be ready for a tray icon
    (Explorer's Shell_TrayWnd present — v1.2.1: readiness is the
    tray window alone). This is the v1.2.0 startup wait: the ROG
    boots into the Xbox experience first and the user may stay there
    a while, so the old 60 s cap is not enough. In a
    non-interactive session the wait is capped at 60 s (the desktop
    will never become ready there) and False is returned. Logs a
    "still waiting" line every `log_every` seconds.
    `is_ready` is injectable for tests."""
    return wait_for_desktop_ready(timeout=None, interval=interval,
                                  is_ready=is_ready, log=log, log_every=log_every)

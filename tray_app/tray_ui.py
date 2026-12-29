"""System-tray / menu-bar UI (pystray + Pillow).

Icon (Pulse): green pulse/heartbeat line on a dark navy rounded
square when any server is running, flat grey line on the same square
when none is. The state is in the SHAPE (a peak vs a flat line), not
just the colour, so it reads in the macOS menu bar's monochrome
rendering. Icon state rule: green if ANY server is running (started
by this tray or already listening on its endpoint), grey if none.

Menu: disabled "MacMCP 1.0.0" / "winMCP 1.0.0" header, per-server
Start/Stop, Settings…, per-module "Copy <name> token" (greyed out
when that module has no token saved), per-server "Show <name>
output", Autostart (checkable), View log, Quit. Double-click toggles
Start/Stop for the first module on most platforms. Tooltip lists the
running modules + host:port, and on launch it states the servers are
OFF by default.

Icon resilience (the icon sometimes disappears without an Explorer
restart — the 4 Dec trigger is unproven): a watchdog thread re-asserts
the icon every 30 s, and on Windows a TaskbarCreated listener
re-adds it when Explorer restarts. At startup the icon is only
created once the desktop is ready (Explorer's notification area
exists — v1.2.1: readiness is the tray window alone, the session
check kept timing out on the ROG even though the shell existed),
and an icon created too early, or from a non-interactive session,
never appears. Icon create/remove events are logged so the next
disappearance leaves evidence. v1.2.1: the icon is created in the state the servers are
actually in (green when a server is already running — constructing
it grey and refreshing before run_detached() did not stick), and
after creation the icon is verified against the OS (pystray ignores
Shell_NotifyIcon's return value, so a dropped NIM_ADD still looked
successful) with the watchdog as fallback.
"""
from __future__ import annotations

import platform
import threading
import time
from pathlib import Path

from PIL import Image, ImageDraw

from . import __version__
from .config import APP_NAME

# Pulse icon geometry (matches ~/workspace/macmcp-icons/pulse_on.png
# and pulse_off.png, 64 px): navy rounded square #1f2a3d, green
# #2ea043 pulse, grey #8a8a8a flat line.
NAVY = (31, 42, 61, 255)
GREEN = (46, 160, 67, 255)
GREY = (138, 138, 138, 255)
ICON_SIZE = 64
PULSE_POINTS = [(14, 36), (24, 36), (28, 18), (33, 50), (38, 36), (50, 36)]
FLAT_POINTS = [(14, 36), (50, 36)]

WATCHDOG_INTERVAL_SECONDS = 30


def make_icon(running: bool) -> Image.Image:
    image = Image.new("RGBA", (ICON_SIZE, ICON_SIZE), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle(
        [6, 6, ICON_SIZE - 6, ICON_SIZE - 6], radius=12, fill=NAVY)
    if running:
        draw.line(PULSE_POINTS, fill=GREEN, width=4, joint="curve")
    else:
        draw.line(FLAT_POINTS, fill=GREY, width=4, joint="curve")
    return image


class TrayUI:
    def __init__(self, controller):
        # controller is TrayApp (app.py): per-module start/stop/copy/
        # output, settings, autostart, quit + state.
        self.controller = controller
        self._watchdog_stop = threading.Event()
        self._watchdog_thread: threading.Thread | None = None

    def _log_icon_event(self, message: str) -> None:
        try:
            self.controller._log(f"[tray-icon] {message}")
        except Exception:
            pass

    # -- menu ----------------------------------------------------------
    def _build_menu(self):
        """Build the popup menu. Factored out of run() so tests can
        build it (with pystray mocked) without launching the icon."""
        import pystray
        from pystray import Menu, MenuItem

        app = self.controller
        items = [
            # Header: name + version (disabled, not clickable).
            MenuItem(f"{APP_NAME} {__version__}",
                     lambda icon, item: None, enabled=False),
            Menu.SEPARATOR,
        ]
        for module in app.modules():
            key = module.key
            # module_running, not is_running: a server started outside
            # this tray (another tray instance, a manual launch) must
            # show Stop, not Start — offering Start would fail with
            # the bind error (code 3, 6 Dec 2026).
            items.append(MenuItem(
                f"Start {module.name}", self._make_start(key),
                enabled=lambda item, k=key: not app.module_running(k)))
            items.append(MenuItem(
                f"Stop {module.name}", self._make_stop(key),
                enabled=lambda item, k=key: app.module_running(k)
                and not app.module_starting(k)))
        items.append(MenuItem("Settings…", self._on_settings))
        for module in app.modules():
            key = module.key
            items.append(MenuItem(
                f"Copy {module.name} token", self._make_copy_token(key),
                enabled=lambda item, k=key: app.module_has_token(k)))
        for module in app.modules():
            key = module.key
            items.append(MenuItem(
                f"Show {module.name} output", self._make_show_output(key)))
        items.append(MenuItem("Autostart with login", self._on_autostart_toggle,
                              checked=lambda item: app.settings.autostart))
        items.append(MenuItem("View log", self._on_view_log))
        items.append(MenuItem("Quit", self._on_quit))
        return Menu(*items)

    def _state_title(self, running: bool) -> str:
        """Tooltip/title for the icon state: lists the running
        modules (owned or already listening on their endpoint), or
        the OFF-by-default note when none is running."""
        if running:
            names = ", ".join(
                f"{m.name} {m.host}:{m.port}"
                for m in self.controller.modules()
                if self.controller.is_running(m.key)
                or self.controller.endpoint_running(m.key))
            return f"{APP_NAME} — Running: {names}"
        return f"{APP_NAME} — Stopped (servers OFF by default)"

    def run(self) -> None:
        import pystray
        from pystray import Menu, MenuItem  # noqa: F401 — menu built by _build_menu

        # Wait for the desktop shell before creating the icon: at
        # login (e.g. the ROG booting into the Xbox experience first)
        # Explorer's notification area may not exist yet, and an icon
        # created too early is lost; a launch from a non-interactive
        # session has no desktop to show it on at all. The wait is
        # instant when the desktop is already ready, and on timeout
        # the icon is created anyway (best effort) with the watchdog
        # re-asserting it afterwards.
        try:
            from .taskbar import wait_for_desktop_ready
            wait_for_desktop_ready(log=self._log_icon_event)
        except Exception:
            pass
        self._pystray = pystray
        # v1.2.1: probe first — the icon must be created in the
        # state the servers are actually in. Constructing it grey
        # and calling refresh() before run_detached() did not stick:
        # refresh() only swaps the stored image until the icon is
        # running, and the grey construction-time icon was the one
        # that appeared when a server was already running.
        running = self.controller.any_running()
        self.icon = pystray.Icon(
            APP_NAME.lower(),
            make_icon(running),
            self._state_title(running),
            menu=self._build_menu(),
        )
        if running:
            self._log_icon_event("Tray icon created (green, server already running).")
        else:
            self._log_icon_event("Tray icon created (grey, servers OFF by default).")
        # run_detached(): the icon runs on its own thread, so tkinter's
        # mainloop can own the main thread (settings dialogs need it).
        # Double-click toggles via the menu's first item on most platforms.
        try:
            self.icon.run_detached()
        except Exception as e:
            self._log_icon_event(f"Could not start the tray icon: {e!r}.")
            raise
        # v1.2.1: verify the icon is actually displayed (see
        # _verify_and_log_icon) — pystray reports success even when
        # the OS drops the NIM_ADD. The watchdog below keeps
        # re-asserting it if this check fails.
        self._verify_and_log_icon()
        # Now the icon is live, so refresh() applies (before
        # run_detached() it only swapped the stored image).
        self.refresh()
        self._start_watchdog()
        # TaskbarCreated listener (Windows only, best-effort).
        try:
            from .taskbar import start_taskbar_created_listener
            start_taskbar_created_listener(self._on_taskbar_created)
        except Exception:
            pass

    def stop(self) -> None:
        self._watchdog_stop.set()
        if getattr(self, "icon", None) is not None:
            try:
                self.icon.stop()
            except Exception:
                pass

    def refresh(self) -> None:
        running = self.controller.any_running()
        if getattr(self, "icon", None) is None:
            return
        self.icon.icon = make_icon(running)
        self.icon.title = self._state_title(running)
        try:
            self.icon.update_menu()
        except Exception:
            pass

    def notify(self, title: str, message: str) -> None:
        if getattr(self, "icon", None) is not None:
            try:
                self.icon.notify(message, title)
            except Exception:
                pass

    # -- icon resilience ------------------------------------------------
    def _wait_for_icon_shown(self, timeout: float = 5.0) -> bool:
        """Wait briefly for pystray to have attempted the NIM_ADD:
        its window handle exists and `visible` is True. Returns True
        once both hold, False on timeout. (pystray sets `visible`
        right after _show() returns, whether or not the OS accepted
        the icon — so this only gates the verification below, it is
        not itself proof the icon is displayed.)"""
        deadline = time.monotonic() + max(0.0, timeout)
        while time.monotonic() < deadline:
            icon = getattr(self, "icon", None)
            if icon is not None and getattr(icon, "_hwnd", None) \
                    and getattr(icon, "visible", False):
                return True
            time.sleep(0.1)
        return False

    def _verify_icon_shown(self) -> bool | None:
        """Best-effort check that the tray icon is actually
        displayed by the OS (Windows only). pystray's win32 backend
        calls Shell_NotifyIcon and ignores its return value, so a
        failed NIM_ADD still looks successful — `visible` is set
        unconditionally and no error surfaces. Shell_NotifyIconGetRect
        returns S_OK only when the icon is displayed in the
        notification area. pystray's win32 backend identifies the
        icon by (hwnd, id(self)) — the uID is a 32-bit UINT, so the
        64-bit id() is masked to its low 32 bits, exactly as
        ctypes does when pystray fills in NOTIFYICONDATAW. Returns
        True/False, or None when verification is unavailable (not
        Windows, or pystray's window handle is not ready yet)."""
        if platform.system() != "Windows":
            return None
        icon = getattr(self, "icon", None)
        if icon is None:
            return None
        hwnd = getattr(icon, "_hwnd", None)
        if not hwnd:
            return None
        try:
            import ctypes
            shell32 = ctypes.windll.shell32

            class NOTIFYICONIDENTIFIER(ctypes.Structure):
                _fields_ = [("cbSize", ctypes.c_ulong),
                            ("hWnd", ctypes.c_void_p),
                            ("uID", ctypes.c_uint),
                            ("guidItem", ctypes.c_ubyte * 16)]

            class RECT(ctypes.Structure):
                _fields_ = [("left", ctypes.c_long),
                            ("top", ctypes.c_long),
                            ("right", ctypes.c_long),
                            ("bottom", ctypes.c_long)]

            shell32.Shell_NotifyIconGetRect.restype = ctypes.c_long
            shell32.Shell_NotifyIconGetRect.argtypes = [ctypes.c_void_p,
                                                        ctypes.c_void_p]
            identifier = NOTIFYICONIDENTIFIER()
            identifier.cbSize = ctypes.sizeof(NOTIFYICONIDENTIFIER)
            identifier.hWnd = hwnd
            identifier.uID = id(icon) & 0xFFFFFFFF
            rect = RECT()
            result = shell32.Shell_NotifyIconGetRect(
                ctypes.byref(identifier), ctypes.byref(rect))
            return result == 0  # S_OK
        except Exception:
            return None

    def _verify_and_log_icon(self) -> None:
        """Windows only: check the icon is actually displayed in the
        notification area and log the outcome (see
        _verify_icon_shown). Off Windows there is nothing to
        verify. A failure here is not fatal — the watchdog keeps
        re-asserting the icon."""
        if platform.system() != "Windows":
            return
        if not self._wait_for_icon_shown():
            self._log_icon_event("Tray icon could not be verified: "
                                 "pystray's window was not ready.")
            return
        shown = self._verify_icon_shown()
        if shown is True:
            self._log_icon_event("Tray icon verified in the notification area.")
        elif shown is False:
            self._log_icon_event("Tray icon NOT visible in the notification "
                                 "area — the watchdog will keep re-asserting it.")
        else:
            self._log_icon_event("Tray icon could not be verified "
                                 "(Shell_NotifyIconGetRect unavailable).")

    def _reassert_icon(self) -> None:
        """Force the tray icon back (NIM_ADD). pystray's `visible`
        setter is a no-op when it already thinks the icon is visible,
        so a dropped icon is not restored by setting visible=True —
        call the backend's _show() directly (idempotent: if the icon
        is still there, NIM_ADD just updates it)."""
        icon = getattr(self, "icon", None)
        if icon is None:
            return
        try:
            show = getattr(icon, "_show", None)
            if callable(show):
                show()
            else:
                icon.visible = False
                icon.visible = True
        except Exception:
            pass
        try:
            icon.icon = make_icon(self.controller.any_running())
        except Exception:
            pass

    def _on_taskbar_created(self) -> None:
        # Explorer restarted: the tray icon is gone; re-add it.
        self._log_icon_event(
            "TaskbarCreated received (Explorer restarted?) — re-asserting tray icon.")
        self._reassert_icon()
        self.refresh()

    def _start_watchdog(self) -> None:
        # Periodically re-assert the icon: Windows sometimes drops a
        # tray icon without an Explorer restart (the 4 Dec trigger is
        # unproven), and the watchdog brings it back on its own. It
        # also refreshes the icon state, so a server started outside
        # the tray turns the icon green.
        def _watch():
            while not self._watchdog_stop.wait(WATCHDOG_INTERVAL_SECONDS):
                try:
                    self._reassert_icon()
                    self.refresh()
                except Exception:
                    pass

        self._watchdog_thread = threading.Thread(target=_watch, daemon=True,
                                                 name="tray-icon-watchdog")
        self._watchdog_thread.start()

    # -- menu callbacks (run on pystray's thread; hand off to the app) --
    def _make_start(self, key: str):
        def _start(icon, item):
            threading.Thread(target=self.controller.start_server,
                             args=(key,), daemon=True).start()
        return _start

    def _make_stop(self, key: str):
        def _stop(icon, item):
            threading.Thread(target=self.controller.stop_server,
                             args=(key,), daemon=True).start()
        return _stop

    def _make_copy_token(self, key: str):
        def _copy(icon, item):
            threading.Thread(target=self.controller.copy_token,
                             args=(key,), daemon=True).start()
        return _copy

    def _make_show_output(self, key: str):
        def _show(icon, item):
            threading.Thread(target=self.controller.show_output,
                             args=(key,), daemon=True).start()
        return _show

    def _on_settings(self, icon, item):
        threading.Thread(target=self.controller.open_settings, daemon=True).start()

    def _on_autostart_toggle(self, icon, item):
        threading.Thread(target=self.controller.toggle_autostart, daemon=True).start()

    def _on_view_log(self, icon, item):
        threading.Thread(target=self.controller.view_log, daemon=True).start()

    def _on_quit(self, icon, item):
        threading.Thread(target=self.controller.quit, daemon=True).start()

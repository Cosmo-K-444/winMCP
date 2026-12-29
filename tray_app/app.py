"""Tray app entry point and controller (modular: one controller per server module).

DEFAULT-OFF RULE: when the tray app launches — at login via autostart,
or manually — every MCP server is OFF, except for one deliberate
exception (v1.2.0, Windows only): the *platform* server auto-starts
once, at startup, after the tray is ready, the Tailscale UI has been
ensured (launched minimized if not running), and the platform host IP
is assigned. That exception exists because the platform server binds
to the Tailscale IP, which does not exist until Tailscale is
connected — without it winMCP could never come up on its own after a
ROG boot into the Xbox experience. Ableton and Resona are never
auto-started, and on macOS every server stays OFF (the user turns
each server on manually from the tray menu). The Windows-MCP
Funnel module (v1.3.0, Windows only) is manual start only with no
exception: off every time the tray starts, never auto-started, no
remembered state, and quitting the tray stops its backend, proxy,
and Funnel mapping. There is no "restore
last state": stopping the platform server from the tray keeps it
stopped until it is started again manually or the tray relaunches.
(A server started outside the tray is detected by the startup probe
in run() and shown green — that is reporting, not auto-starting.)
"""
from __future__ import annotations

import logging
import os
import platform
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path

from . import autostart, secrets
from .config import APP_NAME, Settings, config_dir, log_path, server_log_path
from .modules import FUNNEL_KEY, PLATFORM_KEY, ModuleSpec
from .pathfix import ensure_tool_path
from .server import EndpointProbeCache, ServerController


def setup_logging() -> logging.Logger:
    path = log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(APP_NAME)
    logger.setLevel(logging.INFO)
    handler = logging.FileHandler(path, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.handlers = [handler]
    logger.propagate = False
    return logger


class TrayApp:
    def __init__(self):
        self.logger = setup_logging()
        self.settings = Settings.load()
        # Autostart state on disk is the source of truth, not the JSON flag.
        try:
            self.settings.autostart = autostart.autostart_enabled()
        except Exception:
            pass
        # Refresh the per-module token hints from the secret store, so
        # the Copy-token menu items grey out correctly even if the
        # config file is stale (e.g. written by an older version).
        self._refresh_token_hints()
        self.controllers: dict = {}
        for module in self.settings.servers:
            if module.kind == "funnel":
                from .funnel import FunnelController
                self.controllers[module.key] = FunnelController(
                    module, self._log,
                    log_file=server_log_path(module.key),
                    on_state_change=self._refresh_tray)
            else:
                self.controllers[module.key] = ServerController(
                    module, self._log, log_file=server_log_path(module.key))
        # Endpoint state for UI reads (Settings poll, tray refresh
        # and title) is probed on background threads and cached
        # (v1.3.2): probing on the UI thread froze Settings for the
        # full 1 s timeout on every poll whenever a stopped
        # module's address dropped the connection.
        self._endpoint_cache = EndpointProbeCache(
            lambda: self.settings.servers)
        self._endpoint_cache.start()
        self._tk_root: tk.Tk | None = None
        self._tk_lock = threading.Lock()
        self.tray = None  # set in run()

    def _refresh_token_hints(self) -> None:
        changed = False
        for module in self.settings.servers:
            try:
                present = secrets.has_token_for(module.token_account)
            except Exception:
                present = module.token_present
            if present != module.token_present:
                module.token_present = present
                changed = True
            if module.kind == "funnel":
                from .funnel import GOOGLE_SECRET_ACCOUNT
                try:
                    secret_present = secrets.has_token_for(
                        GOOGLE_SECRET_ACCOUNT)
                except Exception:
                    secret_present = module.google_secret_present
                if secret_present != module.google_secret_present:
                    module.google_secret_present = secret_present
                    changed = True
        if changed:
            try:
                self.settings.save()
            except Exception:
                pass

    def _log(self, message: str) -> None:
        # The token is never in any message passed here (see server.py).
        self.logger.info(message)

    # -- state ---------------------------------------------------------
    def modules(self) -> list[ModuleSpec]:
        return list(self.settings.servers)

    def _module(self, key: str) -> ModuleSpec | None:
        return self.settings.module(key)

    def is_running(self, key: str) -> bool:
        controller = self.controllers.get(key)
        return bool(controller is not None and controller.is_running)

    def module_starting(self, key: str) -> bool:
        controller = self.controllers.get(key)
        return bool(controller is not None
                    and getattr(controller, "is_starting", False))

    def module_state(self, key: str):
        """UI state for Start/Stop labels: "starting" while a Start
        is in flight (v1.3.3 — the button must not offer Start
        again during the slow backend wait), True when running or
        an untracked process holds the endpoint (Stop is the
        remedy), else False."""
        if self.module_starting(key):
            return "starting"
        return self.module_running(key)

    def module_running(self, key: str) -> bool:
        """True if the module's server is up — started by this tray
        OR already listening on its endpoint (another tray instance,
        a manual launch, an untracked Funnel backend on 8086). This
        is the state the tray menu and the Settings Start/Stop
        buttons show; is_running() stays owned-only (it answers
        "did THIS tray start it", which quit() needs)."""
        return (self.is_running(key) or self.module_starting(key)
                or self.endpoint_running(key))

    def module_has_token(self, key: str) -> bool:
        module = self._module(key)
        return bool(module is not None and module.token_present)

    def endpoint_running(self, key: str, timeout: float = 1.0) -> bool:
        """True if the module's endpoint answers (the server may have
        been started outside the tray). Reads the background probe
        cache (v1.3.2) — never blocks on the network, may lag
        reality by about a second. `timeout` is kept for call-site
        compatibility; the cache probes with that same 1 s timeout."""
        module = self._module(key)
        if module is None:
            return False
        # Funnel included (v1.3.3): the cached background probe of
        # 127.0.0.1:8086 surfaces an untracked backend holding the
        # port while the controller is off, so the UI shows Stop
        # (the remedy) instead of a Start that refuses.
        return self._endpoint_cache.get(key)

    def any_running(self) -> bool:
        """True if any module is running — either started by this tray
        or already listening on its endpoint. Drives the icon colour."""
        for module in self.settings.servers:
            if self.is_running(module.key) or self.endpoint_running(module.key):
                return True
        return False

    # -- actions (called from tray menu threads) ----------------------
    def start_server(self, key: str) -> None:
        module = self._module(key)
        controller = self.controllers.get(key)
        if module is None or controller is None:
            return
        if module.kind == "funnel":
            self._start_funnel(module, controller)
            return
        try:
            token = secrets.load_token_for(module.token_account)
        except Exception as e:
            self._notify_error(f"Could not read the saved token for {module.name}: {e}")
            return
        if not token:
            self._notify_error(f"No token saved for {module.name} yet — open Settings and enter a token first.")
            self.open_settings()
            return
        ok, message = controller.start(token)
        # Drop the in-memory token reference as soon as start() returns.
        token = ""  # noqa: F841 — explicit clearing of the local binding
        self._log(message)
        if not ok:
            self._notify_error(message)
        self._refresh_tray()

    def _start_funnel(self, module, controller) -> None:
        """Start the Funnel module. The Google client secret and
        the internal backend token come from the secret store; the
        internal token is generated and saved on first Start. It is
        separate from the port 8082 token and is never logged."""
        from .funnel import GOOGLE_SECRET_ACCOUNT
        if (not module.google_client_id.strip()
                or not module.allowed_email.strip()):
            self._notify_error(
                "Windows-MCP Funnel needs a Google client ID and an "
                "allowed email — open Settings and enter them first.")
            self.open_settings()
            return
        try:
            google_secret = secrets.load_token_for(GOOGLE_SECRET_ACCOUNT)
            internal_token = secrets.load_token_for(module.token_account)
            if not internal_token:
                import secrets as _secrets
                internal_token = _secrets.token_urlsafe(32)
                secrets.save_token_for(module.token_account, internal_token)
                module.token_present = True
                self.settings.save()
        except Exception as e:
            self._notify_error(
                f"Could not read the saved Windows-MCP Funnel secrets: {e}")
            return
        if not google_secret:
            self._notify_error(
                "No Google client secret saved yet — open Settings "
                "and enter it first.")
            self.open_settings()
            return
        ok, message = controller.start(google_secret, internal_token)
        google_secret = ""  # noqa: F841 — explicit clearing
        internal_token = ""  # noqa: F841 — explicit clearing
        self._log(message)
        if not ok:
            self._notify_error(message)
        self._refresh_tray()

    def reset_funnel_signins(self) -> tuple[bool, str]:
        controller = self.controllers.get(FUNNEL_KEY)
        if controller is None:
            return False, "Windows-MCP Funnel is not available."
        ok, message = controller.reset_signins()
        self._log(message)
        self._refresh_tray()
        return ok, message

    def stop_server(self, key: str) -> None:
        controller = self.controllers.get(key)
        if controller is None:
            return
        ok, message = controller.stop()
        self._log(message)
        if not ok:
            self._notify_error(message)
        self._refresh_tray()

    def toggle_server(self, key: str) -> None:
        """Start a stopped module, stop a running one — the same
        start/stop path the tray menu uses (same command, same env,
        same logging). Called from the Settings dialog's per-module
        Start/Stop button; threaded, because start() blocks while it
        waits for the endpoint to answer. module_running (not
        is_running): a server started outside this tray must be
        stopped, not started again (that would fail with the bind
        error)."""
        if self.module_starting(key):
            # Second press during startup: reported, launches
            # nothing (v1.3.3 double-start fix).
            self._log(f"{key} is already starting.")
            return
        if self.module_running(key):
            threading.Thread(target=self.stop_server, args=(key,),
                             daemon=True).start()
        else:
            threading.Thread(target=self.start_server, args=(key,),
                             daemon=True).start()

    def copy_token(self, key: str) -> None:
        """Copy one module's saved token to the clipboard. Runs on the
        main (tkinter) thread so the clipboard claim sticks."""
        with self._tk_lock:
            root = self._tk_root
        if root is not None:
            root.after(0, lambda: self._copy_token_on_main_thread(key))
        else:
            self._copy_token_on_main_thread(key)

    def _copy_token_on_main_thread(self, key: str) -> None:
        from .clipboard import copy_text
        module = self._module(key)
        if module is None:
            return
        try:
            token = secrets.load_token_for(module.token_account)
        except Exception as e:
            self._notify_error(f"Could not read the saved token for {module.name}: {e}")
            return
        if not token:
            self._notify_error(f"No token saved for {module.name} yet — open Settings and enter one first.")
            return
        ok = False
        try:
            ok = copy_text(self._tk_root, token)
        finally:
            # Clear the temporary plaintext promptly.
            token = ""
            del token
        if ok:
            self._log(f"Copied {module.name} token to the clipboard.")
        else:
            self._notify_error(f"Could not copy the {module.name} token to the clipboard.")

    def toggle_autostart(self) -> None:
        new_value = not self.settings.autostart
        try:
            autostart.set_autostart(new_value)
            self.settings.autostart = new_value
            self.settings.save()
            self._log(f"Autostart {'enabled' if new_value else 'disabled'} "
                      "(tray app only; servers stay OFF on startup).")
        except Exception as e:
            self._notify_error(f"Could not change autostart: {e}")
        self._refresh_tray()

    def open_settings(self) -> None:
        with self._tk_lock:
            if self._tk_root is None:
                self._tk_root = tk.Tk()
                self._tk_root.withdraw()
            root = self._tk_root
        from .settings_ui import show_settings

        def on_saved(new_settings: Settings):
            # Controllers hold the ModuleSpec objects by reference and
            # Settings edits them in place, so host/port are already
            # current; just refresh the tray (and token hints).
            self.settings = new_settings
            self._log("Settings saved.")
            self._refresh_tray()

        # tkinter must run on the main thread in practice; run the dialog
        # synchronously from the caller thread and let pystray continue.
        # is_running is module_running: the Settings Start/Stop buttons
        # must reflect servers started outside this tray too.
        root.after(0, lambda: show_settings(
            root, self.settings, on_saved,
            on_show_output=lambda key: self._show_output_on_main_thread(key),
            on_start_stop=lambda key: self.toggle_server(key),
            is_running=lambda key: self.module_state(key),
            on_reset_signins=self.reset_funnel_signins))

    def show_output(self, key: str = PLATFORM_KEY) -> None:
        with self._tk_lock:
            root = self._tk_root
        if root is None:
            return
        root.after(0, lambda: self._show_output_on_main_thread(key))

    def _show_output_on_main_thread(self, key: str) -> None:
        from .output_ui import show_output_window
        root = self._tk_root
        if root is None:
            return
        module = self._module(key) or self._module(PLATFORM_KEY)
        if module is None:
            return
        show_output_window(root, server_log_path(module.key),
                           title=f"{APP_NAME} — {module.name} output")

    def view_log(self) -> None:
        path = log_path()
        system = platform.system()
        try:
            if system == "Windows":
                os.startfile(path)  # noqa: S606 — local log file only
            elif system == "Darwin":
                subprocess.run(["open", str(path)], check=False)
            else:
                subprocess.run(["xdg-open", str(path)], check=False)
        except Exception as e:
            self._notify_error(f"Could not open the log: {e}")

    def quit(self) -> None:
        self._endpoint_cache.stop()
        # Stopping the servers on quit is the safe default: leaving
        # them running after the tray is gone would hide the off-switch.
        for key, controller in self.controllers.items():
            module = self._module(key)
            if controller.is_running or getattr(
                    controller, "is_starting", False) or (
                    module is not None and module.kind == "funnel"):
                # Funnel stop is unconditional: it also removes the
                # Funnel mapping and backend if the proxy already
                # died, and is a no-op if the module never started.
                controller.stop()
        self._log(f"{APP_NAME} quitting.")
        if self.tray is not None:
            self.tray.stop()
        if self._tk_root is not None:
            try:
                self._tk_root.quit()
                self._tk_root.destroy()
            except Exception:
                pass
        os._exit(0)

    # -- helpers --------------------------------------------------------
    def _notify_error(self, message: str) -> None:
        self._log(f"ERROR: {message}")
        if self.tray is not None:
            self.tray.notify(APP_NAME, message)

    def _refresh_tray(self) -> None:
        if self.tray is not None:
            try:
                self.tray.refresh()
            except Exception:
                pass

    def run(self) -> None:
        # v1.2.0 startup sequence (Windows): run() itself never calls
        # start_server() directly — the platform server auto-start
        # happens on a background thread (_startup_sequence_windows)
        # after the tray is ready, the Tailscale UI is ensured and
        # the platform host IP is assigned. Other modules stay OFF by
        # default; on macOS every server stays OFF.
        modules_desc = ", ".join(
            f"{m.name} {m.host}:{m.port}" for m in self.settings.servers)
        self._log(
            f"{APP_NAME} started — servers OFF by default "
            f"(on Windows the platform server auto-starts once "
            f"Tailscale is up). "
            f"Platform: {platform.system()}, modules: {modules_desc}, "
            f"token saved: "
            f"{'yes' if self.settings.token_present else 'no'}."
        )
        # Step 1 (v1.2.0): wait for the tray to be available before
        # doing anything that needs it. No 60 s cap in an interactive
        # session — the ROG boots into the Xbox experience first and
        # the user may stay there a while; the wait logs progress so
        # the log shows it is waiting, not hung. In a non-interactive
        # session the wait is capped at 60 s and the icon is created
        # anyway (best effort). TrayUI.run() waits again below, but
        # returns immediately once the desktop is ready.
        try:
            from .taskbar import wait_for_tray_available
            wait_for_tray_available(log=lambda m: self._log(f"[startup] {m}"))
        except Exception:
            pass
        # Startup probe: a server may already be running (started
        # outside the tray). Log it so the green icon is explained,
        # and the tray starts green instead of grey-while-running.
        for module in self.settings.servers:
            if self.endpoint_running(module.key):
                self._log(
                    f"{module.name} is already running on "
                    f"{module.host}:{module.port} — showing green.")
        from .tray_ui import TrayUI
        self.tray = TrayUI(self)
        # tkinter root for settings dialogs (hidden until needed).
        # Main thread runs tkinter's mainloop; pystray runs detached.
        self._tk_root = tk.Tk()
        self._tk_root.withdraw()
        self.tray.run()
        # Steps 2–4 (v1.2.0, Windows only): ensure the Tailscale UI,
        # wait for the platform host IP, then auto-start the platform
        # server — on a background thread, so the tray stays usable
        # while it waits. On macOS there is no Tailscale UI to start
        # and no auto-start: every server stays OFF.
        if platform.system() == "Windows":
            threading.Thread(target=self._startup_sequence_windows,
                             daemon=True, name="startup-sequence").start()
        self._tk_root.mainloop()

    # -- v1.2.0 startup sequence (Windows only) ----------------------
    def _startup_sequence_windows(self) -> None:
        """Background thread (Windows only): after the tray is ready
        (run() already waited), ensure the Tailscale UI is running
        (launch it minimized if not), wait for the platform host IP
        to be assigned, then auto-start the platform server. Each
        step is logged. Never raises — every failure is logged and
        the thread just ends (the tray stays usable; the user can
        start the server manually from the menu)."""
        try:
            from .tailscale import ensure_tailscale_ui
            ok, message = ensure_tailscale_ui()
            self._log(f"[startup] {message}")
            if not ok:
                self._log(f"[startup] Continuing anyway — the platform server will only start once {self.settings.host} is assigned.")
        except Exception as e:
            self._log(f"[startup] Could not ensure the Tailscale UI: {e}")
        module = self._module(PLATFORM_KEY)
        if module is None:
            return
        try:
            from .hostip import wait_for_host_ip
            if not wait_for_host_ip(
                    module.host,
                    log=lambda m: self._log(f"[startup] {m}")):
                self._log(f"[startup] {module.host} did not become available — platform server not auto-started.")
                return
        except Exception as e:
            self._log(f"[startup] Could not wait for {module.host}: {e}")
            return
        self._autostart_platform_server()

    def _autostart_platform_server(self) -> None:
        """Auto-start the platform server once, at startup (Windows
        only, v1.2.0). Called from the background startup-sequence
        thread after the platform host IP is assigned. If the server
        is already running (or the endpoint answers), do nothing. If
        there is no token, log and do nothing — do NOT open Settings
        at boot. Other modules are never auto-started."""
        module = self._module(PLATFORM_KEY)
        controller = self.controllers.get(PLATFORM_KEY)
        if module is None or controller is None:
            return
        if self.module_running(PLATFORM_KEY):
            self._log(f"[startup] {module.name} is already running — not auto-starting.")
            return
        try:
            token = secrets.load_token_for(module.token_account)
        except Exception as e:
            self._log(f"[startup] Could not auto-start {module.name}: could not read the saved token: {e}")
            return
        if not token:
            self._log(f"[startup] Could not auto-start {module.name}: no token saved yet — start it from the tray menu after entering a token in Settings.")
            return
        ok, message = controller.start(token)
        token = ""  # noqa: F841 — explicit clearing of the local binding
        self._log(f"[startup] {message}")
        if not ok:
            self._log(f"[startup] ERROR: auto-start of {module.name} failed: {message}")
        self._refresh_tray()


def main() -> int:
    # Extend PATH first, before any server start or tool lookup: when
    # the app is launched from Finder / Applications it gets a minimal
    # GUI PATH without /opt/homebrew/bin, so uvx would not be found
    # (see pathfix.py). All entry points go through main().
    ensure_tool_path()
    # Single-instance guard (Windows, v1.2.1): a second launch exits
    # quietly instead of piling up tray icons (eight instances after
    # repeated double-clicks, Dec 2026). `mutex` stays alive in this
    # frame for the life of the app; closing it (process exit)
    # releases the mutex. On Unix the fcntl lock file below is the
    # guard instead.
    if platform.system() == "Windows":
        from .singleinstance import acquire_single_instance_mutex
        mutex = acquire_single_instance_mutex()
        if mutex is None:
            print(f"{APP_NAME} is already running.")
            return 0
    # Single-instance guard: a second launch just exits quietly.
    lock_path = config_dir() / ".lock"
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        import fcntl  # Unix only; on Windows the check below is skipped
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(f"{APP_NAME} is already running.")
            return 0
    except ImportError:
        # Windows: the named mutex above is the guard; the fcntl
        # lock file is Unix-only.
        pass
    except OSError:
        pass
    TrayApp().run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

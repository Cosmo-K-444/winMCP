"""Settings dialog (tkinter): one section per server module.

Each module gets a token input box (masked, with Show/Hide and a
per-module Copy button), host, port, and — for Ableton — the note that
Live must be running with the AbletonMCP control surface enabled.
The dialog never displays a saved token — each token field shows
empty with a hint "Token saved: Yes/No". Saving a new value replaces
the stored token for that module; leaving it blank keeps the existing
one. Saving an empty token when none is stored is allowed here, but
Start will refuse until a token is entered (see server.py).

Modal grab: the dialog holds a grab (grab_set) so it behaves as a
modal dialog. Opening an output window from here releases the grab
first — otherwise the output window is a sibling of this dialog and
the grab swallows all its clicks, so its X / Close button does
nothing (the log-window bug). Releasing the grab leaves the dialog
open and usable; it just stops being modal while the output window
is up.

Export: an "Export…" button writes ALL the app's info — every
module (name, kind, host, port), autostart, and the tokens — to a
JSON file the user picks (see export.py). The tokens are in that file
in plain text (they are normally held only in the Keychain/DPAPI);
the dialog warns about that after exporting. The export is built
from the dialog's current field values, so a fresh read of the file
matches what Settings shows.

Funnel module (Windows only): its section has labels and values
only — tool set, public port, Google client ID, Google client
secret (masked), allowed email, Gemini address and Google redirect
URI with Copy buttons, Reset sign-ins (confirmed), Show output,
Start/Stop. No helper text or explanations in the section; the
README carries the explanations.

Start/Stop: when the caller passes on_start_stop + is_running, each
module also gets a Start/Stop button that uses the same start/stop
path as the tray menu (same command, same env, same logging) and a
polling refresh keeps its label in sync with the tray menu state —
even if the server is started or stopped from the menu while this
dialog is open.
"""
from __future__ import annotations

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import __version__, autostart, secrets
from .clipboard import copy_text
from .config import APP_NAME, Settings
from .export import EXPORT_WARNING, build_export_data, write_export_file
from .importer import apply_import_data, read_import_file


def show_settings(parent, settings: Settings, on_saved, on_show_output=None,
                  on_start_stop=None, is_running=None,
                  on_reset_signins=None) -> None:
    win = tk.Toplevel(parent)
    win.title(f"{APP_NAME} — Settings")
    win.resizable(False, False)
    win.grab_set()

    # Per-module widgets, keyed by module key.
    token_vars: dict[str, tk.StringVar] = {}
    show_vars: dict[str, tk.BooleanVar] = {}
    host_vars: dict[str, tk.StringVar] = {}
    port_vars: dict[str, tk.StringVar] = {}
    token_entries: dict[str, ttk.Entry] = {}
    copy_statuses: dict[str, tk.StringVar] = {}
    token_saved: dict[str, bool] = {}
    hint_labels: dict[str, ttk.Label] = {}
    for module in settings.servers:
        try:
            token_saved[module.key] = secrets.has_token_for(module.token_account)
        except Exception:
            token_saved[module.key] = module.token_present
        token_vars[module.key] = tk.StringVar()
        show_vars[module.key] = tk.BooleanVar(value=False)
        host_vars[module.key] = tk.StringVar(value=module.host)
        port_vars[module.key] = tk.StringVar(value=str(module.port))
        copy_statuses[module.key] = tk.StringVar(value="")

    autostart_var = tk.BooleanVar(value=settings.autostart)

    # Funnel module fields (Windows only; empty on macOS).
    funnel_module = next((m for m in settings.servers
                          if m.kind == "funnel"), None)
    funnel_vars: dict[str, tk.StringVar] = {}
    funnel_hostname = None
    funnel_lookup_failed = False
    if funnel_module is not None:
        from .funnel import tailscale_hostname
        try:
            funnel_hostname = tailscale_hostname()
        except Exception:
            funnel_hostname = None
        funnel_lookup_failed = not funnel_hostname
        funnel_vars = {
            "tool_set": tk.StringVar(value=funnel_module.tool_set),
            "public_port": tk.StringVar(value=str(funnel_module.public_port)),
            "google_client_id": tk.StringVar(
                value=funnel_module.google_client_id),
            "google_client_secret": tk.StringVar(),
            "allowed_email": tk.StringVar(value=funnel_module.allowed_email),
            "gemini_address": tk.StringVar(),
            "google_redirect_uri": tk.StringVar(),
        }

    def refresh_funnel_addresses() -> None:
        if funnel_module is None:
            return
        from .funnel import gemini_address, google_redirect_uri
        try:
            public_port = int(funnel_vars["public_port"].get())
        except (TypeError, ValueError):
            public_port = funnel_module.public_port
        if funnel_hostname:
            funnel_vars["gemini_address"].set(
                gemini_address(funnel_hostname, public_port))
            funnel_vars["google_redirect_uri"].set(
                google_redirect_uri(funnel_hostname, public_port))
        else:
            funnel_vars["gemini_address"].set("")
            funnel_vars["google_redirect_uri"].set("")

    if funnel_module is not None:
        funnel_vars["public_port"].trace_add(
            "write", lambda *_a: refresh_funnel_addresses())
        refresh_funnel_addresses()

    def refresh_token_hints() -> None:
        """Re-read the secret store and update the per-module
        'Token saved' hints (used after an Import restores tokens)."""
        for module in settings.servers:
            try:
                saved = secrets.has_token_for(module.token_account)
            except Exception:
                saved = module.token_present
            token_saved[module.key] = saved
            label = hint_labels.get(module.key)
            if label is None:
                continue
            try:
                label.configure(text=(
                    "Token saved: Yes — leave blank to keep it." if saved else
                    "Token saved: No — enter the token first, then Start will work."))
            except tk.TclError:
                pass

    # Per-module Start/Stop buttons (Item 4). Kept in sync with the
    # tray menu by a polling refresh — the state can change from the
    # menu while this dialog is open.
    start_buttons: dict[str, ttk.Button] = {}

    def refresh_start_buttons() -> None:
        if on_start_stop is None or is_running is None:
            return
        for module in settings.servers:
            button = start_buttons.get(module.key)
            if button is None:
                continue
            try:
                state = is_running(module.key)
            except Exception:
                state = False
            try:
                if state == "starting":
                    # Labels only, no helper text: the button names
                    # the in-flight state and cannot be pressed
                    # again until it settles (v1.3.3).
                    button.configure(text=f"Starting {module.name}…",
                                     state="disabled")
                elif state:
                    button.configure(text=f"Stop {module.name}",
                                     state="normal")
                else:
                    button.configure(text=f"Start {module.name}",
                                     state="normal")
            except tk.TclError:
                pass

    def _poll_start_buttons() -> None:
        # Stop polling once the dialog is gone.
        try:
            if not win.winfo_exists():
                return
        except tk.TclError:
            return
        refresh_start_buttons()
        try:
            win.after(500, _poll_start_buttons)
        except tk.TclError:
            pass

    def _start_stop(module_key: str) -> None:
        if on_start_stop is not None:
            on_start_stop(module_key)
        # The state changes asynchronously (the start waits for the
        # endpoint); the polling refresh picks the new label up.
        win.after(500, refresh_start_buttons)

    def _export() -> None:
        # Build from the dialog's current field values, so a fresh
        # read of the file matches what Settings shows (an unsaved
        # host/port edit is exported as shown, not as last saved).
        modules_data: list[dict] = []
        for module in settings.servers:
            key = module.key
            host = host_vars[key].get().strip()
            if not host:
                messagebox.showerror("Export", f"Host for {module.name} cannot be empty.",
                                     parent=win)
                return
            try:
                port = int(port_vars[key].get().strip())
                if not 1 <= port <= 65535:
                    raise ValueError
            except ValueError:
                messagebox.showerror("Export",
                                     f"Port for {module.name} must be a number from 1 to 65535.",
                                     parent=win)
                return
            # Typed token if one was entered, else the saved token.
            token = token_vars[key].get().strip()
            if not token:
                try:
                    token = secrets.load_token_for(module.token_account) or ""
                except Exception:
                    token = ""
            entry = {
                "key": key, "name": module.name, "kind": module.kind,
                "host": host, "port": port,
                "token": token or None,
                "token_present": bool(token) or token_saved.get(key, False),
            }
            if module.kind == "funnel":
                from .funnel import GOOGLE_SECRET_ACCOUNT
                secret = funnel_vars["google_client_secret"].get().strip()
                if not secret:
                    try:
                        secret = secrets.load_token_for(
                            GOOGLE_SECRET_ACCOUNT) or ""
                    except Exception:
                        secret = ""
                try:
                    public_port = int(funnel_vars["public_port"].get())
                except (TypeError, ValueError):
                    public_port = module.public_port
                entry.update({
                    "tool_set": funnel_vars["tool_set"].get(),
                    "public_port": public_port,
                    "google_client_id":
                        funnel_vars["google_client_id"].get().strip(),
                    "allowed_email":
                        funnel_vars["allowed_email"].get().strip(),
                    "google_client_secret": secret or None,
                    "google_secret_present": bool(secret)
                        or module.google_secret_present,
                })
            modules_data.append(entry)
        data = build_export_data(APP_NAME, __version__, autostart_var.get(),
                                 modules_data)
        path = filedialog.asksaveasfilename(
            parent=win, title="Export settings",
            defaultextension=".json",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
            initialfile=f"{APP_NAME}-export.json")
        if not path:
            return  # user cancelled the picker; nothing is written
        try:
            write_export_file(path, data)
        except OSError as e:
            messagebox.showerror("Export", f"Could not write {path}: {e}",
                                 parent=win)
            return
        messagebox.showinfo(
            "Export",
            f"Exported settings to:\n{path}\n\n{EXPORT_WARNING}",
            parent=win)

    def _import() -> None:
        # Counterpart to Export: pick a file written by Export and
        # restore the app state from it — hosts, ports, autostart,
        # and the tokens (which go straight into the secret store,
        # never into a plain file). Applied + saved immediately, and
        # the dialog fields refresh to show the imported values.
        path = filedialog.askopenfilename(
            parent=win, title="Import settings",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")])
        if not path:
            return  # user cancelled the picker; nothing changes
        try:
            data = read_import_file(path)
        except (ValueError, OSError) as e:
            messagebox.showerror("Import", str(e), parent=win)
            return
        try:
            updated = apply_import_data(
                settings, data, secrets.save_token_for,
                autostart_setter=autostart.set_autostart)
        except Exception as e:  # token store / autostart failure: say so
            messagebox.showerror("Import", f"Could not apply the import: {e}",
                                 parent=win)
            return
        # Refresh the dialog fields to the imported values.
        for module in settings.servers:
            host_vars[module.key].set(module.host)
            port_vars[module.key].set(str(module.port))
        if funnel_module is not None:
            funnel_vars["tool_set"].set(funnel_module.tool_set)
            funnel_vars["public_port"].set(str(funnel_module.public_port))
            funnel_vars["google_client_id"].set(
                funnel_module.google_client_id)
            funnel_vars["allowed_email"].set(funnel_module.allowed_email)
            refresh_funnel_addresses()
        autostart_var.set(settings.autostart)
        refresh_token_hints()
        refresh_start_buttons()
        if not updated:
            messagebox.showinfo(
                "Import",
                f"Imported from:\n{path}\n\nNo servers in the file matched "
                "this app's modules — nothing was changed.",
                parent=win)
            return
        names = ", ".join(
            (settings.module(k).name if settings.module(k) is not None else k)
            for k in updated)
        messagebox.showinfo(
            "Import",
            f"Imported settings from:\n{path}\n\nUpdated: {names}.\n"
            "Tokens were moved into the secure store.",
            parent=win)
        on_saved(settings)

    frame = ttk.Frame(win, padding=16)
    frame.grid(row=0, column=0, sticky="nsew")

    row = 0

    def copy_token(module_key: str) -> None:
        # Prefer what is typed in the box (even if unsaved); otherwise
        # the saved token for that module. Works while masked.
        module = settings.module(module_key)
        if module is None:
            return
        token = token_vars[module_key].get().strip()
        if not token:
            try:
                token = secrets.load_token_for(module.token_account) or ""
            except Exception:
                token = ""
        if not token:
            messagebox.showinfo("Copy token", "No token to copy — enter one first.",
                                parent=win)
            return
        try:
            ok = copy_text(parent, token)
        finally:
            # Clear the temporary plaintext promptly; the entry itself
            # (the user's own field) is left untouched.
            token = ""
            del token
        if ok:
            copy_statuses[module_key].set("Copied.")
        else:
            messagebox.showerror("Copy token", "Could not copy to the clipboard.",
                                 parent=win)

    def _show_output(module_key: str) -> None:
        # Release the modal grab first: the output window is a sibling
        # of this dialog, and while this dialog holds the grab its
        # clicks are swallowed — its X / Close button would do nothing.
        try:
            win.grab_release()
        except Exception:
            pass
        if on_show_output is not None:
            on_show_output(module_key)

    def _copy_value(var) -> None:
        value = var.get().strip()
        if value:
            copy_text(parent, value)

    def _reset_signins() -> None:
        if on_reset_signins is None:
            return
        if not messagebox.askyesno(
                "Reset sign-ins",
                "Clear all Windows-MCP Funnel sign-ins?",
                parent=win):
            return
        ok, message = on_reset_signins()
        if ok:
            messagebox.showinfo("Reset sign-ins", message, parent=win)
        else:
            messagebox.showerror("Reset sign-ins", message, parent=win)

    for module in settings.servers:
        key = module.key
        if module.kind == "funnel":
            row = _funnel_section(frame, row, module, funnel_vars,
                                  show_vars, token_entries,
                                  on_show_output, _show_output,
                                  on_start_stop, is_running,
                                  start_buttons, _start_stop,
                                  _copy_value, _reset_signins)
            continue
        ttk.Label(frame, text=module.name,
                  font=("", 10, "bold")).grid(row=row, column=0, columnspan=3,
                                               sticky="w", pady=(0, 4) if row == 0 else (12, 4))
        row += 1
        ttk.Label(frame, text="Auth token").grid(row=row, column=0, sticky="w")
        entry = ttk.Entry(frame, textvariable=token_vars[key], show="*", width=36)
        entry.grid(row=row, column=1, sticky="ew", padx=(8, 0))
        token_entries[key] = entry
        ttk.Button(frame, text="Copy", width=6,
                   command=lambda k=key: copy_token(k)).grid(row=row, column=2, padx=(6, 0))
        row += 1
        hint = ("Token saved: Yes — leave blank to keep it." if token_saved[key] else
                "Token saved: No — enter the token first, then Start will work.")
        hint_labels[key] = ttk.Label(frame, text=hint, foreground="grey")
        hint_labels[key].grid(row=row, column=1, sticky="w", padx=(8, 0))
        ttk.Label(frame, textvariable=copy_statuses[key], foreground="green").grid(
            row=row, column=2, sticky="w", padx=(6, 0))
        row += 1
        ttk.Checkbutton(frame, text="Show token", variable=show_vars[key],
                        command=lambda k=key: token_entries[k].configure(
                            show="" if show_vars[k].get() else "*")).grid(
            row=row, column=1, sticky="w", padx=(8, 0))
        row += 1
        ttk.Label(frame, text="Host").grid(row=row, column=0, sticky="w", pady=(12, 0))
        ttk.Entry(frame, textvariable=host_vars[key], width=42).grid(
            row=row, column=1, sticky="ew", padx=(8, 0), pady=(12, 0))
        row += 1
        ttk.Label(frame, text="Port").grid(row=row, column=0, sticky="w")
        ttk.Entry(frame, textvariable=port_vars[key], width=42).grid(
            row=row, column=1, sticky="ew", padx=(8, 0))
        row += 1
        if module.note:
            ttk.Label(frame, text=module.note, foreground="grey",
                      wraplength=420, justify="left").grid(
                row=row, column=1, columnspan=2, sticky="w", padx=(8, 0), pady=(8, 0))
            row += 1
        if on_show_output is not None:
            ttk.Button(frame, text=f"Show {module.name} output…",
                       command=lambda k=key: _show_output(k)).grid(
                row=row, column=1, sticky="w", padx=(8, 0), pady=(8, 0))
            row += 1
        if on_start_stop is not None and is_running is not None:
            button = ttk.Button(frame, text=f"Start {module.name}",
                                command=lambda k=key: _start_stop(k))
            button.grid(row=row, column=1, sticky="w", padx=(8, 0), pady=(8, 0))
            start_buttons[key] = button
            row += 1

    ttk.Checkbutton(frame, text="Autostart tray app with Windows / macOS login",
                    variable=autostart_var).grid(row=row, column=1, sticky="w",
                                                 padx=(8, 0), pady=(12, 0))
    row += 1
    ttk.Label(frame,
              text="Autostart starts the tray app only. The MCP servers are\n"
                   "always OFF on startup — turn them on from the tray menu.",
              foreground="grey").grid(row=row, column=1, sticky="w", padx=(8, 0))
    row += 1
    ttk.Label(frame, text=f"{APP_NAME} {__version__}",
              foreground="grey").grid(row=row, column=1, sticky="w",
                                      padx=(8, 0), pady=(12, 0))
    row += 1

    def save():
        # Validate all modules first so a bad port in one does not
        # half-save the others.
        parsed: dict[str, tuple[str, int]] = {}
        for module in settings.servers:
            try:
                port = int(port_vars[module.key].get().strip())
                if not 1 <= port <= 65535:
                    raise ValueError
            except ValueError:
                messagebox.showerror("Settings",
                                     f"Port for {module.name} must be a number from 1 to 65535.",
                                     parent=win)
                return
            host = host_vars[module.key].get().strip()
            if not host:
                messagebox.showerror("Settings", f"Host for {module.name} cannot be empty.",
                                     parent=win)
                return
            parsed[module.key] = (host, port)
        if funnel_module is not None:
            email = funnel_vars["allowed_email"].get().strip()
            if email and ("@" not in email or "," in email
                          or any(c.isspace() for c in email)):
                messagebox.showerror(
                    "Settings",
                    "Allowed email must be one email address.",
                    parent=win)
                return
        try:
            for module in settings.servers:
                new_token = token_vars[module.key].get().strip()
                if new_token:
                    secrets.save_token_for(module.token_account, new_token)
                    module.token_present = True
                host, port = parsed[module.key]
                module.host = host
                module.port = port
            if funnel_module is not None:
                from .funnel import GOOGLE_SECRET_ACCOUNT
                funnel_module.tool_set = funnel_vars["tool_set"].get()
                try:
                    funnel_module.public_port = int(
                        funnel_vars["public_port"].get())
                except (TypeError, ValueError):
                    pass
                funnel_module.google_client_id = (
                    funnel_vars["google_client_id"].get().strip())
                funnel_module.allowed_email = (
                    funnel_vars["allowed_email"].get().strip())
                new_secret = (
                    funnel_vars["google_client_secret"].get().strip())
                if new_secret:
                    secrets.save_token_for(GOOGLE_SECRET_ACCOUNT, new_secret)
                    funnel_module.google_secret_present = True
            settings.autostart = autostart_var.get()
            settings.save()
            autostart.set_autostart(settings.autostart)
        except Exception as e:  # token store / autostart failure: say so, don't hide it
            messagebox.showerror("Settings", f"Could not save settings: {e}", parent=win)
            return
        on_saved(settings)
        win.destroy()

    buttons = ttk.Frame(frame)
    buttons.grid(row=row, column=1, sticky="e", pady=(12, 0))
    ttk.Button(buttons, text="Cancel", command=win.destroy).pack(side="left", padx=(0, 8))
    ttk.Button(buttons, text="Import…", command=_import).pack(side="left", padx=(0, 8))
    ttk.Button(buttons, text="Export…", command=_export).pack(side="left", padx=(0, 8))
    ttk.Button(buttons, text="Save", command=save).pack(side="left")
    # Focus the first module's token entry.
    if settings.servers:
        token_entries[settings.servers[0].key].focus_set()
    if on_start_stop is not None and is_running is not None:
        refresh_start_buttons()
        win.after(500, _poll_start_buttons)
    if funnel_lookup_failed:
        # Functional error report only; no helper text in the section.
        win.after(100, lambda: messagebox.showerror(
            "Windows-MCP Funnel",
            "Could not read this machine's Tailscale name. "
            "Gemini address and Google redirect URI are unavailable.",
            parent=win))
    win.wait_window()


def _funnel_section(frame, row, module, funnel_vars, show_vars,
                    token_entries, on_show_output, show_output,
                    on_start_stop, is_running, start_buttons,
                    start_stop, copy_value, reset_signins) -> int:
    """Windows-MCP Funnel Settings section. Labels and values only:
    no helper text, no explanations."""
    key = module.key
    ttk.Label(frame, text=module.name,
              font=("", 10, "bold")).grid(
        row=row, column=0, columnspan=3, sticky="w",
        pady=(0, 4) if row == 0 else (12, 4))
    row += 1
    ttk.Label(frame, text="Tool set").grid(row=row, column=0, sticky="w")
    tool_frame = ttk.Frame(frame)
    tool_frame.grid(row=row, column=1, sticky="w", padx=(8, 0))
    for tool_set in ("A", "B", "C"):
        ttk.Radiobutton(tool_frame, text=tool_set,
                        value=tool_set,
                        variable=funnel_vars["tool_set"]).pack(
            side="left", padx=(0, 12))
    row += 1
    ttk.Label(frame, text="Public port").grid(row=row, column=0, sticky="w")
    ttk.Combobox(frame, textvariable=funnel_vars["public_port"],
                 values=("443", "8443", "10000"), state="readonly",
                 width=10).grid(row=row, column=1, sticky="w", padx=(8, 0))
    row += 1
    ttk.Label(frame, text="Google client ID").grid(
        row=row, column=0, sticky="w")
    ttk.Entry(frame, textvariable=funnel_vars["google_client_id"],
              width=42).grid(row=row, column=1, sticky="ew", padx=(8, 0))
    row += 1
    ttk.Label(frame, text="Google client secret").grid(
        row=row, column=0, sticky="w")
    secret_entry = ttk.Entry(
        frame, textvariable=funnel_vars["google_client_secret"],
        show="*", width=42)
    secret_entry.grid(row=row, column=1, sticky="ew", padx=(8, 0))
    token_entries[key] = secret_entry
    row += 1
    ttk.Checkbutton(
        frame, text="Show",
        variable=show_vars[key],
        command=lambda: secret_entry.configure(
            show="" if show_vars[key].get() else "*")).grid(
        row=row, column=1, sticky="w", padx=(8, 0))
    row += 1
    ttk.Label(frame, text="Allowed email").grid(
        row=row, column=0, sticky="w")
    ttk.Entry(frame, textvariable=funnel_vars["allowed_email"],
              width=42).grid(row=row, column=1, sticky="ew", padx=(8, 0))
    row += 1
    ttk.Label(frame, text="Gemini address").grid(
        row=row, column=0, sticky="w")
    ttk.Entry(frame, textvariable=funnel_vars["gemini_address"],
              state="readonly", width=42).grid(
        row=row, column=1, sticky="ew", padx=(8, 0))
    ttk.Button(frame, text="Copy", width=6,
               command=lambda: copy_value(
                   funnel_vars["gemini_address"])).grid(
        row=row, column=2, padx=(6, 0))
    row += 1
    ttk.Label(frame, text="Google redirect URI").grid(
        row=row, column=0, sticky="w")
    ttk.Entry(frame, textvariable=funnel_vars["google_redirect_uri"],
              state="readonly", width=42).grid(
        row=row, column=1, sticky="ew", padx=(8, 0))
    ttk.Button(frame, text="Copy", width=6,
               command=lambda: copy_value(
                   funnel_vars["google_redirect_uri"])).grid(
        row=row, column=2, padx=(6, 0))
    row += 1
    ttk.Button(frame, text="Reset sign-ins",
               command=reset_signins).grid(
        row=row, column=1, sticky="w", padx=(8, 0), pady=(8, 0))
    row += 1
    if on_show_output is not None:
        ttk.Button(frame, text=f"Show {module.name} output…",
                   command=lambda: show_output(key)).grid(
            row=row, column=1, sticky="w", padx=(8, 0), pady=(8, 0))
        row += 1
    if on_start_stop is not None and is_running is not None:
        button = ttk.Button(frame, text=f"Start {module.name}",
                            command=lambda: start_stop(key))
        button.grid(row=row, column=1, sticky="w", padx=(8, 0),
                    pady=(8, 0))
        start_buttons[key] = button
        row += 1
    return row

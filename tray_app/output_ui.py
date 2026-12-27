"""MCP output window: live server stdout/stderr, tailed from the log.

The server subprocess's stdout/stderr are drained by server.py into
the tray log file (lines prefixed "[server]"), and this window tails
that same file — so what it shows is real output, not a placeholder.
It never receives, displays, or logs the token: the token is passed
to the server only via an environment variable, never on the command
line, so it cannot appear in the server's output.

Features: scrollable text, auto-scroll to latest (on by default),
Clear (clears the display only — the log file is kept) and Close.
One window per log file; re-opening brings the existing one forward.
"""
from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import ttk

from .config import APP_NAME

POLL_MS = 500
TAIL_BYTES = 65536

_open_windows: dict[str, tk.Toplevel] = {}


def read_new_lines(path: Path, offset: int) -> tuple[list[str], int]:
    """Read lines appended to `path` since `offset`.

    Returns (lines, new_offset). If the file shrank (truncated /
    rotated), restarts from the start. Pure function — unit-tested.
    """
    try:
        size = path.stat().st_size
    except OSError:
        return [], offset
    if size < offset:
        offset = 0
    try:
        with path.open("rb") as f:
            f.seek(offset)
            data = f.read()
    except OSError:
        return [], offset
    text = data.decode("utf-8", errors="replace")
    lines = text.splitlines()
    return lines, size


def tail_lines(path: Path, max_bytes: int = TAIL_BYTES) -> tuple[list[str], int]:
    """Last lines of the file (up to max_bytes), plus the offset to
    continue tailing from. Used so a freshly opened window is not empty
    when the server already ran."""
    try:
        size = path.stat().st_size
    except OSError:
        return [], 0
    start = max(0, size - max_bytes)
    try:
        with path.open("rb") as f:
            f.seek(start)
            data = f.read()
    except OSError:
        return [], size
    text = data.decode("utf-8", errors="replace")
    if start:
        # Drop the first partial line.
        text = text.split("\n", 1)[-1] if "\n" in text else ""
    return text.splitlines(), size


def show_output_window(parent: tk.Tk, log_path: Path, title: str | None = None) -> tk.Toplevel:
    key = str(log_path)
    existing = _open_windows.get(key)
    if existing is not None:
        try:
            if existing.winfo_exists():
                existing.lift()
                existing.focus_set()
                return existing
        except tk.TclError:
            pass
        _open_windows.pop(key, None)

    win = tk.Toplevel(parent)
    win.title(title or f"{APP_NAME} — MCP output")
    win.geometry("800x450")
    _open_windows[key] = win

    frame = ttk.Frame(win, padding=8)
    frame.pack(fill="both", expand=True)

    text = tk.Text(frame, wrap="none", state="disabled",
                   font=("Consolas", 10) if __import__("platform").system() == "Windows"
                   else ("Menlo", 11))
    vscroll = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
    hscroll = ttk.Scrollbar(frame, orient="horizontal", command=text.xview)
    text.configure(yscrollcommand=vscroll.set, xscrollcommand=hscroll.set)
    text.grid(row=0, column=0, sticky="nsew")
    vscroll.grid(row=0, column=1, sticky="ns")
    hscroll.grid(row=1, column=0, sticky="ew")
    frame.rowconfigure(0, weight=1)
    frame.columnconfigure(0, weight=1)

    auto_scroll = tk.BooleanVar(value=True)
    offset = {"value": 0}

    def append_lines(lines: list[str]) -> None:
        if not lines:
            return
        text.configure(state="normal")
        for line in lines:
            text.insert("end", line + "\n")
        text.configure(state="disabled")
        if auto_scroll.get():
            text.see("end")

    # Initial tail so the window is not empty when the server ran before.
    initial, offset["value"] = tail_lines(log_path)
    if not initial:
        append_lines(["(No output yet — start the server from the tray menu.)"])
    else:
        append_lines(initial)

    def poll() -> None:
        if not win.winfo_exists():
            return
        lines, new_offset = read_new_lines(log_path, offset["value"])
        offset["value"] = new_offset
        append_lines(lines)
        win.after(POLL_MS, poll)

    def clear_display() -> None:
        text.configure(state="normal")
        text.delete("1.0", "end")
        text.configure(state="disabled")
        # Skip to end-of-file so cleared lines do not reappear.
        try:
            offset["value"] = log_path.stat().st_size
        except OSError:
            pass

    def close() -> None:
        _open_windows.pop(key, None)
        win.destroy()

    win.protocol("WM_DELETE_WINDOW", close)

    controls = ttk.Frame(frame)
    controls.grid(row=2, column=0, columnspan=2, sticky="e", pady=(8, 0))
    ttk.Checkbutton(controls, text="Auto-scroll", variable=auto_scroll).pack(
        side="left", padx=(0, 12))
    ttk.Button(controls, text="Clear", command=clear_display).pack(
        side="left", padx=(0, 8))
    ttk.Button(controls, text="Close", command=close).pack(side="left")

    win.after(POLL_MS, poll)
    return win

#!/usr/bin/env python3
"""Launch winMCP / MacMCP (Windows + macOS). No console window on Windows
when launched via run-tray.pyw / the PyInstaller exe; on macOS run
with python3 — the tray icon appears in the menu bar.

Server is OFF by default on every launch. Turn it on from the tray.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from tray_app.app import main

if __name__ == "__main__":
    raise SystemExit(main())

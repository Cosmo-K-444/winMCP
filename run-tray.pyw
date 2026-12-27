#!/usr/bin/env python3
"""Windows no-console entry point — same as run-tray.py, but .pyw
means pythonw.exe runs it with no console window.

Do NOT use runpy.run_path here: in a PyInstaller bundle the loose
run-tray.py source file does not exist (it is inside the archive),
so run_path fails with "Failed to execute script 'run-tray': can't
find '_main_' module". A plain import works frozen and from source.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from tray_app.app import main

if __name__ == "__main__":
    raise SystemExit(main())

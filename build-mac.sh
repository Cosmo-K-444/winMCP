#!/bin/bash
# Build the macOS app with PyInstaller. Run on the Mac.
# Produces dist/MacMCP.app (one .app bundle, no console).
# Requires: Python 3.11+ (Homebrew, with tkinter) and uv.
# The brew Python blocks plain `pip install` (PEP 668, externally
# managed), so build inside a uv venv - same route as the Windows
# build. Icon: assets/macmcp-icon.icns (Pulse app icon, shared with
# winMCP).
set -euo pipefail
cd "$(dirname "$0")"

if ! command -v uv >/dev/null 2>&1; then
    echo "uv is required to build (it provides Python + pip). Install uv first: brew install uv"
    exit 1
fi
if [ ! -x ".venv/bin/python" ]; then
    uv venv .venv
fi
uv pip install --python .venv/bin/python pyinstaller pystray Pillow
.venv/bin/python -m PyInstaller --noconfirm --clean --windowed \
    --name "MacMCP" \
    --icon "assets/macmcp-icon.icns" \
    --hidden-import tray_app.secrets_windows \
    --hidden-import tray_app.secrets_macos \
    run-tray.py

echo "Built: $PWD/dist/MacMCP.app"
echo "Smoke test: open it once - the menu-bar icon should appear grey (servers OFF)."
echo "Grant Accessibility + Screen Recording to the app / Python / uv"
echo "in System Settings > Privacy & Security before first Start."

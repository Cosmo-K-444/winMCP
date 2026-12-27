#!/bin/bash
# Install MacMCP on macOS. Run on the Mac.
#   1. Copies dist/MacMCP.app to /Applications/MacMCP.app
#   2. Optionally enables autostart (LaunchAgent for the tray app
#      only - the macOS-MCP server stays OFF on startup).
# Usage:
#   bash install-macos.sh            # install only
#   bash install-macos.sh --autostart
set -euo pipefail
cd "$(dirname "$0")"

APP="dist/MacMCP.app"
if [ ! -d "$APP" ]; then
    echo "dist/MacMCP.app not found - run bash build-mac.sh first."
    exit 1
fi
cp -R "$APP" "/Applications/MacMCP.app"
echo "Installed: /Applications/MacMCP.app"

if [ "${1:-}" = "--autostart" ]; then
    PLIST="$HOME/Library/LaunchAgents/com.macmcp.app.plist"
    mkdir -p "$HOME/Library/LaunchAgents"
    cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.macmcp.app</string>
  <key>ProgramArguments</key>
  <array>
    <string>/Applications/MacMCP.app/Contents/MacOS/MacMCP</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><false/>
</dict>
</plist>
EOF
    launchctl load -w "$PLIST"
    echo "Autostart enabled: $PLIST"
    echo "The tray app will start at login. The macOS-MCP server stays OFF until you turn it on from the menu bar."
else
    echo "Autostart not enabled. Open the app manually, or tick 'Autostart with login' in the tray menu."
fi
echo "First run: click the menu-bar icon > Settings, enter your token, Save. Then Start server."
echo "Also set the Host in Settings to this Mac's Tailscale IP if Muse should reach it remotely"
echo "(run: tailscale ip -4). Default host is 127.0.0.1 (local only)."

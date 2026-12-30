# winMCP / MacMCP

A lightweight system-tray / menu-bar launcher for Windows-MCP (Windows)
and macOS-MCP (macOS) — the same codebase on both platforms. No
Electron, no heavy framework: Python + pystray + Pillow for the icon,
tkinter for the dialogs.

It is a launcher/wrapper only. It does not change Windows-MCP,
macOS-MCP, or mcp-server-ableton-live themselves.

## What it does

- Sits in the system tray (Windows) or menu bar (macOS). Icon **grey**
  when no server is running, **green** when any server is running.
  The icon is a Pulse mark (green heartbeat line on a dark navy
  rounded square when running, flat grey line on the same square when
  stopped) — the state is in the **shape**, not just the colour, so it
  reads in the macOS menu bar's monochrome rendering.
- **Modular: one tray app, several server modules.** Each module has
  its own name, launch command, host, port, token, and output log.
  The tray menu has per-server **Start / Stop**, per-module
  **Copy \<name\> token** (greyed out when that module has no token
  saved), and per-server **Show \<name\> output**. The menu header
  shows the app name + version (e.g. `MacMCP 1.1.0`), disabled.
  Modules shipped: the platform server (Windows-MCP / macOS-MCP),
  **Ableton MCP** (see below), **Resona MCP** (macOS only, see
  below), and **Windows-MCP Funnel** (Windows only, see below). Settings also has a **Start / Stop button per module**,
  using the same start/stop path as the tray menu, and a polling
  refresh keeps its label in sync with the menu state. The Start /
  Stop state reflects the real state: if a server is already running
  (started by another tray instance or manually), the menu and
  Settings show Stop / "running" instead of offering Start — the
  server process is found by probing its endpoint, and Stop kills
  the listening process even when this tray did not start it.
  Settings also shows the app version at the bottom of the dialog.
- **Export… button in Settings:** writes ALL the app's info to a
  JSON file you pick — every module (name, kind, host, port),
  autostart, and the tokens. The tokens are in that file **in plain
  text** (they are normally held only in the Keychain/DPAPI), so the
  file carries a warning and the dialog repeats it after exporting.
  Keep the file somewhere safe and delete it when you are done. The
  export is built from what Settings currently shows, so a fresh
  read of the file matches the dialog. **Import…** (next to Export)
  reads such a file back in and restores hosts, ports, autostart,
  and the tokens (tokens go straight into the Keychain/DPAPI, never
  into a plain file) — for moving a setup to another machine or
  restoring after a reinstall.
- **No console window on Windows:** a server is started in a hidden
  console, so neither it nor anything it spawns (uvx → uv / python)
  pops a terminal window.
- **Icon resilience:** a watchdog re-asserts the tray icon every
  30 s (Windows sometimes drops a tray icon without an Explorer
  restart), and on Windows a TaskbarCreated listener re-adds it when
  Explorer restarts. At startup the tray waits until the desktop is
  ready (interactive session + Explorer's notification area) before
  creating the icon — at login the shell can lag boot by ~20 s (the
  ROG boots into the Xbox experience first), and an icon created too
  early is lost. At startup the tray probes each module's
  endpoint and shows green if a server is already running. Icon
  create/remove events are logged, so the next disappearance leaves
  evidence.

## Default OFF — the fixed rule

**When the tray app starts — at login via autostart, or launched
manually — EVERY MCP server is always OFF.** The icon starts grey.
The user turns each server on manually from the tray menu each time
they want it. There is no "remember last state", no "auto-start server"
option, and no setting to change this. The tooltip/status on launch
says so: "Stopped (servers OFF by default)". (A server started
outside the tray is detected by the startup probe and shown green —
that is reporting, not auto-starting.)

Autostart is for the **tray app only**, never for the servers. Quitting
the tray app stops all servers too, so a server cannot be left
running with its off-switch gone.

## What each module controls

| Module | Server | Launch command (token via env var, see below) |
|---|---|---|
| Platform (Windows) | Windows-MCP (CursorTouch) | `uvx --python 3.14 windows-mcp@0.9.1 serve --transport streamable-http --host <PC Tailscale IP> --port 8082` |
| Platform (macOS) | macOS-MCP (CursorTouch, `MacOS-MCP`) | `uvx macos-mcp serve --transport streamable-http --host <Mac Tailscale IP> --port 8082` |
| Ableton MCP | mcp-server-ableton-live 1.8.1 via mcp-proxy | `mcp-proxy --transport streamablehttp --port 8083 --host <Tailscale IP> -- uvx mcp-server-ableton-live@1.8.1` |
| Resona MCP (macOS only) | `resona-lab mcp` 1.0.2 via mcp-proxy | `mcp-proxy --transport streamablehttp --port 8084 --host <Tailscale IP> -- /Applications/ResonaLab.app/Contents/MacOS/resona-lab mcp` |
| Windows-MCP Funnel (Windows only) | second Windows-MCP behind sigbit/mcp-auth-proxy, published by Tailscale Funnel | backend `uvx --python 3.14 windows-mcp@0.9.1 serve --transport streamable-http --host 127.0.0.1 --port 8086`; proxy `mcp-auth-proxy.exe http://127.0.0.1:8086` (all settings via env vars) |

- Windows host default is `127.0.0.1` (local only), port `8082`. To
  reach the PC remotely, change Host in Settings to the PC's
  Tailscale IP (run `tailscale ip -4` on the PC).
  The Ableton module on Windows defaults to the same host, port `8083`.
- macOS host default is `127.0.0.1` (local only). To let Muse reach
  the Mac remotely, change Host in Settings to the Mac's Tailscale IP
  (run `tailscale ip -4` on the Mac).
  The Ableton module on Mac defaults to the platform server's host.
  Port default `8082` for the platform server, `8083` for Ableton, so
  the two do not clash; change them in Settings if taken.
- **Ableton MCP needs Ableton Live running** with the AbletonMCP
  control surface enabled — the proxy talks to Live's Remote Script
  on port 9877 and hangs without it. Stopping Ableton MCP kills the
  whole process tree (a stale proxy once held port 8083 and the
  restart failed with WinError 10048 — closing a window is not
  enough).
- **Resona MCP (macOS only)** needs Resona Lab installed
  (`/Applications/ResonaLab.app`) — the server is the `resona-lab`
  binary inside it, exposed over HTTP via mcp-proxy on port `8084`.
  The SDK is bundled at
  `/Applications/ResonaLab.app/Contents/Resources/sdk`. There is no
  Windows equivalent, so the module is not offered on Windows at
  all. Like Ableton it is a stdio server behind mcp-proxy, so it
  uses the same env var name `MCP_PROXY_AUTH_TOKEN` — but each
  proxy process has its own environment, so the same name carries a
  different token per module, and the stored tokens are separate
  accounts (`ableton-mcp-auth-token` / `resona-mcp-auth-token`).
- **PATH fix:** the app extends its own PATH at startup (before any
  server start) with `/opt/homebrew/bin`, `/usr/local/bin`,
  `/opt/local/bin`, `~/.local/bin`, `~/.cargo/bin`, so `uvx` /
  `mcp-proxy` are found even when the app is launched from Finder /
  Applications with macOS's minimal GUI PATH. (Before this fix,
  launching from Finder failed with "uvx was not found on PATH" —
  the earlier build only worked because it was launched from
  Terminal, inheriting the shell's PATH.) On Windows this is a
  no-op.
- macOS-MCP needs Python 3.11+ and `uv`; `uvx` manages the server's
  Python. It also needs **Accessibility** and **Screen Recording**
  permissions (System Settings → Privacy & Security) for the app /
  Python / `uv` — since v0.3.10 it prompts on first start.
- Upstream versions checked 4 Dec 2026: Windows-MCP README
  (commit 294555ca), MacOS-MCP README (commit 43af521b).

## Windows-MCP Funnel (Windows only, v1.3.0; capture fix v1.3.1)

v1.3.5 pins the Windows-MCP package: both Windows instances (the
platform server and the Funnel backend) launch
`windows-mcp@0.9.1` instead of unpinned `windows-mcp`, so `uvx`
reuses its cached environment on Start instead of re-resolving the
newest release and rebuilding ("Installed 83 packages") every
time, and an upstream release cannot change behaviour silently.
Upgrading is an explicit edit of `WINDOWS_MCP_PACKAGE` in
`tray_app/server.py`. macOS-MCP stays unpinned.

v1.3.4 fixes probe log spam: the background endpoint-state probe
is a plain TCP connect instead of an unauthenticated HTTP request
every 0.5 s, so servers no longer log a 401 line twice a second.
UI state semantics: listening on the port reads as up; startup and
health checks still require a real HTTP answer.

v1.3.3 fixes the 29 Dec 2026 double-start: Start is serialized
with a starting state on the Settings button and tray menu, so a
second press during startup launches nothing; the backend wait is
120 s, covering cold `uvx` package installs (83 packages, about
35 s observed) instead of failing while the backend is still
coming up; teardown kills the whole backend/proxy process tree
and verifies ports 8085/8086 actually free; and an untracked
backend holding port 8086 shows as Stop in Settings and the tray,
which clears it, instead of Start refusing with no remedy. The
same start serialization applies to every module.

v1.3.2 fixes tray/Settings slowness: endpoint state is probed on
background threads and cached, instead of probing on the UI thread
on every Settings poll (a stopped module whose address drops the
connection froze the window for the full 1 s probe timeout each
poll). Start/Stop labels may lag reality by about a second.

v1.3.1 fixes Tailscale CLI output capture on Windows: output is
captured through temporary files, not pipes (pipe capture returned
empty output on Windows, leaving the Gemini address and Google
redirect URI fields blank). A failed Tailscale name lookup in
Settings now shows a plain error report instead of silent empty
fields.

A second Windows-MCP instance for Gemini, reached through Tailscale
Funnel with OAuth 2.1 authentication:

- **Path:** Gemini → Tailscale Funnel (public HTTPS) →
  `sigbit/mcp-auth-proxy` on `127.0.0.1:8085` → second Windows-MCP
  on `127.0.0.1:8086`. The existing Windows-MCP on port 8082 and
  Ableton MCP on port 8083 are unchanged, and both Windows-MCP
  instances may run and be used at the same time (mouse/keyboard
  input interleaves if both act in the same seconds; there is no
  blocking between them).
- **Sign-in:** Google login through mcp-auth-proxy. Google proves
  who the user is; the proxy is the OAuth 2.1 server facing Gemini
  and refuses every Google account except the one allowed email in
  Settings. The proxy injects a separate internal backend token
  when forwarding to port 8086, so port 8086 cannot be used
  directly by another local process, and the port 8082 token does
  not work on the Funnel path. Gemini's OAuth token is never passed
  through to Windows-MCP.
- **The proxy is a separate pinned binary**, `mcp-auth-proxy.exe`
  (sigbit/mcp-auth-proxy 2.11.5, Windows amd64), installed beside
  `winMCP.exe` by the installer. It has no tray icon or window of
  its own; winMCP starts, stops, configures, and shows output for
  it as one module. The binary is SHA-256 checked at build time,
  at install time, and at every Start; a mismatch refuses Start.
  winMCP never downloads or updates it at Start.
- **Manual start only.** Off every time winMCP starts, never
  auto-started, no remembered state. One Start brings up the
  backend, then the proxy, proves both answer locally (backend on
  8086, proxy OAuth challenge on 8085), and only then enables
  Funnel. One Stop turns Funnel off first, then stops the proxy,
  then the backend. Quitting winMCP stops all three. If the proxy
  crashes while the module is on, the module goes down, the crash
  is reported in the tray and log, and it is never auto-restarted.
- **Settings** (labels and values only; explanations live here):
  - **Tool set** A, B, or C. A is the default: all 21 Windows-MCP
    tools, including PowerShell and Registry. B: 19 tools, all
    except PowerShell and Registry (FileSystem and Process remain).
    C: 14 desktop tools — Screenshot, Snapshot, DisplayInventory,
    Click, Type, Scroll, Move, Shortcut, MultiSelect, MultiEdit,
    Wait, WaitFor, App, ControlStatus.
  - **Public port** 443, 8443, or 10000 (the three ports Tailscale
    Funnel allows). Default 8443, keeping 443 free; switch to 443
    in Settings if Gemini rejects a non-standard port.
  - **Google client ID**, **Google client secret** (masked, stored
    in DPAPI, passed by environment variable only), and
    **Allowed email** (one address, configurable).
  - **Gemini address** and **Google redirect URI**, with Copy
    buttons, both following the chosen public port. The redirect
    URI is `https://<machine>.<tailnet>.ts.net[:port]/.auth/google/callback`
    (callback path verified from the mcp-auth-proxy 2.11.5 source).
  - **Reset sign-ins** clears the proxy OAuth state and revokes
    every issued token. It asks for confirmation, never runs by
    itself, and the module must be stopped first.
  - Tool set, public port, and allowed email changes apply on the
    next start, never to a running instance. After a port change,
    enter the new Gemini address in Gemini, update the Google
    redirect URI, and sign in again.
- **Google setup (account owner, in Google Cloud Console):**
  Google Auth Platform → Clients → Create Client → Web
  application, with the Google redirect URI from Settings as an
  authorised redirect URI, and the allowed email as a test user
  while the app is in Testing. Google shows the client ID and
  secret once, in the creation dialog; paste both into Settings.
  Gemini never sees either value.
- **Tailnet setup:** MagicDNS and HTTPS certificates enabled, and
  the `funnel` node attribute granted to the machine in tailnet
  policy. If the chosen public port already has a Serve or Funnel
  mapping, Start stops and reports it; it never silently switches
  to another port. Stop removes only this module's mapping, never
  `funnel reset`.
- **Export** includes the Google client secret and the internal
  backend token, like the other module tokens, in the plain-text
  export file with its warning. Live OAuth sign-in state is never
  exported; an imported machine signs in again.
- **OAuth state** lives in `%APPDATA%\WindowsMCP-Tray\funnel-auth\`,
  so Gemini stays signed in across stop and start.


## Token storage — never plain text

Tokens are stored **per module**, in the same secure store
(service name `MCP-Tray` — unchanged, so saved tokens survive
upgrades):

- **Windows:** DPAPI via `CryptProtectData` / `CryptUnprotectData`
  (stdlib `ctypes` only), per Windows user. Encrypted blobs in
  `%APPDATA%\WindowsMCP-Tray\`: `token.dpapi` (platform server),
  `token.ableton-mcp-auth-token.dpapi` (Ableton MCP). Only
  decryptable by the same user on the same machine — not portable.
  (Resona is macOS-only, so there is no Resona DPAPI file.)
- **macOS:** macOS Keychain generic password (`security` CLI,
  service `MCP-Tray`), per macOS user. Account `mcp-auth-token`
  (platform server), `ableton-mcp-auth-token` (Ableton MCP),
  `resona-mcp-auth-token` (Resona MCP).
  First save may show a Keychain consent prompt — approve it once.
- Non-secret settings (per-module host, port, token-present flag,
  autostart) live in `config.json` next to it:
  Windows `%APPDATA%\WindowsMCP-Tray\config.json`,
  macOS `~/Library/Application Support/MCP-Tray/config.json`.
  The token itself is never in that file, never in the log, never in
  a filename. Old single-server `config.json` files migrate
  automatically (host/port/token move onto the platform module).
- If you save an empty token, Start refuses with "enter a token
  first". If the stored token cannot be read, Start reports the error
  instead of starting unauthenticated.

## Auth: env var, not the command line

Checked upstream before hard-coding `--auth-key` (task requirement):

- Windows-MCP supports `auth_key` in `~/.windows-mcp/config.toml`
  **and** the env var `WINDOWS_MCP_AUTH_KEY` ("Alternative to
  `--auth-key` CLI flag"). macOS-MCP is the same:
  `~/.macos-mcp/config.toml` `auth_key`, and `MACOS_MCP_AUTH_KEY`.
- mcp-proxy supports the env var `MCP_PROXY_AUTH_TOKEN` (upstream
  README: "Prefer the environment variable because local process
  tools may show command-line arguments"). The Ableton **and**
  Resona modules both use that name — it is the name mcp-proxy
  reads, so there is no other name to use. Each proxy process gets
  its own environment, so the same name carries a different token
  per module; the stored tokens are separate accounts (see above).
  Neither module passes `--auth-bearer-token`.
- This app uses the **env var**, passed only in the server
  subprocess's environment. It does **not** use `--auth-key` /
  `--auth-bearer-token` (the token would be visible in Task Manager /
  Activity Monitor / `ps`) and it does **not** write `auth_key` into
  `config.toml` (that file would hold the token in plain text).
  The one deliberate exception is the **Export… button** in
  Settings, which writes the tokens to a JSON file **in plain text**
  at the user's request — that file is the user's responsibility
  (keep it safe, delete it when done); the tokens are never logged
  and the export writes only to the path the user picks.
- Honest limit: an env var is still visible to the same user via
  process inspection tools that can read another process's
  environment, and to anything running as that user. It is not
  visible in a plain `ps` / Task Manager command-line listing, which
  is the exposure `--auth-key` would have had.

## Autostart (tray app only)

- **Windows:** toggling Autostart on creates a shortcut
  `winMCP.lnk` in the user's Startup folder (`shell:startup`);
  toggling off deletes it.
- **macOS:** toggling on writes a LaunchAgent plist
  `~/Library/LaunchAgents/com.macmcp.app.plist` and loads it with
  `launchctl`; toggling off unloads and deletes it. (This is a
  different plist from macOS-MCP's own
  `com.macos-mcp.server.plist` — do not use `macos-mcp install`,
  which would auto-start the *server*.)
- Either way the tray app starts at login; the server stays OFF.

## Install / run

Prerequisites on each machine: `uv` installed, and the server
packages reachable via `uvx` (first Start downloads them). The
build scripts create their own uv venv — do **not** use plain
`pip install` (the Homebrew Python on the Mac blocks it outright,
PEP 668 externally-managed; the PC's only Python is uv-managed
with no pip).

### Windows

```powershell
# Build the exe (on the PC):
powershell -ExecutionPolicy Bypass -File .\build-exe.ps1
# → dist\winMCP.exe

# Install to C:\Program Files (elevated PowerShell):
powershell -ExecutionPolicy Bypass -File .\install-windows.ps1 -Autostart
# → C:\Program Files\winMCP\winMCP.exe
#   (without -Autostart, autostart stays off; tick it in the tray menu later)
```

Or run from source without building:
```powershell
uv venv .venv
uv pip install --python .venv\Scripts\python.exe -r requirements.txt
.venv\Scripts\pythonw.exe run-tray.pyw
```

### macOS

```bash
# Build the .app (on the Mac):
bash build-mac.sh
# → dist/MacMCP.app

# Install:
bash install-macos.sh --autostart
# → /Applications/MacMCP.app (+ LaunchAgent if --autostart)
```

Or run from source without building:
```bash
uv venv .venv
uv pip install --python .venv/bin/python -r requirements.txt
.venv/bin/python run-tray.py
# Note: macOS system Python 3 may lack tkinter — use the Homebrew
# Python (`brew install python python-tk@3.15`) if the Settings dialog fails.
```

### First run (both platforms)

1. Start the tray app — icon appears **grey, servers OFF**.
2. Right-click / click the icon → **Settings…**
3. Enter each module's auth token in its token box, set the Host
   to the machine's Tailscale IP if Muse should reach it remotely,
   tick **Autostart** if you want the tray app at login, **Save**.
4. **Start \<name\>** from the tray menu for each server you want.
   Icon turns green when any server is running. (Settings has the
   same Start / Stop button per module, if you prefer it there.)
5. **Show \<name\> output** to watch a server's log live;
   **Stop \<name\>** when done. Quit stops all servers too.
   For Ableton MCP, start Ableton Live first (AbletonMCP control
   surface enabled) — the proxy hangs without it. For Resona MCP,
   Resona Lab must be installed.
6. **Export…** in Settings writes everything (modules, autostart,
   tokens) to a JSON file you pick — the tokens in that file are
   plain text, so keep it safe and delete it when done.

## Where things live

| | Windows | macOS |
|---|---|---|
| Config (no token) | `%APPDATA%\WindowsMCP-Tray\config.json` | `~/Library/Application Support/MCP-Tray/config.json` |
| Encrypted tokens | `%APPDATA%\WindowsMCP-Tray\token.dpapi` + `token.ableton-mcp-auth-token.dpapi` | Login Keychain, service `MCP-Tray`, accounts `mcp-auth-token` + `ableton-mcp-auth-token` + `resona-mcp-auth-token` |
| Log (incl. server output) | `%APPDATA%\WindowsMCP-Tray\tray.log` | `~/Library/Logs/MCP-Tray/tray.log` |
| Per-server logs | `%APPDATA%\WindowsMCP-Tray\server-platform.log`, `server-ableton.log` | `~/Library/Logs/MCP-Tray/server-platform.log`, `server-ableton.log`, `server-resona.log` |
| Autostart | Startup folder `winMCP.lnk` | `~/Library/LaunchAgents/com.macmcp.app.plist` |
| Install | `C:\Program Files\winMCP\winMCP.exe` + `mcp-auth-proxy.exe` beside it | `/Applications/MacMCP.app` |
| Funnel OAuth state | `%APPDATA%\WindowsMCP-Tray\funnel-auth\` | — (Windows only) |

## Honest limits

- **Verified here (Linux VM):** 159 unit tests pass (`python3 -m
  unittest discover -s tests`, 0 skipped under Xvfb; 11 skipped
  without a display): the Funnel module (defaults and saved merge,
  tool sets A/B/C, addresses for ports 443/8443/10000, proxy env
  and command with no secret on the command line, pinned-binary
  SHA-256 refusal, Tailscale status parsing, Start/Stop ordering,
  public-port-taken refusal, backend/proxy local-check failure
  never enabling Funnel, settings snapshot on Stop, proxy crash
  leaving the module down with no restart, Reset sign-ins, secrets
  absent from logs, Export/Import round-trip with the Google
  client secret and internal token included and no OAuth state,
  and the real Settings dialog under Xvfb showing the Funnel
  section with labels and values only), plus config
  round-trip + legacy migration, modular server list (Resona on
  macOS, hidden on Windows), command building with no token on the
  command line (platform + Ableton + Resona, `MCP_PROXY_AUTH_TOKEN`
  env, separate stored tokens per proxy module), probe 401 = up,
  port-in-use refusal, empty-token refusal, stop() tree-kill
  escalation, per-module secret isolation (3 accounts), Mac plist
  label, default-off invariant, log tailing, clipboard via a fake
  root, Pulse icon pixel shapes, menu structure (name+version
  header, per-server Start/Stop, per-module Copy-token labelling +
  grey-out, per-server Show output, Resona menu items when the
  module is present), the log-window close fix (real tkinter under
  Xvfb: opening output from Settings releases the grab and the
  output window's Close button works), the Export (data round-trip,
  tokens included, only the picked path written, no logging; dialog
  button writes a file matching the dialog, bad port writes
  nothing), the PATH fix (extra dirs added in order, idempotent,
  no-op on Windows, `find_tool` resolves via the extended PATH, and
  `main()` calls it before any server can start), and the Settings
  Start/Stop buttons (label follows running state via polling,
  callback per module, `toggle_server` uses the same start/stop
  path as the tray menu). A smoke check with the real pystray
  (Xvfb) builds the menu and constructs the icon, and exercises the
  Settings Export + Start/Stop buttons. The pinned
  mcp-auth-proxy 2.11.5 Windows binary was downloaded and its
  SHA-256 verified against the release digest, and the Linux build
  of the same version was run locally against a fake backend:
  discovery documents, a `registration_endpoint`, the 401 OAuth
  challenge on `/mcp`, and the Google redirect to
  `/.auth/google/callback` all answered as configured. DPAPI,
  Keychain, the real tray icon behaviour, actually launching
  `windows-mcp` / `macos-mcp` / `mcp-proxy` / `resona-lab`, real
  Tailscale Funnel, real Google sign-in, and real Gemini sign-in
  **cannot** be tested on Linux — no Windows, no macOS, no GUI
  here. Gemini accepting public port 8443 is unproven; the port is
  configurable for exactly that case.
- **Must be tested on real machines:** first launch + token
  entry per module (including Resona), Start/Stop + icon shape
  change, Show output showing real server lines per server, Copy
  token pasting the right module's token, autostart at login (tray
  appears, servers still OFF), Ableton MCP start/stop with Live
  running (and that Stop frees port 8083), Resona MCP start/stop
  with Resona Lab installed (and that Stop frees port 8084),
  launching MacMCP from Finder and starting a server without
  Terminal (the PATH fix), the Export button writing a JSON file
  that reads back as the dialog shows, the Settings Start/Stop
  buttons starting and stopping the same servers as the tray menu,
  the watchdog bringing a dropped icon back, and on the Mac the
  Accessibility/Screen Recording prompts and the Tailscale host.
  The Windows exe must be built on the PC (`build-exe.ps1`) — it
  cannot be built on Linux — and the TaskbarCreated listener is
  Windows-only and untestable here.
- Token is DPAPI/Keychain-encrypted per user, not portable to
  another user/machine; re-enter it there. The Export file is the
  one deliberate exception: it holds the tokens in plain text, so
  keep it safe and delete it when done.
- If the port is already in use, Start refuses with a clear error
  instead of pretending to run. If the server exits immediately,
  Start reports its exit code and points at the log.
- Probing: an unauthenticated GET to `/mcp` returning 401 proves
  Windows-MCP is up (verified behaviour in earlier sessions).
  macOS-MCP is expected to answer the same way; that specific
  response was **not** verified — if it answers differently, the
  tray still reports "process started" and the output window shows
  the real log.
- `uvx` must be on PATH for the tray app's subprocess; the app now
  extends its own PATH at startup with the usual install locations
  (see above), so launching from Finder works. The first Start may
  take a minute while `uvx` downloads the server package.
- The tray app is a launcher: it does not add, remove, or change
  any Windows-MCP / macOS-MCP / Ableton MCP / Resona MCP tool.

## Files

- `run-tray.py` / `run-tray.pyw` — entry points (`.pyw` = no console on Windows; plain import, no `runpy` — the PyInstaller exe failed with "can't find '_main_'" when the entry point used `runpy.run_path`)
- `tray_app/app.py` — controller (one ServerController per module), logging, default-off rule, startup probe, PATH fix at startup, Settings Start/Stop toggle
- `tray_app/modules.py` — ModuleSpec, platform/Ableton/Resona/Funnel defaults, config merge (Resona is macOS-only, Funnel is Windows-only)
- `tray_app/funnel.py` — Windows-MCP Funnel controller: backend + pinned mcp-auth-proxy + Tailscale Funnel, tool sets, addresses, guard register behaviour
- `tray_app/server.py` — start/stop/probe, env-var auth, whole-tree stop, hidden console on Windows, stop of externally-started servers by port
- `tray_app/pathfix.py` — extend PATH at startup so uvx / mcp-proxy are found when launched from Finder
- `tray_app/export.py` — Export all settings (incl. tokens, plain text) to a user-picked JSON file
- `tray_app/importer.py` — Import a file written by Export (validates, restores hosts/ports/autostart, tokens into the secret store)
- `tray_app/secrets.py`, `secrets_windows.py` (DPAPI), `secrets_macos.py` (Keychain) — per-module accounts
- `tray_app/config.py` — non-secret settings (servers list, legacy migration)
- `tray_app/tray_ui.py` — pystray Pulse icon + menu, watchdog, TaskbarCreated hookup, wait for the desktop shell before creating the icon
- `tray_app/taskbar.py` — Windows-only TaskbarCreated listener (ctypes) + interactive-session / tray-window readiness checks
- `tray_app/settings_ui.py` — Settings dialog (per-module token, Copy, host/port, autostart; grab-release fix for the output window; Export… / Import… buttons; per-module Start/Stop buttons; version shown at the bottom)
- `tray_app/output_ui.py` — "Show MCP output" live log window (per-server title)
- `tray_app/clipboard.py` — clipboard (tkinter, `clip` / `pbcopy` fallback)
- `tray_app/autostart.py` — Startup shortcut / LaunchAgent plist (removes stale pre-rename shortcuts)
- `assets/` — Pulse app icon master (`macmcp-icon.png`), `.icns`, `.ico`, `make_icons.py`
- `tests/test_tray_app.py`, `tests/test_funnel.py` — unit tests (Linux-verifiable parts)
- `build-exe.ps1`, `install-windows.ps1`, `build-mac.sh`, `install-macos.sh`

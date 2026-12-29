"""Windows-MCP Funnel module (Windows only, v1.3.0).

Gemini -> Tailscale Funnel (public HTTPS, port 443/8443/10000,
default 8443) -> sigbit/mcp-auth-proxy on 127.0.0.1:8085 ->
second Windows-MCP on 127.0.0.1:8086.

mcp-auth-proxy is a separate pinned binary installed beside
winMCP.exe. It is the OAuth 2.1 server facing Gemini; Google login
only proves who the user is, and the proxy checks the Google email
against the one allowed email. The proxy injects the internal
backend token (PROXY_BEARER_TOKEN) when forwarding to port 8086;
that token is separate from the port 8082 token and Gemini never
receives it. PROXY_FORWARD_AUTHORIZATION stays off, so Gemini's
OAuth token is never passed through to Windows-MCP.

Verified against sigbit/mcp-auth-proxy v2.11.5 source and the
running binary (27 Dec 2026):
  - Google callback path: /.auth/google/callback
    (pkg/auth/auth.go GoogleCallbackEndpoint; the Google redirect
    URI is <external URL>/.auth/google/callback).
  - Env vars: LISTEN, NO_AUTO_TLS, EXTERNAL_URL, DATA_PATH,
    GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, GOOGLE_ALLOWED_USERS,
    PROXY_BEARER_TOKEN, PROXY_FORWARD_AUTHORIZATION,
    TRUSTED_PROXIES (CIDR form, e.g. 127.0.0.1/32).
  - Backend is the positional argument: an http(s) URL selects the
    transparent backend and the path is proxied as-is (/mcp stays
    /mcp).
  - NO_AUTO_TLS=true + LISTEN=127.0.0.1:8085 serves plain HTTP on
    loopback only; Tailscale Funnel terminates the public TLS.
  - Discovery: /.well-known/oauth-protected-resource and
    /.well-known/oauth-authorization-server (with a
    registration_endpoint); /mcp without a token answers 401 with a
    WWW-Authenticate challenge.
  - OAuth state lives under DATA_PATH (db, secret, private_key.pem).

Guard register: see the plan document. In short: manual start
only; loopback only; internal backend token; chosen public port
already taken stops Start with a plain report and no silent
fallback; settings changes apply on the next start (Start snapshots
the settings, Stop uses the snapshot); pinned binary SHA-256 check
refuses Start on mismatch, no silent download or update; Reset
sign-ins is manual and confirmed in Settings; Funnel is enabled
only after the backend and the proxy OAuth challenge answer
locally; a proxy crash leaves the module down, reported, never
auto-restarted. No blocking between this instance and port 8082.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from .modules import FUNNEL_KEY, ModuleSpec
from .server import (ServerController, probe_running,
                     stop_external_listener,
                     windows_hidden_console_kwargs)

FUNNEL_PROXY_HOST = "127.0.0.1"
FUNNEL_PROXY_PORT = 8085
FUNNEL_BACKEND_HOST = "127.0.0.1"
FUNNEL_BACKEND_PORT = 8086

PUBLIC_PORTS = (443, 8443, 10000)
DEFAULT_PUBLIC_PORT = 8443

# Pinned mcp-auth-proxy release. The Windows amd64 asset of this
# release; the SHA-256 is the digest published with the release and
# was verified against the downloaded asset on 27 Dec 2026.
PROXY_VERSION = "2.11.5"
PROXY_BINARY_NAME = "mcp-auth-proxy.exe"
PROXY_ASSET_NAME = "mcp-auth-proxy-windows-amd64.exe"
PROXY_SHA256 = "7fdbed7e1fece8849102514b59aef78fb9111a2c1dd1eef4809dbfd23ee78665"
PROXY_DOWNLOAD_URL = (
    "https://github.com/sigbit/mcp-auth-proxy/releases/download/"
    f"v{PROXY_VERSION}/{PROXY_ASSET_NAME}"
)

GOOGLE_CALLBACK_PATH = "/.auth/google/callback"
GOOGLE_SECRET_ACCOUNT = "funnel-google-client-secret"
# The module's token_account holds the internal backend token.
INTERNAL_TOKEN_ACCOUNT = "funnel-internal-token"

# Tool sets. Set A is every tool (no selection env vars). Set B
# excludes PowerShell and Registry. Set C is the desktop set.
ALL_TOOLS = [
    "Screenshot", "Snapshot", "Scrape", "DisplayInventory",
    "Click", "Type", "Scroll", "Move", "Shortcut", "MultiSelect",
    "MultiEdit", "Wait", "WaitFor", "App", "PowerShell",
    "FileSystem", "Registry", "Process", "Clipboard",
    "Notification", "ControlStatus",
]
TOOL_SETS = ("A", "B", "C")
DEFAULT_TOOL_SET = "A"
SET_B_EXCLUDED = ["PowerShell", "Registry"]
SET_C_TOOLS = [
    "Screenshot", "Snapshot", "DisplayInventory", "Click", "Type",
    "Scroll", "Move", "Shortcut", "MultiSelect", "MultiEdit",
    "Wait", "WaitFor", "App", "ControlStatus",
]

# Proxy OAuth-challenge wait. The backend wait is
# server.START_TIMEOUT_SECONDS (120 s, covers cold uvx installs).
START_TIMEOUT_SECONDS = 30.0
PROBE_INTERVAL_SECONDS = 0.5
STOP_TIMEOUT_SECONDS = 5.0

TAILSCALE_EXE_WINDOWS = r"C:\Program Files\Tailscale\tailscale.exe"


def tool_env(tool_set: str) -> dict:
    """Environment for the second Windows-MCP instance's tool set.
    Set A: no selection (all 21 tools). Set B:
    WINDOWS_MCP_EXCLUDE_TOOLS. Set C: WINDOWS_MCP_TOOLS."""
    if tool_set == "B":
        return {"WINDOWS_MCP_EXCLUDE_TOOLS": ",".join(SET_B_EXCLUDED)}
    if tool_set == "C":
        return {"WINDOWS_MCP_TOOLS": ",".join(SET_C_TOOLS)}
    return {}


def external_url(hostname: str, public_port: int) -> str:
    if int(public_port) == 443:
        return f"https://{hostname}"
    return f"https://{hostname}:{int(public_port)}"


def gemini_address(hostname: str, public_port: int) -> str:
    return external_url(hostname, public_port) + "/mcp"


def google_redirect_uri(hostname: str, public_port: int) -> str:
    return external_url(hostname, public_port) + GOOGLE_CALLBACK_PATH


def proxy_env(module: ModuleSpec, google_client_secret: str,
              internal_token: str, hostname: str) -> dict:
    """Environment for mcp-auth-proxy. Secrets travel here only,
    never on the command line."""
    env = dict(os.environ)
    env.update({
        "LISTEN": f"{FUNNEL_PROXY_HOST}:{FUNNEL_PROXY_PORT}",
        "NO_AUTO_TLS": "true",
        "EXTERNAL_URL": external_url(hostname, module.public_port),
        "GOOGLE_CLIENT_ID": module.google_client_id,
        "GOOGLE_CLIENT_SECRET": google_client_secret,
        "GOOGLE_ALLOWED_USERS": module.allowed_email,
        "PROXY_BEARER_TOKEN": internal_token,
        "PROXY_FORWARD_AUTHORIZATION": "false",
        "TRUSTED_PROXIES": "127.0.0.1/32",
    })
    return env


def proxy_command(binary: str | Path) -> list[str]:
    """mcp-auth-proxy command: the backend URL is the positional
    argument (transparent backend, /mcp proxied as-is). No secret
    is on this command line."""
    return [str(binary), f"http://{FUNNEL_BACKEND_HOST}:{FUNNEL_BACKEND_PORT}"]


def proxy_binary_candidates() -> list[Path]:
    """Where the pinned binary lives: beside winMCP.exe when
    installed/frozen; beside the source tree (or in dist/) when
    running from source."""
    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).resolve().parent / PROXY_BINARY_NAME)
    here = Path(__file__).resolve().parent.parent
    candidates.append(here / PROXY_BINARY_NAME)
    candidates.append(here / "dist" / PROXY_BINARY_NAME)
    candidates.append(Path.cwd() / PROXY_BINARY_NAME)
    return candidates


def find_proxy_binary() -> Path | None:
    for candidate in proxy_binary_candidates():
        if candidate.is_file():
            return candidate
    return None


def verify_proxy_binary(path: str | Path | None) -> tuple[bool, str]:
    """SHA-256 check of the pinned binary. A mismatch refuses Start
    (guard 11); nothing is downloaded or updated here."""
    if path is None:
        return False, (
            f"{PROXY_BINARY_NAME} was not found beside winMCP.exe. "
            "Reinstall winMCP so the pinned mcp-auth-proxy "
            f"{PROXY_VERSION} binary is installed with it.")
    try:
        digest = hashlib.sha256()
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError as e:
        return False, f"Could not read {PROXY_BINARY_NAME}: {e}"
    if digest.hexdigest() != PROXY_SHA256:
        return False, (
            f"{PROXY_BINARY_NAME} does not match the pinned "
            f"mcp-auth-proxy {PROXY_VERSION} SHA-256. "
            "Start refused; reinstall winMCP.")
    return True, f"mcp-auth-proxy {PROXY_VERSION} verified."


def funnel_data_path() -> Path:
    from .config import config_dir
    return config_dir() / "funnel-auth"


def tailscale_exe() -> str:
    found = shutil.which("tailscale")
    if found:
        return found
    if platform.system() == "Windows" and Path(TAILSCALE_EXE_WINDOWS).is_file():
        return TAILSCALE_EXE_WINDOWS
    return "tailscale"


def _default_runner(cmd: list[str]) -> tuple[int, str, str]:
    """Run a Tailscale CLI command and capture its output.

    On Windows the output goes to temporary files, not pipes:
    capturing the Tailscale CLI through a Python subprocess pipe
    returns exit code 0 with empty stdout on the PC (proven
    27 Dec 2026), while redirecting stdout to a file captures the
    full output. Same timeout and return shape either way."""
    if platform.system() == "Windows":
        return _run_windows_file_capture(cmd)
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        return out.returncode, out.stdout or "", out.stderr or ""
    except FileNotFoundError:
        return 127, "", f"{cmd[0]} not found"
    except subprocess.TimeoutExpired:
        return 124, "", f"{cmd[0]} timed out"
    except OSError as e:
        return 1, "", str(e)


def _run_windows_file_capture(cmd: list[str]) -> tuple[int, str, str]:
    with tempfile.TemporaryFile(mode="w+b") as stdout_file, \
            tempfile.TemporaryFile(mode="w+b") as stderr_file:
        try:
            out = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=stdout_file,
                stderr=stderr_file,
                timeout=30,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            returncode = out.returncode
        except FileNotFoundError:
            return 127, "", f"{cmd[0]} not found"
        except subprocess.TimeoutExpired:
            return 124, "", f"{cmd[0]} timed out"
        except OSError as e:
            return 1, "", str(e)
        stdout_file.seek(0)
        stderr_file.seek(0)
        stdout = stdout_file.read().decode("utf-8", errors="replace")
        stderr = stderr_file.read().decode("utf-8", errors="replace")
        return returncode, stdout, stderr


def parse_tailscale_hostname(status_json: str) -> str | None:
    """Self.DNSName from `tailscale status --json`, without the
    trailing dot."""
    try:
        data = json.loads(status_json)
        name = data["Self"]["DNSName"]
    except (ValueError, KeyError, TypeError):
        return None
    if not isinstance(name, str):
        return None
    name = name.strip().rstrip(".")
    return name or None


def tailscale_hostname(runner=None) -> str | None:
    runner = runner or _default_runner
    rc, out, _err = runner([tailscale_exe(), "status", "--json"])
    if rc != 0:
        return None
    return parse_tailscale_hostname(out)


def funnel_status_command() -> list[str]:
    return [tailscale_exe(), "funnel", "status", "--json"]


def funnel_on_command(public_port: int) -> list[str]:
    return [tailscale_exe(), "funnel", "--bg",
            f"--https={int(public_port)}",
            f"http://{FUNNEL_PROXY_HOST}:{FUNNEL_PROXY_PORT}"]


def funnel_off_command(public_port: int) -> list[str]:
    # Removes only this listener's root route. Never `funnel reset`:
    # that would clear every Serve/Funnel mapping on the machine.
    return [tailscale_exe(), "funnel", f"--https={int(public_port)}",
            "--set-path=/", "off"]


def parse_funnel_status(status_json: str, public_port: int,
                        hostname: str | None = None) -> dict:
    """Read `tailscale funnel status --json` for one public port.

    Returns {"taken": bool, "ours": bool, "detail": str}. `taken`
    means a Serve/Funnel listener already exists on the port and is
    not exactly this module's mapping; `ours` means the mapping is
    exactly Funnel -> http://127.0.0.1:8085 on this port."""
    ours_target = f"http://{FUNNEL_PROXY_HOST}:{FUNNEL_PROXY_PORT}"
    try:
        data = json.loads(status_json) if status_json.strip() else {}
    except ValueError:
        return {"taken": False, "ours": False,
                "detail": "Funnel status could not be read."}
    if not isinstance(data, dict):
        data = {}
    tcp = data.get("TCP") or {}
    web = data.get("Web") or {}
    allow = data.get("AllowFunnel") or {}
    port_key = str(int(public_port))
    listener = tcp.get(port_key) if isinstance(tcp, dict) else None
    handlers: dict = {}
    funnel_on = False
    if isinstance(web, dict):
        for host_key, entry in web.items():
            if not isinstance(entry, dict):
                continue
            if host_key == hostname or host_key.endswith(f":{port_key}"):
                found = entry.get("Handlers") or {}
                if isinstance(found, dict):
                    handlers.update(found)
    if isinstance(allow, dict):
        for host_key, enabled in allow.items():
            if enabled and (host_key == hostname
                            or host_key.endswith(f":{port_key}")):
                funnel_on = True
    root = handlers.get("/") or {}
    proxy_target = root.get("Proxy") if isinstance(root, dict) else None
    ours = bool(funnel_on and proxy_target == ours_target)
    taken = bool((listener or handlers) and not ours)
    detail = ""
    if taken:
        detail = (f"Public port {port_key} is already used by another "
                  "Serve or Funnel mapping")
        if proxy_target:
            detail += f" ({proxy_target})"
        detail += "."
    return {"taken": taken, "ours": ours, "detail": detail}


def probe_proxy_oauth(host: str = FUNNEL_PROXY_HOST,
                      port: int = FUNNEL_PROXY_PORT,
                      timeout: float = 3.0) -> bool:
    """True if the proxy answers its OAuth challenge locally:
    /mcp without a token returns 401 with a WWW-Authenticate
    header, and the protected-resource metadata answers."""
    try:
        urllib.request.urlopen(
            f"http://{host}:{port}/.well-known/oauth-protected-resource",
            timeout=timeout).read()
    except Exception:
        return False
    try:
        urllib.request.urlopen(f"http://{host}:{port}/mcp", timeout=timeout)
        return False  # no challenge: auth is not enforced
    except urllib.error.HTTPError as e:
        return e.code == 401 and bool(e.headers.get("WWW-Authenticate"))
    except Exception:
        return False


class FunnelController:
    """Start/stop the Funnel module: backend, proxy, Funnel.

    Same start/stop/is_running shape as ServerController so the
    tray, Settings, and quit paths treat it as one module. Start
    snapshots the module settings; Stop uses the snapshot, so a
    settings change while running applies on the next start only.
    """

    def __init__(self, module: ModuleSpec, log, log_file: Path | None = None,
                 runner=None, popen=None, binary_path=None,
                 data_path: Path | None = None, on_state_change=None,
                 backend_controller=None):
        self.module = module
        self._log = log
        self._log_file = log_file
        self._runner = runner or _default_runner
        self._popen = popen or subprocess.Popen
        self._binary_path = binary_path  # None: resolve at Start
        self._data_path = data_path or funnel_data_path()
        self._on_state_change = on_state_change
        self._backend = backend_controller
        self._proxy_proc: subprocess.Popen | None = None
        self._running = False
        self._starting = False
        self._stopping = False
        self._snapshot: dict | None = None
        self._secrets: list[str] = []
        self._lock = threading.Lock()
        # Start/stop serialization (v1.3.3): one operation at a
        # time. A second Start during startup is reported, never
        # launched (29 Dec 2026 double-start bind error); Stop
        # waits for an in-flight Start to finish.
        self._op_lock = threading.Lock()

    # -- state ---------------------------------------------------------
    @property
    def is_running(self) -> bool:
        with self._lock:
            return bool(self._running
                        and self._proxy_proc is not None
                        and self._proxy_proc.poll() is None)

    @property
    def is_starting(self) -> bool:
        with self._lock:
            return self._starting

    @property
    def is_external_running(self) -> bool:
        """True if the backend or proxy port answers while this
        controller is off and not starting: an untracked process
        holds 8086/8085 (29 Dec 2026 orphaned backend). The UI
        shows Stop for this state, and stop() clears it."""
        if self.is_running or self.is_starting:
            return False
        return (probe_running(FUNNEL_BACKEND_HOST, FUNNEL_BACKEND_PORT,
                              timeout=1.0)
                or probe_running(FUNNEL_PROXY_HOST, FUNNEL_PROXY_PORT,
                                 timeout=1.0))

    def _notify_state(self) -> None:
        if self._on_state_change is not None:
            try:
                self._on_state_change()
            except Exception:
                pass

    # -- start ---------------------------------------------------------
    def start(self, google_client_secret: str,
              internal_token: str) -> tuple[bool, str]:
        if not self._op_lock.acquire(blocking=False):
            return False, "Windows-MCP Funnel is already starting."
        with self._lock:
            self._starting = True
        self._notify_state()
        try:
            return self._start(google_client_secret, internal_token)
        finally:
            with self._lock:
                self._starting = False
            self._op_lock.release()
            self._notify_state()

    def _start(self, google_client_secret: str,
               internal_token: str) -> tuple[bool, str]:
        module = self.module
        if self.is_running:
            return True, "Windows-MCP Funnel is already running."
        if not module.google_client_id.strip():
            return False, ("No Google client ID saved yet — open "
                           "Settings and enter it first.")
        if not google_client_secret:
            return False, ("No Google client secret saved yet — open "
                           "Settings and enter it first.")
        if not module.allowed_email.strip():
            return False, ("No allowed email saved yet — open "
                           "Settings and enter it first.")
        if not internal_token:
            return False, "No internal backend token — Start refused."
        binary = self._binary_path or find_proxy_binary()
        ok, message = verify_proxy_binary(binary)
        if not ok:
            return False, message
        if probe_running(FUNNEL_BACKEND_HOST, FUNNEL_BACKEND_PORT, timeout=1.0):
            return False, (f"Port {FUNNEL_BACKEND_PORT} is already in use "
                           f"on {FUNNEL_BACKEND_HOST} — an untracked "
                           "backend is holding it. Use Stop "
                           "Windows-MCP Funnel to clear it, then Start.")
        if probe_running(FUNNEL_PROXY_HOST, FUNNEL_PROXY_PORT, timeout=1.0):
            return False, (f"Port {FUNNEL_PROXY_PORT} is already in use "
                           f"on {FUNNEL_PROXY_HOST} — an untracked "
                           "proxy is holding it. Use Stop "
                           "Windows-MCP Funnel to clear it, then Start.")
        hostname = tailscale_hostname(self._runner)
        if not hostname:
            return False, ("Could not read this machine's Tailscale "
                           "name — is Tailscale running and connected?")
        rc, out, err = self._runner(funnel_status_command())
        if rc != 0:
            return False, ("Could not read Tailscale Funnel status: "
                           f"{(err or out).strip() or 'tailscale command failed'}")
        status = parse_funnel_status(out, module.public_port, hostname)
        if status["taken"]:
            return False, status["detail"] + " Start refused."

        snapshot = {
            "tool_set": module.tool_set,
            "public_port": int(module.public_port),
            "hostname": hostname,
        }
        self._secrets = [s for s in (google_client_secret, internal_token) if s]
        with self._lock:
            self._stopping = False
            self._snapshot = snapshot

        # 1. Backend: second Windows-MCP on loopback, internal token.
        self._backend = ServerController(
            module, self._log, log_file=self._log_file,
            extra_env=tool_env(module.tool_set))
        ok, message = self._backend.start(internal_token)
        if not ok or not probe_running(FUNNEL_BACKEND_HOST,
                                       FUNNEL_BACKEND_PORT, timeout=2.0):
            self._teardown()
            return False, (f"Windows-MCP Funnel backend did not come up "
                           f"on {FUNNEL_BACKEND_HOST}:{FUNNEL_BACKEND_PORT}. "
                           f"{message} Funnel was not enabled.")

        # 2. Proxy: pinned binary, loopback, Google login.
        env = proxy_env(module, google_client_secret, internal_token, hostname)
        env["DATA_PATH"] = str(self._data_path)
        try:
            self._data_path.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            self._teardown()
            return False, f"Could not create {self._data_path}: {e}"
        self._log(f"Starting mcp-auth-proxy {PROXY_VERSION} on "
                  f"{FUNNEL_PROXY_HOST}:{FUNNEL_PROXY_PORT} …")
        try:
            kwargs: dict = {
                "env": env,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.STDOUT,
                "text": True,
            }
            if platform.system() == "Windows":
                kwargs.update(windows_hidden_console_kwargs())
            else:
                kwargs["start_new_session"] = True
            proc = self._popen(proxy_command(binary), **kwargs)
        except OSError as e:
            self._teardown()
            return False, f"Could not start mcp-auth-proxy: {e} Funnel was not enabled."
        with self._lock:
            self._proxy_proc = proc
        threading.Thread(target=self._drain_proxy_output, args=(proc,),
                         daemon=True).start()
        deadline = time.time() + START_TIMEOUT_SECONDS
        proxy_ok = False
        while time.time() < deadline:
            if proc.poll() is not None:
                break
            if probe_proxy_oauth(timeout=2.0):
                proxy_ok = True
                break
            time.sleep(PROBE_INTERVAL_SECONDS)
        if not proxy_ok:
            self._teardown()
            return False, ("mcp-auth-proxy did not answer its OAuth "
                           f"challenge on {FUNNEL_PROXY_HOST}:"
                           f"{FUNNEL_PROXY_PORT}. Funnel was not enabled.")

        # 3. Funnel: only after both local checks pass (guard 13).
        rc, out, err = self._runner(funnel_on_command(snapshot["public_port"]))
        if rc != 0:
            self._teardown()
            return False, ("Could not enable Tailscale Funnel on public "
                           f"port {snapshot['public_port']}: "
                           f"{(err or out).strip() or 'tailscale command failed'}")
        rc, out, _err = self._runner(funnel_status_command())
        status = parse_funnel_status(out, snapshot["public_port"], hostname)
        if rc != 0 or not status["ours"]:
            self._teardown()
            return False, ("Tailscale Funnel did not confirm the mapping "
                           f"on public port {snapshot['public_port']}. "
                           "The module was stopped again.")
        with self._lock:
            self._running = True
        address = gemini_address(hostname, snapshot["public_port"])
        self._log(f"Windows-MCP Funnel is running: {address}")
        self._notify_state()
        return True, f"Windows-MCP Funnel is running: {address}"

    # -- stop ----------------------------------------------------------
    def stop(self) -> tuple[bool, str]:
        # Serialized with Start (v1.3.3).
        with self._op_lock:
            return self._stop()

    def _stop(self) -> tuple[bool, str]:
        with self._lock:
            snapshot = self._snapshot
            was_running = self._running or self._proxy_proc is not None
            self._stopping = True
            self._running = False
            backend = self._backend
        if not was_running and backend is None:
            # Untracked backend/proxy holding 8086/8085 (v1.3.3):
            # Stop is the remedy the UI offers for that state, so
            # it must clear the ports and any Funnel mapping
            # instead of reporting "not running".
            if self.is_external_running:
                return self._stop_untracked()
            return True, "Windows-MCP Funnel is not running."
        self._teardown(snapshot=snapshot)
        self._log("Windows-MCP Funnel stopped.")
        self._notify_state()
        return True, "Windows-MCP Funnel stopped."

    def _stop_untracked(self) -> tuple[bool, str]:
        self._log("Windows-MCP Funnel backend or proxy was started "
                  "outside this tray — stopping it …")
        rc, out, err = self._runner(
            funnel_off_command(int(self.module.public_port)))
        if rc != 0:
            self._log("ERROR: Could not turn Tailscale Funnel off on "
                      f"public port {self.module.public_port}: "
                      f"{(err or out).strip() or 'tailscale command failed'}")
        ok = True
        for host, port in ((FUNNEL_PROXY_HOST, FUNNEL_PROXY_PORT),
                           (FUNNEL_BACKEND_HOST, FUNNEL_BACKEND_PORT)):
            if probe_running(host, port, timeout=1.0):
                port_ok, message = stop_external_listener(host, port)
                self._log(message)
                ok = ok and port_ok
        # Verify both ports are actually free before reporting.
        deadline = time.time() + STOP_TIMEOUT_SECONDS
        while time.time() < deadline and (
                probe_running(FUNNEL_BACKEND_HOST, FUNNEL_BACKEND_PORT,
                              timeout=1.0)
                or probe_running(FUNNEL_PROXY_HOST, FUNNEL_PROXY_PORT,
                                 timeout=1.0)):
            time.sleep(0.25)
        if (probe_running(FUNNEL_BACKEND_HOST, FUNNEL_BACKEND_PORT,
                          timeout=1.0)
                or probe_running(FUNNEL_PROXY_HOST, FUNNEL_PROXY_PORT,
                                 timeout=1.0)):
            ok = False
        self._notify_state()
        if not ok:
            return False, ("Could not stop the untracked Windows-MCP "
                           "Funnel backend or proxy — a port still answers.")
        self._log("Windows-MCP Funnel stopped.")
        return True, "Windows-MCP Funnel stopped."

    def _teardown(self, snapshot: dict | None = None) -> None:
        """Funnel off first, then proxy, then backend. Used by Stop
        and by every Start failure path."""
        with self._lock:
            snapshot = snapshot or self._snapshot
            self._stopping = True
            self._running = False
            proc = self._proxy_proc
            self._proxy_proc = None
            backend = self._backend
            self._backend = None
        if snapshot is not None:
            rc, out, err = self._runner(
                funnel_off_command(snapshot["public_port"]))
            if rc != 0:
                self._log("ERROR: Could not turn Tailscale Funnel off on "
                          f"public port {snapshot['public_port']}: "
                          f"{(err or out).strip() or 'tailscale command failed'}")
        if proc is not None and proc.poll() is None:
            self._terminate(proc)
            try:
                proc.wait(timeout=STOP_TIMEOUT_SECONDS)
            except subprocess.TimeoutExpired:
                self._kill(proc)
                try:
                    proc.wait(timeout=STOP_TIMEOUT_SECONDS)
                except subprocess.TimeoutExpired:
                    pass
        if backend is not None:
            # ServerController.stop kills the whole backend tree
            # and verifies port 8086 frees (v1.3.3).
            backend.stop()
        # Verify both ports freed; clear any surviving listener
        # tree by port instead of leaving an orphan behind.
        for host, port in ((FUNNEL_PROXY_HOST, FUNNEL_PROXY_PORT),
                           (FUNNEL_BACKEND_HOST, FUNNEL_BACKEND_PORT)):
            if probe_running(host, port, timeout=1.0):
                self._log(f"ERROR: {host}:{port} still answers after "
                          "Windows-MCP Funnel teardown — stopping the "
                          "remaining listener …")
                _ok, message = stop_external_listener(host, port)
                self._log(message)
        self._secrets = []

    def _terminate(self, proc) -> None:
        # Whole tree on Windows (taskkill /T, no /F yet):
        # proc.terminate() alone orphans children (v1.3.3).
        if platform.system() == "Windows":
            try:
                subprocess.run(["taskkill", "/T", "/PID", str(proc.pid)],
                               capture_output=True, timeout=10)
                return
            except Exception:
                pass
        try:
            proc.terminate()
        except OSError:
            pass

    def _kill(self, proc) -> None:
        if platform.system() == "Windows":
            try:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                               capture_output=True, timeout=10)
            except Exception:
                pass
        else:
            try:
                proc.kill()
            except OSError:
                pass

    def _drain_proxy_output(self, proc) -> None:
        handle = None
        if self._log_file is not None:
            try:
                self._log_file.parent.mkdir(parents=True, exist_ok=True)
                handle = open(self._log_file, "a", encoding="utf-8")
            except OSError:
                handle = None
        try:
            if proc.stdout is not None:
                for line in proc.stdout:
                    line = line.rstrip()
                    for secret in self._secrets:
                        if secret and secret in line:
                            line = line.replace(secret, "[redacted]")
                    if handle is not None:
                        try:
                            handle.write(line + "\n")
                            handle.flush()
                        except OSError:
                            pass
                    self._log(f"[server:{FUNNEL_KEY}] {line}")
        except Exception:
            pass
        finally:
            if handle is not None:
                try:
                    handle.close()
                except OSError:
                    pass
            self._on_proxy_exit(proc)

    def _on_proxy_exit(self, proc) -> None:
        """Guard 14: a proxy crash leaves the module down, reported,
        never auto-restarted. Funnel and backend are stopped so the
        public door does not stay open onto nothing."""
        with self._lock:
            if self._stopping or not self._running:
                return
            if self._proxy_proc is not proc:
                return
            snapshot = self._snapshot
            self._running = False
        self._log("ERROR: mcp-auth-proxy exited while Windows-MCP "
                  "Funnel was on. The module is down and was not "
                  "restarted. Start it again from the tray.")
        self._teardown(snapshot=snapshot)
        self._notify_state()

    # -- reset sign-ins --------------------------------------------------
    def reset_signins(self) -> tuple[bool, str]:
        """Clear the proxy OAuth state (issued tokens, signing keys).
        Manual only, confirmed in Settings (guard 12). The module
        must be stopped: the proxy holds its database open while
        running."""
        if self.is_running or self.is_starting or self.is_external_running:
            return False, "Stop Windows-MCP Funnel first."
        try:
            if self._data_path.exists():
                shutil.rmtree(self._data_path)
            self._data_path.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            return False, f"Could not clear sign-ins: {e}"
        self._log("Windows-MCP Funnel sign-ins cleared.")
        return True, "Sign-ins cleared."

"""MCP server process control — one ServerController per module.

Platform module:
  Windows: uvx --python 3.14 windows-mcp serve --transport streamable-http
           --host <host> --port <port>
  macOS:   uvx macos-mcp serve --transport streamable-http
           --host <host> --port <port>
           (macos-mcp needs Python 3.11+; uvx manages it. No --python pin:
           upstream documents 3.11+, it does not promise 3.14.)

Ableton module (mcp-proxy in front of the stdio-only server):
  mcp-proxy --transport streamablehttp --port <port> --host <host>
            -- uvx mcp-server-ableton-live@1.8.1
  No --auth-bearer-token flag: the token is passed via the
  MCP_PROXY_AUTH_TOKEN env var, which mcp-proxy reads (upstream README:
  "Prefer the environment variable because local process tools may show
  command-line arguments"). Live must be running with the AbletonMCP
  control surface enabled — the proxy talks to Live's Remote Script on
  port 9877 and hangs without it (logged as a note on start).

Resona module (mcp-proxy in front of the stdio-only server, macOS only):
  mcp-proxy --transport streamablehttp --port <port> --host <host>
            -- /Applications/ResonaLab.app/Contents/MacOS/resona-lab mcp
  Same auth rule as Ableton: MCP_PROXY_AUTH_TOKEN env var (the name
  mcp-proxy reads). Both proxy modules use that one name, but each
  proxy process has its own environment, so the same name carries a
  different token per module — the stored tokens are separate accounts
  (ableton-mcp-auth-token / resona-mcp-auth-token). Resona Lab must be
  installed; the SDK is bundled at
  /Applications/ResonaLab.app/Contents/Resources/sdk.

Auth (every module): the token is passed ONLY via the environment
variable, never on the command line and never in ~/.windows-mcp/
config.toml / ~/.macos-mcp/config.toml (that file would hold it in
plain text):
  Windows: WINDOWS_MCP_AUTH_KEY  (upstream: "Alternative to --auth-key")
  macOS:   MACOS_MCP_AUTH_KEY    (same, per MacOS-MCP README)
  Ableton: MCP_PROXY_AUTH_TOKEN  (per mcp-proxy README)
So the token is not visible in Task Manager / Activity Monitor / ps.
The child inherits only a copy of the tray app's environment plus that
one variable; the tray app itself never logs the token.

Stop kills the whole process tree, not just the direct child: on
1 Dec 2026 a stale python (the uvx child of mcp-proxy) kept holding
port 8083 after the proxy's window was closed, and the restart failed
WinError 10048. Windows uses taskkill /F /T; POSIX kills the child's
process group (the server is started in a new session).

Verification: an unauthenticated GET to http://host:port/mcp should
get HTTP 401 "Missing or invalid Authorization" — that proves the
server is up and auth is enforced. (Windows-MCP returns exactly that;
macOS-MCP is expected to behave the same way, unverified — see README.)
"""
from __future__ import annotations

import os
import platform
import signal
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from .modules import ABLETON_KEY, RESONA_BINARY, ModuleSpec, platform_id

# How long to wait after launch for the endpoint to answer.
START_TIMEOUT_SECONDS = 30.0
PROBE_INTERVAL_SECONDS = 0.5
# Graceful-stop wait before the force-kill of the process tree.
STOP_TIMEOUT_SECONDS = 5.0


def server_package() -> str:
    return "windows-mcp" if platform_id() == "windows" else "macos-mcp"


def auth_env_name() -> str:
    return "WINDOWS_MCP_AUTH_KEY" if platform_id() == "windows" else "MACOS_MCP_AUTH_KEY"


def build_command(host: str, port: int) -> list[str]:
    """Platform server command WITHOUT the token. Token goes in the environment."""
    cmd = ["uvx"]
    if platform_id() == "windows":
        cmd += ["--python", "3.14"]
    cmd += [server_package(), "serve",
            "--transport", "streamable-http",
            "--host", host, "--port", str(port)]
    return cmd


def build_ableton_command(host: str, port: int) -> list[str]:
    """Ableton MCP via mcp-proxy. No --auth-bearer-token flag (see the
    module docstring): the token is passed via MCP_PROXY_AUTH_TOKEN."""
    return ["mcp-proxy", "--transport", "streamablehttp",
            "--port", str(port), "--host", host,
            "--", "uvx", "mcp-server-ableton-live@1.8.1"]


def build_resona_command(host: str, port: int) -> list[str]:
    """Resona MCP via mcp-proxy. Same auth rule as Ableton (the token
    is passed via MCP_PROXY_AUTH_TOKEN, never as --auth-bearer-token).
    The resona-lab binary is the one bundled inside ResonaLab.app, so
    this command only makes sense on macOS — the Resona module is not
    offered on Windows (see modules.resona_available)."""
    return ["mcp-proxy", "--transport", "streamablehttp",
            "--port", str(port), "--host", host,
            "--", RESONA_BINARY, "mcp"]


def build_command_for(module: ModuleSpec) -> list[str]:
    if module.kind == "ableton":
        return build_ableton_command(module.host, module.port)
    if module.kind == "resona":
        return build_resona_command(module.host, module.port)
    return build_command(module.host, module.port)


def build_env(token: str) -> dict:
    env = dict(os.environ)
    env[auth_env_name()] = token
    return env


def build_env_for(module: ModuleSpec, token: str,
                  extra_env: dict | None = None) -> dict:
    env = dict(os.environ)
    env[module.auth_env] = token
    if extra_env:
        env.update(extra_env)
    return env


def windows_hidden_console_kwargs() -> dict:
    """Popen kwargs so a server started on Windows shows no console
    window — neither for the server process itself nor for anything
    it spawns (uvx -> uv / python).

    CREATE_NO_WINDOW alone is NOT enough (and was the previous
    attempt): it leaves uvx with no console, so when uvx spawns the
    tool's Python a new VISIBLE console is allocated for the
    grandchild — that was the blank uv.exe window seen on 6 Dec 2026.
    Instead, give the server a console of its own but created HIDDEN
    (CREATE_NEW_CONSOLE + STARTUPINFO SW_HIDE): the whole process
    tree inherits that one hidden console, so no window ever
    appears. Output is still piped (stdout=PIPE), so the hidden
    console stays empty. A new console also keeps the server alive
    independently of the tray app, which is what DETACHED_PROCESS
    was for (the two flags cannot be combined).
    Returns {} off Windows. The subprocess constants are looked up
    with getattr so this stays importable on Linux (tests mock the
    platform to Windows there)."""
    if platform.system() != "Windows":
        return {}
    kwargs: dict = {
        "creationflags": getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010),
    }
    try:
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_HIDE
        kwargs["startupinfo"] = startupinfo
    except AttributeError:
        # Non-Windows subprocess module (e.g. tests on Linux with the
        # platform mocked): the flags above are inert there anyway.
        pass
    return kwargs


def find_listener_pids_windows(netstat_text: str, port: int) -> list[int]:
    """Parse `netstat -ano` output; return the sorted PIDs LISTENING
    on `port` (local address). Pure function, unit-testable."""
    pids: set[int] = set()
    suffix = f":{port}"
    for line in netstat_text.splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0].upper() != "TCP":
            continue
        local, state, pid = parts[1], parts[3], parts[4]
        if state.upper() != "LISTENING":
            continue
        if local.endswith(suffix):
            try:
                pids.add(int(pid))
            except ValueError:
                pass
    return sorted(pids)


def find_listener_pids_posix(lsof_text: str) -> list[int]:
    """Parse `lsof -tiTCP:<port> -sTCP:LISTEN` output (one PID per
    line). Pure function, unit-testable."""
    pids: set[int] = set()
    for line in lsof_text.splitlines():
        line = line.strip()
        if line.isdigit():
            pids.add(int(line))
    return sorted(pids)


def stop_external_listener(host: str, port: int, timeout: float = 5.0) -> tuple[bool, str]:
    """Stop a server that is listening on host:port but was NOT
    started by this tray (another tray instance, a manual launch).
    Finds the listening process and kills its whole tree, then waits
    for the endpoint to go quiet. Returns (ok, message)."""
    system = platform.system()
    try:
        if system == "Windows":
            out = subprocess.run(["netstat", "-ano"], capture_output=True,
                                 text=True, timeout=10)
            pids = find_listener_pids_windows(out.stdout, port)
        else:
            out = subprocess.run(["lsof", f"-tiTCP:{port}", "-sTCP:LISTEN"],
                                 capture_output=True, text=True, timeout=10)
            pids = find_listener_pids_posix(out.stdout)
    except FileNotFoundError:
        return False, ("Could not find the process holding the port "
                       "(netstat/lsof not found) — stop it from the tray that started it.")
    except Exception as e:
        return False, f"Could not look up the process holding port {port}: {e}"
    if not pids:
        return False, f"No process is listening on port {port}."
    for pid in pids:
        try:
            if system == "Windows":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                               capture_output=True, timeout=10)
            else:
                try:
                    os.killpg(os.getpgid(pid), signal.SIGTERM)
                except (OSError, ProcessLookupError):
                    try:
                        os.kill(pid, signal.SIGTERM)
                    except (OSError, ProcessLookupError):
                        pass
        except Exception:
            pass
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not probe_running(host, port, timeout=1.0):
            return True, f"Stopped the server that was already running on {host}:{port}."
        time.sleep(0.5)
    if system != "Windows":
        # POSIX: escalate the whole process group to SIGKILL.
        for pid in pids:
            try:
                os.killpg(os.getpgid(pid), signal.SIGKILL)
            except (OSError, ProcessLookupError):
                try:
                    os.kill(pid, signal.SIGKILL)
                except (OSError, ProcessLookupError):
                    pass
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not probe_running(host, port, timeout=1.0):
                return True, f"Stopped the server that was already running on {host}:{port}."
            time.sleep(0.5)
    return False, (f"Could not stop the server on {host}:{port} — "
                   "stop it from the tray that started it.")


def probe_running(host: str, port: int, timeout: float = 3.0) -> bool:
    """True if the MCP endpoint answers at all (401 counts as up:
    it means the server is listening and demanding auth)."""
    url = f"http://{host}:{port}/mcp"
    try:
        urllib.request.urlopen(url, timeout=timeout)
        return True  # 200 without auth would also be "up" (auth off — unexpected)
    except urllib.error.HTTPError as e:
        return e.code in (400, 401, 403, 404, 405)  # any HTTP answer = server is up
    except Exception:
        return False


class ServerController:
    """Start/stop one MCP server module. Thread-safe enough for tray callbacks.

    `module` is a ModuleSpec (held by reference — Settings edits its
    host/port in place, so the controller sees the change). `log_file`
    is the per-server output file tailed by that module's output
    window; `log` is the shared tray-log callable (main tray.log).
    """

    def __init__(self, module: ModuleSpec, log, log_file: Path | None = None,
                 extra_env: dict | None = None):
        self.module = module
        self._log = log  # callable(str) -> None, must never receive the token
        self._log_file = log_file
        # Extra non-secret environment for the child (the Funnel
        # backend's tool-set selection). None for the other modules.
        self._extra_env = dict(extra_env) if extra_env else None
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._watch_thread: threading.Thread | None = None

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    @property
    def is_external_running(self) -> bool:
        """True if the endpoint answers but this tray did not start
        the server (another tray instance, a manual launch). The tray
        menu and Settings show Stop / 'running' for these instead of
        offering Start (which would fail with the bind error)."""
        return not self.is_running and probe_running(
            self.module.host, self.module.port)

    def start(self, token: str) -> tuple[bool, str]:
        """Start the server. Returns (ok, message). Never logs the token."""
        module = self.module
        if not token:
            return False, "No token saved yet — open Settings and enter a token first."
        if self.is_running:
            return True, "Server is already running."
        if probe_running(module.host, module.port):
            return False, (
                f"Port {module.port} is already in use on {module.host} — "
                "another server may already be running. Stop it first."
            )
        if module.note:
            self._log(module.note)
        cmd = build_command_for(module)
        self._log(f"Starting {module.name} on {module.host}:{module.port} …")
        try:
            kwargs: dict = {
                "env": build_env_for(module, token, self._extra_env),
                "stdout": subprocess.PIPE,
                "stderr": subprocess.STDOUT,
                "text": True,
            }
            if platform.system() == "Windows":
                # Hidden console for the whole process tree (see
                # windows_hidden_console_kwargs): no uv.exe window.
                kwargs.update(windows_hidden_console_kwargs())
            else:
                kwargs["start_new_session"] = True
            proc = subprocess.Popen(cmd, **kwargs)
        except FileNotFoundError:
            return False, "uvx was not found on PATH. Install uv first (see README)."
        except OSError as e:
            return False, f"Could not start the server: {e}"
        with self._lock:
            self._proc = proc
        self._watch_thread = threading.Thread(target=self._drain_output, args=(proc,), daemon=True)
        self._watch_thread.start()
        deadline = time.time() + START_TIMEOUT_SECONDS
        while time.time() < deadline:
            if proc.poll() is not None:
                with self._lock:
                    self._proc = None
                return False, (
                    f"Server exited immediately (code {proc.returncode}). "
                    "Check View log — it may be a bad host/port or a missing dependency."
                )
            if probe_running(module.host, module.port):
                self._log("Server is up (endpoint answered).")
                return True, "Server is running."
            time.sleep(PROBE_INTERVAL_SECONDS)
        # Timed out waiting for the probe, but the process is alive.
        self._log("Server process is alive but the endpoint did not answer in time.")
        return True, "Server process started, but the endpoint did not answer — check View log."

    def _drain_output(self, proc: subprocess.Popen) -> None:
        # The server never prints the token; still, never log a line
        # that contains the auth env var name's value — we simply never
        # put the token in the command, so it cannot appear here.
        handle = None
        if self._log_file is not None:
            try:
                self._log_file.parent.mkdir(parents=True, exist_ok=True)
                handle = open(self._log_file, "a", encoding="utf-8")
            except OSError:
                handle = None
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                line = line.rstrip()
                if handle is not None:
                    try:
                        handle.write(line + "\n")
                        handle.flush()
                    except OSError:
                        pass
                self._log(f"[server:{self.module.key}] {line}")
        except Exception:
            pass
        finally:
            if handle is not None:
                try:
                    handle.close()
                except OSError:
                    pass
            with self._lock:
                if self._proc is proc:
                    self._proc = None

    def stop(self) -> tuple[bool, str]:
        with self._lock:
            proc = self._proc
            self._proc = None
        if proc is not None and proc.poll() is None:
            self._log(f"Stopping {self.module.name} …")
            # Graceful first: terminate the whole process tree.
            self._terminate_tree(proc)
            try:
                proc.wait(timeout=STOP_TIMEOUT_SECONDS)
            except subprocess.TimeoutExpired:
                pass
            if proc.poll() is None:
                # Still alive: force-kill the whole tree. This is what
                # stops a stale mcp-proxy + uvx child holding the port.
                self._kill_tree(proc)
                try:
                    proc.wait(timeout=STOP_TIMEOUT_SECONDS)
                except subprocess.TimeoutExpired:
                    pass
            if proc.poll() is None:
                try:
                    proc.kill()
                    proc.wait(timeout=STOP_TIMEOUT_SECONDS)
                except Exception:
                    pass
            if proc.poll() is None:
                return False, f"Could not stop {self.module.name}: the process would not die."
            self._log(f"{self.module.name} stopped.")
            return True, "Server stopped."
        # No process owned by this tray — but something may still be
        # listening on the port (started outside this tray: another
        # tray instance, a manual launch). Stop that instead of
        # claiming "not running" while the endpoint answers.
        if probe_running(self.module.host, self.module.port):
            self._log(f"{self.module.name} was started outside this tray — stopping it …")
            ok, message = stop_external_listener(self.module.host, self.module.port)
            self._log(message)
            return ok, message
        return True, "Server is not running."

    def _terminate_tree(self, proc: subprocess.Popen) -> None:
        """Graceful stop of the whole process tree."""
        if platform.system() == "Windows":
            try:
                proc.terminate()
            except OSError:
                pass
        else:
            # The server runs in its own session (start_new_session),
            # so its process group is just the server + its children.
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except (OSError, ProcessLookupError):
                try:
                    proc.terminate()
                except OSError:
                    pass

    def _kill_tree(self, proc: subprocess.Popen) -> None:
        """Force-kill the whole process tree."""
        if platform.system() == "Windows":
            try:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                               capture_output=True, timeout=10)
            except Exception:
                pass
        else:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except (OSError, ProcessLookupError):
                pass

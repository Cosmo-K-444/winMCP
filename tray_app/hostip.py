"""Wait until a configured host IP is assigned to a local interface.

winMCP's platform server binds to the configured host — on the PC
that is the Tailscale IP. If Tailscale is not
connected yet, that address does not exist on the machine and the
server fails to bind. The startup sequence (v1.2.0) waits for the
address to appear before starting the server, instead of failing
once and giving up.

`host_ip_assigned` tests the address by attempting a TCP bind to
(host, 0): the bind succeeds only if the address is local. The
socket is closed immediately and nothing listens on it, so this is
a pure check with no side effects. `wait_for_host_ip` polls that
check; `timeout=None` waits indefinitely (with a log line every
`log_every` seconds so the log shows it is waiting rather than
hung). Both functions are platform-independent.
"""
from __future__ import annotations

import socket
import time


def host_ip_assigned(host: str) -> bool:
    """True if `host` is assigned to a local interface. Tested by
    binding a TCP socket to (host, 0) — port 0 means "any port", so
    this never conflicts with a listening server. The socket is
    closed immediately. Returns False for an unassigned address
    (bind raises OSError, e.g. EADDRNOTAVAIL) and for any other
    socket error."""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    except OSError:
        return False
    try:
        sock.bind((host, 0))
        return True
    except OSError:
        return False
    finally:
        try:
            sock.close()
        except Exception:
            pass


def wait_for_host_ip(host: str, interval: float = 1.0, is_assigned=None,
                     log=None, log_every: float = 30.0,
                     timeout: float | None = None) -> bool:
    """Wait until `host` is assigned to a local interface, polling
    every `interval`. Returns True once assigned, False if the
    timeout expires. `timeout=None` waits indefinitely, logging a
    "still waiting" line every `log_every` seconds. `is_assigned`
    is injectable for tests (defaults to `host_ip_assigned`)."""
    check = is_assigned or (lambda: host_ip_assigned(host))
    if check():
        return True
    if log is not None:
        try:
            log(f"Waiting for {host} to be assigned to a local interface…")
        except Exception:
            pass
    start = time.monotonic()
    last_log = start
    while True:
        if timeout is not None and time.monotonic() - start >= max(0.0, timeout):
            if log is not None:
                try:
                    log(f"{host} did not become available in time.")
                except Exception:
                    pass
            return False
        time.sleep(interval)
        if check():
            return True
        if log is not None and time.monotonic() - last_log >= log_every:
            try:
                log(f"Still waiting for {host}…")
            except Exception:
                pass
            last_log = time.monotonic()

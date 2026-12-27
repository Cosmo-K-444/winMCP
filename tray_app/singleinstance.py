"""Single-instance guard for the tray app (Windows only).

v1.2.1: repeated double-clicks — no tray icon was visible, so the
user kept clicking — piled up eight concurrent winMCP processes.
A named mutex makes a second launch exit quietly instead of
starting another tray.

The mutex name is session-local (no "Global\\" prefix): creating
an object in the Global namespace needs SeCreateGlobalPrivilege,
which a standard (non-elevated) user does not have, so a Global
mutex would fail to be created and the guard would silently never
engage (fail open). Same-session duplicates — autostart plus a
manual double-click, or repeated double-clicks — share the
session namespace, so a session-local name covers the actual
case. The handle must be kept alive for the life of the process;
closing it (including process exit) releases the mutex.
"""
from __future__ import annotations

import platform

MUTEX_NAME = "MCP-Tray-App-SingleInstance"
ERROR_ALREADY_EXISTS = 183


def acquire_single_instance_mutex(mutex_name: str = MUTEX_NAME):
    """Try to become the single tray-app instance (Windows only).

    Returns the mutex handle if this process owns it (keep the
    handle alive for the life of the process), or None if another
    instance already holds it. Off Windows returns True (no guard
    needed here — main() uses the fcntl lock file on Unix). If the
    mutex cannot be created at all, returns True (fail open — a
    broken guard must not stop the tray from starting).
    """
    if platform.system() != "Windows":
        return True
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        try:
            # Explicit types: the default ctypes int restype would
            # truncate a 64-bit HANDLE.
            kernel32.CreateMutexW.restype = ctypes.c_void_p
            kernel32.CreateMutexW.argtypes = [ctypes.c_void_p,
                                              ctypes.c_int,
                                              ctypes.c_wchar_p]
            kernel32.GetLastError.restype = ctypes.c_ulong
            kernel32.CloseHandle.restype = ctypes.c_int
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        except Exception:
            pass
        handle = kernel32.CreateMutexW(None, False, mutex_name)
        if not handle:
            return True  # could not create: fail open
        if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
            try:
                kernel32.CloseHandle(handle)
            except Exception:
                pass
            return None
        return handle
    except Exception:
        return True

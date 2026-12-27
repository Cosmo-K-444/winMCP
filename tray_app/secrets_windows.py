"""Windows token storage: DPAPI (CryptProtectData / CryptUnprotectData).

Per-user encryption, stdlib ctypes only. The encrypted blob is base64
in the config JSON's sidecar file (token.dpapi) — never the plaintext
token, never in the log. DPAPI blobs only decrypt under the same
Windows user on the same machine, so the token is not portable.
"""
from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
from pathlib import Path

from .config import config_dir

SERVICE = "MCP-Tray"
ACCOUNT = "mcp-auth-token"
# Per-module accounts. The service name is deliberately NOT renamed
# (so the saved platform token survives); only the account varies, and
# the default account keeps the original file name (token.dpapi).
ABLETON_ACCOUNT = "ableton-mcp-auth-token"
RESONA_ACCOUNT = "resona-mcp-auth-token"


def _token_file(account: str = ACCOUNT) -> Path:
    if account == ACCOUNT:
        return config_dir() / "token.dpapi"
    return config_dir() / f"token.{account}.dpapi"


def _crypt_protect(plaintext: bytes) -> bytes:
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

    in_blob = DATA_BLOB(len(plaintext), (ctypes.c_ubyte * len(plaintext)).from_buffer_copy(plaintext))
    out_blob = DATA_BLOB()
    # CRYPTPROTECT_UI_FORBIDDEN (0x1): never show a dialog.
    if not crypt32.CryptProtectData(ctypes.byref(in_blob), None, None, None, None, 0x1,
                                   ctypes.byref(out_blob)):
        raise OSError(f"DPAPI encrypt failed, Win32 error {kernel32.GetLastError()}")
    try:
        return bytes(bytearray(out_blob.pbData[: out_blob.cbData]))
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _crypt_unprotect(ciphertext: bytes) -> bytes:
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

    in_blob = DATA_BLOB(len(ciphertext), (ctypes.c_ubyte * len(ciphertext)).from_buffer_copy(ciphertext))
    out_blob = DATA_BLOB()
    if not crypt32.CryptUnprotectData(ctypes.byref(in_blob), None, None, None, None, 0x1,
                                     ctypes.byref(out_blob)):
        raise OSError(f"DPAPI decrypt failed, Win32 error {kernel32.GetLastError()}")
    try:
        return bytes(bytearray(out_blob.pbData[: out_blob.cbData]))
    finally:
        kernel32.LocalFree(out_blob.pbData)


def save_token_for(account: str, token: str) -> None:
    if not token:
        raise ValueError("empty token")
    path = _token_file(account)
    path.parent.mkdir(parents=True, exist_ok=True)
    blob = base64.b64encode(_crypt_protect(token.encode("utf-8"))).decode("ascii")
    path.write_text(blob, encoding="ascii")


def load_token_for(account: str) -> str | None:
    try:
        blob = _token_file(account).read_text(encoding="ascii").strip()
        if not blob:
            return None
        return _crypt_unprotect(base64.b64decode(blob)).decode("utf-8")
    except (OSError, ValueError):
        return None


def delete_token_for(account: str) -> None:
    try:
        _token_file(account).unlink()
    except OSError:
        pass


def has_token_for(account: str) -> bool:
    return load_token_for(account) is not None


def save_token(token: str) -> None:
    save_token_for(ACCOUNT, token)


def load_token() -> str | None:
    return load_token_for(ACCOUNT)


def delete_token() -> None:
    delete_token_for(ACCOUNT)


def has_token() -> bool:
    return has_token_for(ACCOUNT)

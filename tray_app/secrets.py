"""Secret-store dispatcher. Windows -> DPAPI, macOS -> Keychain.

There is NO plaintext fallback on any platform. On an unsupported
platform (e.g. this Linux VM) every call raises RuntimeError — that is
deliberate, so a token can never silently end up in a plain file.
Tests inject a fake backend via `set_backend_for_test()`.
"""
from __future__ import annotations

import platform

_backend = None  # test-only override, never set in production code


def set_backend_for_test(backend) -> None:
    global _backend
    _backend = backend


def _backend_module():
    if _backend is not None:
        return _backend
    system = platform.system()
    if system == "Windows":
        from . import secrets_windows
        return secrets_windows
    if system == "Darwin":
        from . import secrets_macos
        return secrets_macos
    raise RuntimeError(
        "Token storage is Windows DPAPI / macOS Keychain only; "
        f"unsupported platform: {system}. Refusing to store a token in plain text."
    )


def save_token(token: str) -> None:
    _backend_module().save_token(token)


def load_token() -> str | None:
    return _backend_module().load_token()


def delete_token() -> None:
    _backend_module().delete_token()


def has_token() -> bool:
    try:
        return _backend_module().has_token()
    except RuntimeError:
        return False


# -- per-module (one secret-store account per server module) -----------
def save_token_for(account: str, token: str) -> None:
    _backend_module().save_token_for(account, token)


def load_token_for(account: str) -> str | None:
    return _backend_module().load_token_for(account)


def delete_token_for(account: str) -> None:
    _backend_module().delete_token_for(account)


def has_token_for(account: str) -> bool:
    try:
        return _backend_module().has_token_for(account)
    except RuntimeError:
        return False

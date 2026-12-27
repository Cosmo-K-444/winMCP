"""macOS token storage: Keychain via the `security` CLI.

No third-party keyring dependency, no plaintext fallback. The token
is stored as a generic password (service "MCP-Tray", account
"mcp-auth-token") in the login keychain, per macOS user. The first
save may show a Keychain prompt — that is macOS asking for consent,
approve it once. If `security` fails, saving fails loudly; the token
is never written to a file.
"""
from __future__ import annotations

import subprocess

SERVICE = "MCP-Tray"
ACCOUNT = "mcp-auth-token"
# Per-module accounts. The service name is deliberately NOT renamed
# (so the saved platform token survives); only the account varies.
ABLETON_ACCOUNT = "ableton-mcp-auth-token"
RESONA_ACCOUNT = "resona-mcp-auth-token"


def _run(args: list[str], input_text: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["security"] + args, input=input_text,
                          capture_output=True, text=True, timeout=30)


def save_token_for(account: str, token: str) -> None:
    if not token:
        raise ValueError("empty token")
    # -U updates the item if it already exists, so re-saving replaces it.
    result = _run(["add-generic-password", "-a", account, "-s", SERVICE,
                   "-U", "-w", token])
    if result.returncode != 0:
        raise OSError(f"Keychain save failed: {result.stderr.strip() or result.stdout.strip()}")


def load_token_for(account: str) -> str | None:
    result = _run(["find-generic-password", "-a", account, "-s", SERVICE, "-w"])
    if result.returncode != 0:
        return None
    token = result.stdout.strip("\n")
    return token or None


def delete_token_for(account: str) -> None:
    _run(["delete-generic-password", "-a", account, "-s", SERVICE])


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

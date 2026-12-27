"""Import settings from a file written by Export (see export.py).

The mirror of Export: the Import button in Settings picks a JSON
file written by Export and restores the app state from it — every
module (host, port), autostart, and the tokens. Tokens go straight
into the OS secret store (Keychain / DPAPI), never into a plain
file; the imported file itself is only read, never written.

Funnel module entries also restore the tool set, public port,
Google client ID, allowed email, and the Google client secret
(Option B export); the internal backend token is the module token.
Live OAuth sign-in state is never in the file.

Validation is strict but forward-compatible: unknown top-level keys
and unknown server entries are ignored, a server entry whose kind
does not match the module's kind is skipped, and any malformed
value (missing servers list, bad port, wrong types) raises
ValueError with a message the dialog can show. A token is only
saved when the file actually carries one — a token_present flag
with no token value leaves the stored token untouched. This module
never logs (it handles plaintext tokens) — same rule as export.py.
"""
from __future__ import annotations

import json
from pathlib import Path


def parse_import_data(data: dict) -> dict:
    """Validate an export document and normalise it to:
    {"autostart": bool, "servers": {key: {"host", "port", "token" |
    None, "token_present", "kind" | None}}}.

    Raises ValueError on anything malformed."""
    if not isinstance(data, dict):
        raise ValueError("Import file is not a settings export (expected a JSON object).")
    servers = data.get("servers")
    if not isinstance(servers, list):
        raise ValueError("Import file has no 'servers' list.")
    parsed: dict[str, dict] = {}
    for entry in servers:
        if not isinstance(entry, dict):
            raise ValueError("Import file has a server entry that is not an object.")
        key = entry.get("key")
        if not isinstance(key, str) or not key.strip():
            raise ValueError("Import file has a server entry without a key.")
        host = entry.get("host")
        if not isinstance(host, str) or not host.strip():
            raise ValueError(f"Import file: host for server '{key}' is missing or empty.")
        try:
            port = int(entry.get("port"))
        except (TypeError, ValueError):
            raise ValueError(f"Import file: port for server '{key}' is not a number.")
        if not 1 <= port <= 65535:
            raise ValueError(f"Import file: port for server '{key}' must be 1–65535.")
        token = entry.get("token")
        if token is not None and not isinstance(token, str):
            raise ValueError(f"Import file: token for server '{key}' is not a string.")
        kind = entry.get("kind")
        values = {
            "host": host.strip(),
            "port": port,
            "token": token if token else None,
            "token_present": bool(entry.get("token_present", bool(token))),
            "kind": kind if isinstance(kind, str) else None,
        }
        if kind == "funnel":
            secret = entry.get("google_client_secret")
            if secret is not None and not isinstance(secret, str):
                raise ValueError(
                    f"Import file: google_client_secret for server "
                    f"'{key}' is not a string.")
            values.update({
                "tool_set": entry.get("tool_set"),
                "public_port": entry.get("public_port"),
                "google_client_id": entry.get("google_client_id"),
                "allowed_email": entry.get("allowed_email"),
                "google_client_secret": secret if secret else None,
            })
        parsed[key.strip()] = values
    return {"autostart": bool(data.get("autostart", False)), "servers": parsed}


def read_import_file(path: str | Path) -> dict:
    """Read + parse an export file. Raises ValueError (bad content)
    or OSError (unreadable file)."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        raise OSError(f"Could not read {path}: {e}") from e
    try:
        data = json.loads(text)
    except ValueError as e:
        raise ValueError(f"Import file is not valid JSON: {e}") from e
    return parse_import_data(data)


def apply_import_data(settings, data: dict, token_saver, autostart_setter=None) -> list[str]:
    """Apply parsed import data to a Settings object and save it.

    `token_saver` is a callable(account, token) that stores a token
    in the secret store (secrets.save_token_for). `autostart_setter`
    is a callable(bool) (autostart.set_autostart); when None the
    autostart flag is only recorded in settings, not applied to the
    OS. Returns the list of module keys that were updated. Server
    entries for unknown keys, or whose kind does not match the
    module's kind, are skipped."""
    updated: list[str] = []
    for key, values in data["servers"].items():
        module = settings.module(key)
        if module is None:
            continue
        if values.get("kind") is not None and values["kind"] != module.kind:
            continue
        module.host = values["host"]
        module.port = values["port"]
        token = values.get("token")
        if token:
            token_saver(module.token_account, token)
            module.token_present = True
        if module.kind == "funnel":
            from .modules import (FUNNEL_BACKEND_PORT, FUNNEL_PUBLIC_PORTS,
                                  FUNNEL_TOOL_SETS)
            module.host = "127.0.0.1"
            module.port = FUNNEL_BACKEND_PORT
            if values.get("tool_set") in FUNNEL_TOOL_SETS:
                module.tool_set = values["tool_set"]
            try:
                public_port = int(values.get("public_port"))
            except (TypeError, ValueError):
                public_port = None
            if public_port in FUNNEL_PUBLIC_PORTS:
                module.public_port = public_port
            if isinstance(values.get("google_client_id"), str):
                module.google_client_id = values["google_client_id"].strip()
            if isinstance(values.get("allowed_email"), str):
                module.allowed_email = values["allowed_email"].strip()
            secret = values.get("google_client_secret")
            if secret:
                from .funnel import GOOGLE_SECRET_ACCOUNT
                token_saver(GOOGLE_SECRET_ACCOUNT, secret)
                module.google_secret_present = True
        updated.append(key)
    settings.autostart = bool(data.get("autostart", settings.autostart))
    settings.save()
    if autostart_setter is not None:
        autostart_setter(settings.autostart)
    return updated

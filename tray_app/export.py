"""Export all settings (including tokens) to a JSON file.

The user asked for this explicitly: the Export button in Settings
writes the whole app state — every module (name, kind, host, port),
autostart, and the tokens — to a JSON file of the user's choosing.

The tokens are in the exported file IN PLAIN TEXT. They are normally
held only in the Keychain (macOS) / DPAPI (Windows) and never in a
file; this export deliberately breaks that rule at the user's
request. The file carries a "_warning" field saying so, the Settings
dialog repeats the warning after exporting, and the tokens are never
logged. The export is written ONLY to the path the user picks in the
file-save picker — nowhere else.

Funnel module: the export also carries its tool set, public port,
Google client ID, allowed email, and — Option B, decided
27 Dec 2026 — the Google client secret and the internal backend
token (the module token), in plain text like the other tokens.
Live OAuth sign-in state is never exported (guard 10): an imported
machine signs in again.

Round-trip: a fresh read of the exported file must match what
Settings shows (module name/kind/host/port, autostart, and the token
values / token-present flags). build_export_data() is a pure function
so that is unit-testable; the Settings dialog builds the same data
from its current field values (so an unsaved host/port edit is
exported as shown, not as last saved).
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

EXPORT_WARNING = (
    "This file contains your MCP tokens in plain text. "
    "Keep it somewhere safe and delete it when you are done."
)


def build_export_data(app_name: str, version: str, autostart: bool,
                      modules: list[dict]) -> dict:
    """Build the export document. `modules` is a list of per-module
    dicts with keys: key, name, kind, host, port, token (or None),
    token_present (bool). The caller owns where the tokens came from
    (secret store and/or the Settings dialog's typed values)."""
    servers = []
    for m in modules:
        token = m.get("token")
        entry = {
            "key": m["key"],
            "name": m["name"],
            "kind": m["kind"],
            "host": m["host"],
            "port": int(m["port"]),
            "token_present": bool(m.get("token_present", token is not None)),
            "token": token if token else None,
        }
        if m.get("kind") == "funnel":
            secret = m.get("google_client_secret")
            entry.update({
                "tool_set": m.get("tool_set", "A"),
                "public_port": int(m.get("public_port", 8443)),
                "google_client_id": m.get("google_client_id", ""),
                "allowed_email": m.get("allowed_email", ""),
                "google_client_secret": secret if secret else None,
                "google_secret_present": bool(
                    m.get("google_secret_present", secret is not None)),
            })
        servers.append(entry)
    return {
        "app": app_name,
        "version": version,
        "exported_at": datetime.now().astimezone().isoformat(),
        "_warning": EXPORT_WARNING,
        "autostart": bool(autostart),
        "servers": servers,
    }


def export_data_for_settings(settings, token_loader) -> dict:
    """Build the export document from a Settings object. `token_loader`
    is a callable taking a module's token_account and returning the
    saved token (or None). Thin wrapper over build_export_data, kept
    so the round-trip is testable without opening the dialog."""
    from . import __version__
    from .config import APP_NAME

    modules = []
    for module in settings.servers:
        try:
            token = token_loader(module.token_account)
        except Exception:
            token = None
        entry = {
            "key": module.key,
            "name": module.name,
            "kind": module.kind,
            "host": module.host,
            "port": module.port,
            "token": token,
            "token_present": module.token_present or token is not None,
        }
        if module.kind == "funnel":
            from .funnel import GOOGLE_SECRET_ACCOUNT
            try:
                secret = token_loader(GOOGLE_SECRET_ACCOUNT)
            except Exception:
                secret = None
            entry.update({
                "tool_set": module.tool_set,
                "public_port": module.public_port,
                "google_client_id": module.google_client_id,
                "allowed_email": module.allowed_email,
                "google_client_secret": secret,
                "google_secret_present": (
                    module.google_secret_present or secret is not None),
            })
        modules.append(entry)
    return build_export_data(APP_NAME, __version__, settings.autostart, modules)


def write_export_file(path: str | Path, data: dict) -> Path:
    """Write the export document as JSON. Only this path is written.
    The data (and therefore the tokens) are never logged here."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return path

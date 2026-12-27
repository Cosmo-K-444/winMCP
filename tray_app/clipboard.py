"""Copy text to the clipboard, cross-platform.

Primary path is tkinter's clipboard (works on Windows and macOS
while the tray app is running). Fallbacks: `clip.exe` on Windows,
`pbcopy` on macOS. The caller is responsible for clearing any
temporary plaintext variable promptly after this returns — this
module never logs or stores the text.
"""
from __future__ import annotations

import platform
import subprocess


def copy_text(root, text: str) -> bool:
    """Copy `text` to the clipboard. Returns True on success."""
    # 1. tkinter — works on both platforms, no extra process.
    try:
        root.clipboard_clear()
        root.clipboard_append(text)
        root.update()  # make sure the clipboard claim sticks
        return True
    except Exception:
        pass
    # 2. Platform fallback.
    try:
        system = platform.system()
        if system == "Windows":
            subprocess.run(["clip"], input=text.encode("utf-8"),
                           check=True, timeout=10)
            return True
        if system == "Darwin":
            subprocess.run(["pbcopy"], input=text.encode("utf-8"),
                           check=True, timeout=10)
            return True
    except Exception:
        pass
    return False

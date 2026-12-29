"""winMCP / MacMCP — system-tray launcher for Windows-MCP / macOS-MCP.

Cross-platform (Windows + macOS), same codebase. The tray app itself
autostarts if enabled; the MCP server NEVER autostarts — it is always
OFF when the tray app launches, and the user turns it on manually.
The Windows-MCP Funnel module (v1.3.0, Windows only) is manual
start only with no exception.
"""

__version__ = "1.3.4"

"""Tests runnable on this Linux VM. They do NOT test DPAPI, Keychain,
pystray (real), or actually launching windows-mcp / macos-mcp /
mcp-proxy — none of those exist here. They test the logic that can be
verified here: config + modules, command building, probe logic,
per-module secrets, menu structure (pystray mocked), Pulse icon
shapes, autostart plist, default-off invariant, and the log-window
close fix (tkinter under Xvfb; skipped without a display).
Run: python3 -m unittest discover -s tests
"""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tray_app import config, modules, server
from tray_app.autostart import _mac_plist_text
from tray_app.modules import ModuleSpec


class FakeSecrets:
    """Fake secret store with per-module accounts."""

    def __init__(self):
        self._tokens: dict[str, str] = {}

    def save_token(self, token):
        self.save_token_for("mcp-auth-token", token)

    def load_token(self):
        return self.load_token_for("mcp-auth-token")

    def delete_token(self):
        self.delete_token_for("mcp-auth-token")

    def has_token(self):
        return self.has_token_for("mcp-auth-token")

    def save_token_for(self, account, token):
        assert token, "empty token must be refused by the caller"
        self._tokens[account] = token

    def load_token_for(self, account):
        return self._tokens.get(account)

    def delete_token_for(self, account):
        self._tokens.pop(account, None)

    def has_token_for(self, account):
        return account in self._tokens


def _platform_module(host="127.0.0.1", port=8082):
    return ModuleSpec(key="platform", name="MCP", host=host, port=port,
                      auth_env="MACOS_MCP_AUTH_KEY",
                      token_account="mcp-auth-token", kind="platform")


def _ableton_module(host="127.0.0.1", port=8083):
    return ModuleSpec(key="ableton", name="Ableton MCP", host=host, port=port,
                      auth_env="MCP_PROXY_AUTH_TOKEN",
                      token_account="ableton-mcp-auth-token", kind="ableton",
                      note=modules.ABLETON_NOTE)


def _resona_module(host="127.0.0.1", port=8084):
    return ModuleSpec(key="resona", name="Resona MCP", host=host, port=port,
                      auth_env="MCP_PROXY_AUTH_TOKEN",
                      token_account="resona-mcp-auth-token", kind="resona",
                      note=modules.RESONA_NOTE)


class TestConfig(unittest.TestCase):
    def test_roundtrip_and_bad_values(self):
        with mock.patch.object(config, "config_path") as mock_path:
            import tempfile
            with tempfile.TemporaryDirectory() as d:
                p = Path(d) / "config.json"
                mock_path.return_value = p
                s = config.Settings(host="1.2.3.4", port=8082, autostart=True, token_present=True)
                s.save()
                data = json.loads(p.read_text())
                # Only non-secret keys may be present; the token value
                # itself must never be in this file (token_present is
                # just a boolean flag, not the token).
                self.assertEqual(set(data), {"host", "port", "autostart", "token_present", "servers"})
                self.assertNotIn("auth", json.dumps(data).lower())
                self.assertEqual({m["key"] for m in data["servers"]}, {"platform", "ableton"})
                loaded = config.Settings.load()
                self.assertEqual(loaded.host, "1.2.3.4")
                self.assertEqual(loaded.port, 8082)
                self.assertTrue(loaded.autostart)
                self.assertEqual(len(loaded.servers), 2)
                # Bad port falls back to the default.
                p.write_text(json.dumps({"port": 99999}))
                self.assertEqual(config.Settings.load().port, config.DEFAULT_PORT)

    def test_legacy_config_migrates_to_modules(self):
        # A config.json written by the single-server version (no
        # "servers" key) must load as two modules, with the platform
        # module keeping the legacy host/port/token.
        with mock.patch.object(config, "config_path") as mock_path:
            import tempfile
            with tempfile.TemporaryDirectory() as d:
                p = Path(d) / "config.json"
                mock_path.return_value = p
                p.write_text(json.dumps({"host": "10.0.0.5", "port": 8082,
                                         "autostart": False, "token_present": True}))
                loaded = config.Settings.load()
                self.assertEqual(len(loaded.servers), 2)
                plat = loaded.platform_module()
                self.assertEqual(plat.host, "10.0.0.5")
                self.assertEqual(plat.port, 8082)
                self.assertTrue(plat.token_present)
                abl = loaded.module("ableton")
                self.assertEqual(abl.host, "10.0.0.5")  # defaults to platform host
                self.assertEqual(abl.port, 8083)
                self.assertFalse(abl.token_present)

    def test_default_off_flag_is_fixed(self):
        self.assertTrue(config.DEFAULT_OFF_ON_STARTUP)

    def test_host_port_properties_follow_platform_module(self):
        s = config.Settings(host="1.2.3.4", port=8082)
        self.assertEqual(s.host, "1.2.3.4")
        s.host = "5.6.7.8"
        self.assertEqual(s.platform_module().host, "5.6.7.8")
        s.port = 9090
        self.assertEqual(s.platform_module().port, 9090)


class TestModules(unittest.TestCase):
    def test_default_modules(self):
        mods = modules.default_modules("100.64.0.2", 8082)
        self.assertEqual([m.key for m in mods], ["platform", "ableton"])
        abl = mods[1]
        self.assertEqual(abl.host, "100.64.0.2")  # defaults to platform host
        self.assertEqual(abl.port, 8083)
        self.assertEqual(abl.auth_env, "MCP_PROXY_AUTH_TOKEN")
        self.assertIn("9877", abl.note)

    def test_resona_included_on_macos_not_windows(self):
        # Resona Lab is macOS only: the module is offered on macOS
        # and hidden on Windows.
        with mock.patch.object(modules.platform, "system", return_value="Darwin"):
            mods = modules.default_modules("100.64.0.2", 8082)
            self.assertEqual([m.key for m in mods],
                             ["platform", "ableton", "resona"])
            res = mods[2]
            self.assertEqual(res.host, "100.64.0.2")  # defaults to platform host
            self.assertEqual(res.port, 8084)
            self.assertEqual(res.auth_env, "MCP_PROXY_AUTH_TOKEN")
            self.assertEqual(res.token_account, "resona-mcp-auth-token")
            self.assertIn("ResonaLab.app", res.note)
            self.assertIn("Resources/sdk", res.note)
        with mock.patch.object(modules.platform, "system", return_value="Windows"):
            mods = modules.default_modules("100.64.0.1", 8082)
            # Windows: platform + Ableton + Windows-MCP Funnel
            # (Resona hidden, Funnel offered; see test_funnel.py).
            self.assertEqual([m.key for m in mods],
                             ["platform", "ableton", "funnel"])

    def test_resona_saved_values_merge_on_macos_ignored_on_windows(self):
        saved = [{"key": "resona", "host": "9.9.9.9", "port": 8084,
                  "token_present": True}]
        with mock.patch.object(modules.platform, "system", return_value="Darwin"):
            mods = modules.modules_from_saved(saved, "127.0.0.1", 8082)
            res = mods[2]
            self.assertEqual(res.host, "9.9.9.9")
            self.assertEqual(res.port, 8084)
            self.assertTrue(res.token_present)
        with mock.patch.object(modules.platform, "system", return_value="Windows"):
            mods = modules.modules_from_saved(saved, "127.0.0.1", 8082)
            self.assertEqual([m.key for m in mods],
                             ["platform", "ableton", "funnel"])

    def test_modules_from_saved_ignores_unknown_and_restores_missing(self):
        mods = modules.modules_from_saved(
            [{"key": "ableton", "host": "9.9.9.9", "port": 8083, "token_present": True},
             {"key": "bogus", "host": "1.1.1.1", "port": 1}],
            "127.0.0.1", 8082)
        self.assertEqual([m.key for m in mods], ["platform", "ableton"])
        self.assertEqual(mods[0].host, "127.0.0.1")  # platform restored from default
        self.assertEqual(mods[1].host, "9.9.9.9")
        self.assertTrue(mods[1].token_present)

    def test_platform_name_and_auth_env_follow_platform(self):
        with mock.patch.object(modules.platform, "system", return_value="Windows"):
            self.assertEqual(modules.platform_name(), "Windows-MCP")
            self.assertEqual(modules.platform_auth_env(), "WINDOWS_MCP_AUTH_KEY")
        with mock.patch.object(modules.platform, "system", return_value="Darwin"):
            self.assertEqual(modules.platform_name(), "macOS-MCP")
            self.assertEqual(modules.platform_auth_env(), "MACOS_MCP_AUTH_KEY")


class TestServerCommand(unittest.TestCase):
    def test_windows_command_has_no_token(self):
        with mock.patch("tray_app.server.platform_id", return_value="windows"):
            cmd = server.build_command("100.64.0.1", 8082)
            self.assertEqual(cmd, ["uvx", "--python", "3.14", "windows-mcp@0.9.1", "serve",
                                   "--transport", "streamable-http",
                                   "--host", "100.64.0.1", "--port", "8082"])
            self.assertNotIn("--auth-key", cmd)
            env = server.build_env("SECRET-TOKEN")
            self.assertEqual(env["WINDOWS_MCP_AUTH_KEY"], "SECRET-TOKEN")
            self.assertNotIn("SECRET-TOKEN", " ".join(cmd))

    def test_windows_package_pinned_macos_unpinned(self):
        # v1.3.5: windows-mcp pinned so uvx reuses its cached
        # environment; macos-mcp deliberately unchanged.
        self.assertEqual(server.WINDOWS_MCP_PACKAGE, "windows-mcp@0.9.1")
        with mock.patch("tray_app.server.platform_id", return_value="windows"):
            self.assertEqual(server.server_package(), "windows-mcp@0.9.1")
        with mock.patch("tray_app.server.platform_id", return_value="macos"):
            self.assertEqual(server.server_package(), "macos-mcp")

    def test_macos_command_has_no_token(self):
        with mock.patch("tray_app.server.platform_id", return_value="macos"):
            cmd = server.build_command("127.0.0.1", 8082)
            self.assertEqual(cmd, ["uvx", "macos-mcp", "serve",
                                   "--transport", "streamable-http",
                                   "--host", "127.0.0.1", "--port", "8082"])
            self.assertNotIn("--auth-key", cmd)
            env = server.build_env("SECRET-TOKEN")
            self.assertEqual(env["MACOS_MCP_AUTH_KEY"], "SECRET-TOKEN")

    def test_ableton_command_has_no_token_on_cli(self):
        # The token is passed via MCP_PROXY_AUTH_TOKEN (the env var
        # mcp-proxy reads), never as --auth-bearer-token, so it never
        # shows in a process listing.
        cmd = server.build_ableton_command("100.64.0.1", 8083)
        self.assertEqual(cmd, ["mcp-proxy", "--transport", "streamablehttp",
                               "--port", "8083", "--host", "100.64.0.1",
                               "--", "uvx", "mcp-server-ableton-live@1.8.1"])
        self.assertNotIn("--auth-bearer-token", cmd)
        self.assertNotIn("MCP_PROXY_AUTH_TOKEN", " ".join(cmd))
        module = _ableton_module("100.64.0.1", 8083)
        env = server.build_env_for(module, "ABLETON-SECRET")
        self.assertEqual(env["MCP_PROXY_AUTH_TOKEN"], "ABLETON-SECRET")
        self.assertNotIn("ABLETON-SECRET", " ".join(server.build_command_for(module)))

    def test_resona_command_has_no_token_on_cli(self):
        # Same auth rule as Ableton: the token is passed via
        # MCP_PROXY_AUTH_TOKEN (the env var mcp-proxy reads), never as
        # --auth-bearer-token. Same env var NAME as Ableton, but a
        # different stored token — each proxy process has its own
        # environment.
        cmd = server.build_resona_command("100.64.0.2", 8084)
        self.assertEqual(cmd, ["mcp-proxy", "--transport", "streamablehttp",
                               "--port", "8084", "--host", "100.64.0.2",
                               "--", "/Applications/ResonaLab.app/Contents/MacOS/resona-lab",
                               "mcp"])
        self.assertNotIn("--auth-bearer-token", cmd)
        self.assertNotIn("MCP_PROXY_AUTH_TOKEN", " ".join(cmd))
        module = _resona_module("100.64.0.2", 8084)
        env = server.build_env_for(module, "RESONA-SECRET")
        self.assertEqual(env["MCP_PROXY_AUTH_TOKEN"], "RESONA-SECRET")
        self.assertNotIn("RESONA-SECRET", " ".join(server.build_command_for(module)))

    def test_resona_and_ableton_share_env_name_but_not_token(self):
        # The two proxy modules use the same env var NAME, but each
        # build_env_for call puts its own module's token in it — the
        # tokens must never leak across modules.
        abl = _ableton_module("127.0.0.1", 8083)
        res = _resona_module("127.0.0.1", 8084)
        self.assertEqual(server.build_env_for(abl, "ABLETON-SECRET")["MCP_PROXY_AUTH_TOKEN"],
                         "ABLETON-SECRET")
        self.assertEqual(server.build_env_for(res, "RESONA-SECRET")["MCP_PROXY_AUTH_TOKEN"],
                         "RESONA-SECRET")

    def test_build_command_for_dispatches_by_kind(self):
        plat = _platform_module("127.0.0.1", 8082)
        with mock.patch("tray_app.server.platform_id", return_value="macos"):
            self.assertEqual(server.build_command_for(plat),
                             ["uvx", "macos-mcp", "serve", "--transport",
                              "streamable-http", "--host", "127.0.0.1", "--port", "8082"])
        self.assertEqual(server.build_command_for(_ableton_module("1.2.3.4", 8083))[0],
                         "mcp-proxy")
        self.assertEqual(server.build_command_for(_resona_module("1.2.3.4", 8084)),
                         ["mcp-proxy", "--transport", "streamablehttp",
                          "--port", "8084", "--host", "1.2.3.4",
                          "--", "/Applications/ResonaLab.app/Contents/MacOS/resona-lab",
                          "mcp"])

    def test_probe_401_counts_as_up(self):
        import urllib.error
        with mock.patch("urllib.request.urlopen",
                        side_effect=urllib.error.HTTPError("http://x/mcp", 401, "Unauthorized", {}, None)):
            self.assertTrue(server.probe_running("127.0.0.1", 8082))

    def test_probe_refused_counts_as_down(self):
        with mock.patch("urllib.request.urlopen", side_effect=ConnectionRefusedError):
            self.assertFalse(server.probe_running("127.0.0.1", 8082))

    def test_start_refuses_empty_token(self):
        controller = server.ServerController(_platform_module(), log=lambda m: None)
        ok, msg = controller.start("")
        self.assertFalse(ok)
        self.assertIn("token", msg.lower())

    def test_start_refuses_port_already_in_use(self):
        controller = server.ServerController(_platform_module(), log=lambda m: None)
        with mock.patch("tray_app.server.probe_running", return_value=True):
            ok, msg = controller.start("some-token")
            self.assertFalse(ok)
            self.assertIn("already in use", msg)

    def test_stop_kills_tree_when_terminate_times_out(self):
        # The stale-process trap: a graceful terminate that does not
        # stop the process must escalate to a whole-tree kill.
        import subprocess
        controller = server.ServerController(_ableton_module(), log=lambda m: None)
        proc = mock.Mock()
        # poll(): None while the process refuses to die, then 0 once
        # the final kill() lands (4 poll() calls in stop()).
        calls = {"n": 0}

        def _poll():
            calls["n"] += 1
            return 0 if calls["n"] >= 4 else None

        proc.poll.side_effect = _poll
        proc.wait.side_effect = subprocess.TimeoutExpired("p", 5)
        controller._proc = proc
        with mock.patch.object(controller, "_terminate_tree") as term, \
             mock.patch.object(controller, "_kill_tree") as kill:
            ok, _ = controller.stop()
            self.assertTrue(ok)
            term.assert_called_once_with(proc)
            kill.assert_called_once_with(proc)


class TestSecretsDispatcher(unittest.TestCase):
    def test_fake_backend_roundtrip_and_no_plaintext_fallback(self):
        from tray_app import secrets
        fake = FakeSecrets()
        secrets.set_backend_for_test(fake)
        try:
            secrets.save_token("my-token-123")
            self.assertTrue(secrets.has_token())
            self.assertEqual(secrets.load_token(), "my-token-123")
            secrets.delete_token()
            self.assertFalse(secrets.has_token())
        finally:
            secrets.set_backend_for_test(None)

    def test_per_module_accounts_are_isolated(self):
        from tray_app import secrets
        fake = FakeSecrets()
        secrets.set_backend_for_test(fake)
        try:
            secrets.save_token_for("mcp-auth-token", "platform-token")
            secrets.save_token_for("ableton-mcp-auth-token", "ableton-token")
            secrets.save_token_for("resona-mcp-auth-token", "resona-token")
            self.assertEqual(secrets.load_token_for("mcp-auth-token"), "platform-token")
            self.assertEqual(secrets.load_token_for("ableton-mcp-auth-token"), "ableton-token")
            self.assertEqual(secrets.load_token_for("resona-mcp-auth-token"), "resona-token")
            self.assertTrue(secrets.has_token_for("ableton-mcp-auth-token"))
            secrets.delete_token_for("ableton-mcp-auth-token")
            self.assertFalse(secrets.has_token_for("ableton-mcp-auth-token"))
            # Deleting one module's token must not touch the others.
            self.assertEqual(secrets.load_token_for("mcp-auth-token"), "platform-token")
            self.assertEqual(secrets.load_token_for("resona-mcp-auth-token"), "resona-token")
        finally:
            secrets.set_backend_for_test(None)

    def test_unsupported_platform_raises(self):
        from tray_app import secrets
        secrets.set_backend_for_test(None)
        with mock.patch("platform.system", return_value="Linux"):
            with self.assertRaises(RuntimeError):
                secrets.save_token("x")
            # has_token_for must fail soft (False), like has_token.
            self.assertFalse(secrets.has_token_for("mcp-auth-token"))


class TestAutostartMac(unittest.TestCase):
    def test_plist_runs_tray_app_not_server(self):
        text = _mac_plist_text("/Applications/winMCP.app/Contents/MacOS/winMCP")
        self.assertIn("com.winmcp.app", text)
        self.assertIn("RunAtLoad", text)
        self.assertNotIn("windows-mcp", text)
        self.assertNotIn("macos-mcp", text)
        self.assertNotIn("serve", text)

    def test_plist_label_is_macmcp_on_darwin(self):
        from tray_app import autostart
        with mock.patch.object(autostart.platform, "system", return_value="Darwin"):
            text = _mac_plist_text("/Applications/MacMCP.app/Contents/MacOS/MacMCP")
            self.assertIn("com.macmcp.app", text)
            self.assertNotIn("com.winmcp.app", text)


class TestOutputTailing(unittest.TestCase):
    def test_read_new_lines_and_truncation(self):
        from tray_app.output_ui import read_new_lines, tail_lines
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "tray.log"
            p.write_text("[server] hello\n[server] world\n", encoding="utf-8")
            lines, offset = read_new_lines(p, 0)
            self.assertEqual(lines, ["[server] hello", "[server] world"])
            # No new lines.
            lines, offset2 = read_new_lines(p, offset)
            self.assertEqual(lines, [])
            self.assertEqual(offset2, offset)
            # Append more.
            with p.open("a", encoding="utf-8") as f:
                f.write("[server] again\n")
            lines, _ = read_new_lines(p, offset)
            self.assertEqual(lines, ["[server] again"])
            # Truncation restarts from the start.
            p.write_text("[server] fresh\n", encoding="utf-8")
            lines, _ = read_new_lines(p, offset)
            self.assertEqual(lines, ["[server] fresh"])
            # Tail returns the last lines.
            tail, _ = tail_lines(p)
            self.assertEqual(tail, ["[server] fresh"])

    def test_output_window_does_not_import_secrets(self):
        # The output window only tails the log file; it must never be
        # able to read the token. (server.py passes the token only via
        # an env var, so it cannot appear in the log either.)
        source = (Path(__file__).resolve().parent.parent / "tray_app" / "output_ui.py").read_text()
        self.assertNotIn("import secrets", source)
        self.assertNotIn("load_token", source)

    def test_output_window_accepts_per_server_title(self):
        import tkinter as tk
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("tkinter needs a display (run under Xvfb)")
        root.withdraw()
        try:
            from tray_app.output_ui import show_output_window, _open_windows
            import tempfile
            with tempfile.TemporaryDirectory() as d:
                p = Path(d) / "server-ableton.log"
                p.write_text("[server] hi\n", encoding="utf-8")
                win = show_output_window(root, p, title="MacMCP — Ableton MCP output")
                self.assertEqual(win.title(), "MacMCP — Ableton MCP output")
                win.destroy()
                _open_windows.pop(str(p), None)
        finally:
            try:
                root.destroy()
            except tk.TclError:
                pass


class TestClipboard(unittest.TestCase):
    def test_copy_uses_tkinter_clipboard(self):
        from tray_app.clipboard import copy_text

        class FakeRoot:
            def __init__(self):
                self.copied = None

            def clipboard_clear(self):
                self.copied = None

            def clipboard_append(self, text):
                self.copied = text

            def update(self):
                pass

        root = FakeRoot()
        self.assertTrue(copy_text(root, "my-secret-token"))
        self.assertEqual(root.copied, "my-secret-token")

    def test_copy_falls_back_to_pbcopy_on_macos(self):
        from tray_app.clipboard import copy_text

        class FailingRoot:
            def clipboard_clear(self):
                raise RuntimeError("no display")

            def clipboard_append(self, text):
                raise RuntimeError("no display")

            def update(self):
                pass

        with mock.patch("platform.system", return_value="Darwin"):
            with mock.patch("subprocess.run") as run:
                run.return_value = mock.Mock(returncode=0)
                self.assertTrue(copy_text(FailingRoot(), "tok"))
                run.assert_called_once()
                self.assertEqual(run.call_args[0][0], ["pbcopy"])


class TestPulseIcon(unittest.TestCase):
    def test_on_is_a_pulse_and_off_is_a_flat_line(self):
        # The state must be in the SHAPE, not just the colour: the ON
        # icon has a green peak, the OFF icon has no peak at all.
        from tray_app.tray_ui import make_icon, NAVY, GREEN, GREY
        on = make_icon(True)
        off = make_icon(False)
        self.assertEqual(on.size, (64, 64))
        self.assertEqual(off.size, (64, 64))
        # Background: navy rounded square in both.
        self.assertEqual(on.getpixel((32, 10)), NAVY)
        self.assertEqual(off.getpixel((32, 10)), NAVY)
        # ON: the pulse peak at (28, 18) is green.
        self.assertEqual(on.getpixel((28, 18)), GREEN)
        # OFF: no peak — the same spot is navy, and the flat line at
        # y=36 is grey.
        self.assertEqual(off.getpixel((28, 18)), NAVY)
        self.assertEqual(off.getpixel((30, 36)), GREY)
        # The two icons differ in shape, not just colour.
        self.assertNotEqual(list(on.getdata()), list(off.getdata()))


class TestMenu(unittest.TestCase):
    """Menu structure with pystray mocked (it is not installed here)."""

    def setUp(self):
        import types
        self._real_pystray = sys.modules.get("pystray")

        class FakeMenuItem:
            def __init__(self, text, action, checked=None, radio=False,
                         default=False, visible=True, enabled=True):
                self.text = text
                self.action = action
                self.checked = checked
                self._enabled = enabled

            @property
            def enabled(self):
                e = self._enabled
                return e(self) if callable(e) else bool(e)

        class FakeMenu:
            SEPARATOR = "SEPARATOR"

            def __init__(self, *items):
                self.items = list(items)

        fake = types.ModuleType("pystray")
        fake.Menu = FakeMenu
        fake.MenuItem = FakeMenuItem
        sys.modules["pystray"] = fake

    def tearDown(self):
        if self._real_pystray is None:
            sys.modules.pop("pystray", None)
        else:
            sys.modules["pystray"] = self._real_pystray

    def _fake_app(self, running=frozenset(), tokens=frozenset(), with_resona=False,
                  external=frozenset()):
        from tray_app import config as cfg
        app = mock.Mock()
        mods = [
            _platform_module("127.0.0.1", 8082),
            _ableton_module("127.0.0.1", 8083),
        ]
        if with_resona:
            mods.append(_resona_module("127.0.0.1", 8084))
        app.modules.return_value = mods
        app.is_running.side_effect = lambda k: k in running
        # module_running = owned OR already listening on the endpoint
        # (another tray instance / a manual launch).
        app.module_running.side_effect = lambda k: k in running or k in external
        app.module_starting.side_effect = lambda k: False
        app.module_has_token.side_effect = lambda k: k in tokens
        app.settings = cfg.Settings(host="127.0.0.1", port=8082)
        app.settings.autostart = False
        return app

    def _menu_items(self, app):
        from tray_app.tray_ui import TrayUI
        ui = TrayUI(app)
        return ui._build_menu().items

    def test_header_is_name_and_version_and_disabled(self):
        from tray_app import __version__
        from tray_app.config import APP_NAME
        items = self._menu_items(self._fake_app())
        header = items[0]
        self.assertEqual(header.text, f"{APP_NAME} {__version__}")
        self.assertFalse(header.enabled)

    def test_per_server_start_stop_enabled_state(self):
        items = self._menu_items(self._fake_app(running={"platform"}))
        by_text = {i.text: i for i in items if hasattr(i, "text")}
        # Platform running: its Start is disabled, its Stop enabled.
        self.assertFalse(by_text["Start MCP"].enabled)
        self.assertTrue(by_text["Stop MCP"].enabled)
        # Ableton stopped: its Start is enabled, its Stop disabled.
        self.assertTrue(by_text["Start Ableton MCP"].enabled)
        self.assertFalse(by_text["Stop Ableton MCP"].enabled)

    def test_start_stop_enabled_state_for_externally_running_server(self):
        # A server started outside this tray (the old venv tray still
        # holding 8082 on 6 Dec 2026): Start must be disabled and
        # Stop enabled — the menu shows the real state instead of
        # offering a Start that fails with the bind error (code 3).
        items = self._menu_items(self._fake_app(external={"platform"}))
        by_text = {i.text: i for i in items if hasattr(i, "text")}
        self.assertFalse(by_text["Start MCP"].enabled)
        self.assertTrue(by_text["Stop MCP"].enabled)
        self.assertTrue(by_text["Start Ableton MCP"].enabled)
        self.assertFalse(by_text["Stop Ableton MCP"].enabled)

    def test_copy_token_items_are_labelled_per_module_and_greyed_out(self):
        # Only the platform module has a token saved.
        items = self._menu_items(self._fake_app(tokens={"platform"}))
        by_text = {i.text: i for i in items if hasattr(i, "text")}
        self.assertIn("Copy MCP token", by_text)
        self.assertIn("Copy Ableton MCP token", by_text)
        self.assertTrue(by_text["Copy MCP token"].enabled)
        self.assertFalse(by_text["Copy Ableton MCP token"].enabled)

    def test_show_output_per_server(self):
        items = self._menu_items(self._fake_app())
        texts = [i.text for i in items if hasattr(i, "text")]
        self.assertIn("Show MCP output", texts)
        self.assertIn("Show Ableton MCP output", texts)

    def test_resona_menu_items_when_module_present(self):
        # On macOS the tray menu gets the same per-server Start/Stop,
        # Copy-token and Show-output items for Resona as for the other
        # modules; on Windows it has none of them.
        items = self._menu_items(self._fake_app(with_resona=True))
        texts = [i.text for i in items if hasattr(i, "text")]
        self.assertIn("Start Resona MCP", texts)
        self.assertIn("Stop Resona MCP", texts)
        self.assertIn("Copy Resona MCP token", texts)
        self.assertIn("Show Resona MCP output", texts)
        items = self._menu_items(self._fake_app(with_resona=False))
        texts = [i.text for i in items if hasattr(i, "text")]
        self.assertNotIn("Start Resona MCP", texts)
        self.assertNotIn("Copy Resona MCP token", texts)


class TestLogWindowClose(unittest.TestCase):
    """Regression test for the log-window close bug: the Settings
    dialog holds a modal grab, and the output window opened from it
    must not be stuck — opening it releases the grab."""

    def test_output_window_from_settings_releases_the_grab(self):
        import tkinter as tk
        from tkinter import ttk
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("tkinter needs a display (run under Xvfb)")
        root.withdraw()
        try:
            from tray_app import config as cfg
            from tray_app import output_ui, secrets as secrets_mod
            from tray_app import settings_ui
            import tempfile
            with tempfile.TemporaryDirectory() as d:
                with mock.patch.object(cfg, "config_path",
                                       return_value=Path(d) / "config.json"):
                    settings = cfg.Settings(host="127.0.0.1", port=8082)
                    fake = FakeSecrets()
                    secrets_mod.set_backend_for_test(fake)
                    try:
                        state = {}

                        def on_show_output(key):
                            log = Path(d) / f"server-{key}.log"
                            log.write_text("[server] hi\n", encoding="utf-8")
                            state["output"] = output_ui.show_output_window(
                                root, log, title=f"Test — {key} output")

                        def step_open():
                            # Find the Settings window and click its
                            # "Show ... output" button.
                            for w in root.winfo_children():
                                if isinstance(w, tk.Toplevel) and "Settings" in (w.title() or ""):
                                    state["settings_win"] = w
                                    for child in self._walk(w):
                                        if isinstance(child, ttk.Button) and "output" in (child.cget("text") or "").lower():
                                            child.invoke()
                                            break
                                    break
                            root.after(200, step_check)

                        def step_check():
                            # The grab must be released: that is what
                            # makes the output window clickable.
                            win = state.get("settings_win")
                            if win is not None and win.winfo_exists():
                                state["grab"] = win.grab_status()
                            out = state.get("output")
                            if out is not None and out.winfo_exists():
                                # The output window's own Close button works.
                                for child in self._walk(out):
                                    if isinstance(child, ttk.Button) and child.cget("text") == "Close":
                                        child.invoke()
                                        break
                                state["output_closed"] = not out.winfo_exists()
                            root.after(200, step_finish)

                        def step_finish():
                            for w in list(root.winfo_children()):
                                if isinstance(w, tk.Toplevel):
                                    try:
                                        w.destroy()
                                    except tk.TclError:
                                        pass

                        root.after(200, step_open)
                        settings_ui.show_settings(
                            root, settings, on_saved=lambda s: None,
                            on_show_output=on_show_output)
                        self.assertIn("output", state, "output window was never opened")
                        self.assertIsNone(state.get("grab"),
                                          "Settings still holds the grab — the output window cannot be clicked")
                        self.assertTrue(state.get("output_closed"),
                                        "output window Close button did not close it")
                    finally:
                        secrets_mod.set_backend_for_test(None)
        finally:
            try:
                root.destroy()
            except tk.TclError:
                pass

    @staticmethod
    def _walk(widget):
        yield widget
        for child in widget.winfo_children():
            yield from TestLogWindowClose._walk(child)


class TestTaskbar(unittest.TestCase):
    def test_listener_is_none_off_windows(self):
        from tray_app import taskbar
        with mock.patch.object(taskbar.platform, "system", return_value="Linux"):
            self.assertIsNone(taskbar.start_taskbar_created_listener(lambda: None))


class TestRunTrayEntryPoint(unittest.TestCase):
    def test_pyw_does_not_use_runpy(self):
        # The PyInstaller exe failed with "can't find '_main_'" because
        # run-tray.pyw used runpy.run_path on a source file that does
        # not exist in the frozen bundle. The entry point must import
        # the app directly.
        source = (Path(__file__).resolve().parent.parent / "run-tray.pyw").read_text()
        # Check the code, not the docstring (which explains the rule).
        code = source.split('"""', 2)[-1] if source.count('"""') >= 2 else source
        self.assertNotIn("runpy", code)
        self.assertNotIn("run_path", code)
        self.assertIn("from tray_app.app import main", source)


class TestDefaultOff(unittest.TestCase):
    def test_app_run_never_starts_server_directly(self):
        # Static invariant (v1.2.0): run() itself must not call
        # start_server() or controller.start() directly. The only
        # auto-start is the platform server, via the background
        # _startup_sequence_windows thread -> _autostart_platform_server
        # (Windows only, gated on the Tailscale IP). Ableton/Resona
        # are never auto-started. (Comments may mention the name;
        # strip them.)
        source = (Path(__file__).resolve().parent.parent / "tray_app" / "app.py").read_text()
        # run() only: up to the next method definition at the same indent.
        run_body = source.split("def run(self)")[1].split("\n    def ", 1)[0]
        code_lines = [ln for ln in run_body.splitlines()
                      if not ln.strip().startswith("#")]
        code = "\n".join(code_lines)
        self.assertNotIn("start_server(", code)
        self.assertNotIn("controller.start(", code)
        self.assertIn("OFF by default", run_body)

    def test_autostart_path_only_targets_platform(self):
        # The auto-start helper must only ever start the platform
        # module — never Ableton/Resona — and must never open the
        # Settings dialog at boot.
        source = (Path(__file__).resolve().parent.parent / "tray_app" / "app.py").read_text()
        auto_body = source.split("def _autostart_platform_server(self)")[1].split("\n    def ", 1)[0]
        self.assertIn("PLATFORM_KEY", auto_body)
        self.assertNotIn("ABLETON_KEY", auto_body)
        self.assertNotIn("RESONA_KEY", auto_body)
        self.assertNotIn("open_settings", auto_body)

    def test_startup_sequence_is_windows_only(self):
        # The background startup sequence (Tailscale UI + IP wait +
        # platform auto-start) must only run on Windows; the Mac path
        # keeps every server OFF.
        source = (Path(__file__).resolve().parent.parent / "tray_app" / "app.py").read_text()
        run_body = source.split("def run(self)")[1].split("\n    def ", 1)[0]
        self.assertIn('_startup_sequence_windows', run_body)
        self.assertIn('platform.system() == "Windows"', run_body)


class TestExport(unittest.TestCase):
    def test_export_includes_tokens_and_round_trips(self):
        from tray_app import config as cfg
        from tray_app import export as export_mod
        from tray_app import secrets as secrets_mod
        fake = FakeSecrets()
        secrets_mod.set_backend_for_test(fake)
        try:
            fake.save_token_for("mcp-auth-token", "platform-token")
            fake.save_token_for("ableton-mcp-auth-token", "ableton-token")
            with mock.patch.object(cfg, "config_path") as mock_path:
                import tempfile
                with tempfile.TemporaryDirectory() as d:
                    mock_path.return_value = Path(d) / "config.json"
                    settings = cfg.Settings(host="1.2.3.4", port=8082, autostart=True)
                    data = export_mod.export_data_for_settings(
                        settings, secrets_mod.load_token_for)
                    # Round-trip: JSON out and back in is identical.
                    data2 = json.loads(json.dumps(data))
                    self.assertEqual(data, data2)
                    # It matches what Settings shows.
                    self.assertEqual(data["autostart"], True)
                    by_key = {s["key"]: s for s in data["servers"]}
                    self.assertEqual(by_key["platform"]["host"], "1.2.3.4")
                    self.assertEqual(by_key["platform"]["port"], 8082)
                    self.assertEqual(by_key["platform"]["name"], "MCP")
                    self.assertEqual(by_key["platform"]["kind"], "platform")
                    self.assertEqual(by_key["platform"]["token"], "platform-token")
                    self.assertTrue(by_key["platform"]["token_present"])
                    self.assertEqual(by_key["ableton"]["token"], "ableton-token")
                    self.assertEqual(by_key["ableton"]["port"], 8083)
                    # The plaintext-token warning travels with the file.
                    self.assertIn("plain text", data["_warning"])
        finally:
            secrets_mod.set_backend_for_test(None)

    def test_export_without_token_records_null(self):
        from tray_app import config as cfg
        from tray_app import export as export_mod
        from tray_app import secrets as secrets_mod
        fake = FakeSecrets()
        secrets_mod.set_backend_for_test(fake)
        try:
            with mock.patch.object(cfg, "config_path") as mock_path:
                import tempfile
                with tempfile.TemporaryDirectory() as d:
                    mock_path.return_value = Path(d) / "config.json"
                    settings = cfg.Settings(host="127.0.0.1", port=8082)
                    data = export_mod.export_data_for_settings(
                        settings, secrets_mod.load_token_for)
                    by_key = {s["key"]: s for s in data["servers"]}
                    self.assertIsNone(by_key["platform"]["token"])
                    self.assertFalse(by_key["platform"]["token_present"])
        finally:
            secrets_mod.set_backend_for_test(None)

    def test_write_export_file_writes_only_the_picked_path(self):
        from tray_app import export as export_mod
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "sub" / "export.json"
            data = export_mod.build_export_data(
                "MacMCP", "1.0.0", False,
                [{"key": "platform", "name": "MCP", "kind": "platform",
                  "host": "127.0.0.1", "port": 8082, "token": "tok",
                  "token_present": True}])
            self.assertFalse(target.exists())
            written = export_mod.write_export_file(target, data)
            self.assertEqual(written, target)
            self.assertEqual(json.loads(target.read_text()), data)
            # Nothing else was created in the directory.
            self.assertEqual([p.name for p in Path(d).rglob("*") if p.is_file()],
                             ["export.json"])

    def test_export_never_logs_tokens(self):
        # The export module must not log at all: the data it handles
        # contains plaintext tokens, so no log call may exist.
        source = (Path(__file__).resolve().parent.parent / "tray_app" / "export.py").read_text()
        self.assertNotIn("import logging", source)
        self.assertNotIn("logger", source)
        self.assertNotIn("print(", source)


class TestPathFix(unittest.TestCase):
    def test_noop_on_windows(self):
        from tray_app import pathfix
        with mock.patch.object(pathfix.platform, "system", return_value="Windows"):
            self.assertEqual(pathfix.extra_path_dirs(), [])
            with mock.patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}):
                self.assertEqual(pathfix.ensure_tool_path(), [])
                self.assertEqual(os.environ["PATH"], "/usr/bin:/bin")

    def test_ensure_adds_existing_dirs_in_order_and_is_idempotent(self):
        from tray_app import pathfix
        existing = {"/opt/homebrew/bin", "/usr/local/bin", "/opt/local/bin",
                    os.path.expanduser("~/.local/bin"), os.path.expanduser("~/.cargo/bin")}
        with mock.patch.object(pathfix.platform, "system", return_value="Darwin"), \
             mock.patch.object(pathfix.Path, "is_dir",
                               new=lambda self: str(self) in existing):
            with mock.patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}):
                added = pathfix.ensure_tool_path()
                expected = [os.path.expanduser(d) for d in pathfix.POSIX_EXTRA_DIRS]
                self.assertEqual(added, expected)
                parts = os.environ["PATH"].split(os.pathsep)
                # Prepended in listed order: Homebrew first.
                self.assertEqual(parts[:5], expected)
                self.assertEqual(parts[5:], ["/usr/bin", "/bin"])
                # Second call adds nothing.
                self.assertEqual(pathfix.ensure_tool_path(), [])
                self.assertEqual(os.environ["PATH"].split(os.pathsep), parts)

    def test_ensure_skips_missing_dirs(self):
        from tray_app import pathfix
        with mock.patch.object(pathfix.platform, "system", return_value="Darwin"), \
             mock.patch.object(pathfix.Path, "is_dir", return_value=False):
            with mock.patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}):
                self.assertEqual(pathfix.ensure_tool_path(), [])
                self.assertEqual(os.environ["PATH"], "/usr/bin:/bin")

    def test_find_tool_uses_extended_path(self):
        from tray_app import pathfix
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            uvx = Path(d) / "uvx"
            uvx.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            uvx.chmod(0o755)
            with mock.patch.object(pathfix, "extra_path_dirs", return_value=[d]), \
                 mock.patch.object(pathfix.Path, "is_dir", return_value=True), \
                 mock.patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}):
                self.assertEqual(pathfix.find_tool("uvx"), str(uvx))
                self.assertIsNone(pathfix.find_tool("definitely-not-a-tool"))

    def test_main_calls_ensure_tool_path(self):
        # Static invariant (same style as TestDefaultOff): every
        # entry point goes through main(), and main() must extend the
        # PATH before any server can be started.
        source = (Path(__file__).resolve().parent.parent / "tray_app" / "app.py").read_text()
        main_body = source.split("def main")[1]
        self.assertIn("ensure_tool_path()", main_body)
        self.assertLess(main_body.index("ensure_tool_path()"),
                        main_body.index("TrayApp().run()"))


class TestSettingsStartStop(unittest.TestCase):
    """Settings dialog per-module Start/Stop buttons (tkinter, Xvfb)."""

    @staticmethod
    def _walk(widget):
        yield widget
        for child in widget.winfo_children():
            yield from TestSettingsStartStop._walk(child)

    @staticmethod
    def _buttons(win):
        from tkinter import ttk
        return [w for w in TestSettingsStartStop._walk(win)
                if isinstance(w, ttk.Button)]

    def test_start_stop_buttons_reflect_state_and_call_callback(self):
        import tkinter as tk
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("tkinter needs a display (run under Xvfb)")
        root.withdraw()
        try:
            from tray_app import config as cfg
            from tray_app import secrets as secrets_mod
            from tray_app import settings_ui
            import tempfile
            with tempfile.TemporaryDirectory() as d:
                with mock.patch.object(cfg, "config_path",
                                       return_value=Path(d) / "config.json"):
                    settings = cfg.Settings(host="127.0.0.1", port=8082)
                    fake = FakeSecrets()
                    secrets_mod.set_backend_for_test(fake)
                    try:
                        state = {"running": set(), "called": []}

                        def on_start_stop(key):
                            state["called"].append(key)

                        def is_running(key):
                            return key in state["running"]

                        def step_click():
                            for w in root.winfo_children():
                                if isinstance(w, tk.Toplevel) and "Settings" in (w.title() or ""):
                                    state["win"] = w
                                    for b in self._buttons(w):
                                        if b.cget("text") == "Start MCP":
                                            b.invoke()
                                            break
                                    break
                            root.after(300, step_check_clicked)

                        def step_check_clicked():
                            self.assertEqual(state["called"], ["platform"])
                            # Now the server is running: the polling
                            # refresh must flip the label to Stop.
                            state["running"] = {"platform"}
                            root.after(800, step_check_label)

                        def step_check_label():
                            win = state.get("win")
                            labels = [b.cget("text") for b in self._buttons(win)]
                            self.assertIn("Stop MCP", labels)
                            self.assertNotIn("Start MCP", labels)
                            # Ableton is still stopped.
                            self.assertIn("Start Ableton MCP", labels)
                            root.after(100, step_finish)

                        def step_finish():
                            for w in list(root.winfo_children()):
                                if isinstance(w, tk.Toplevel):
                                    try:
                                        w.destroy()
                                    except tk.TclError:
                                        pass

                        root.after(200, step_click)
                        settings_ui.show_settings(
                            root, settings, on_saved=lambda s: None,
                            on_start_stop=on_start_stop, is_running=is_running)
                        self.assertEqual(state["called"], ["platform"])
                    finally:
                        secrets_mod.set_backend_for_test(None)
        finally:
            try:
                root.destroy()
            except tk.TclError:
                pass

    def test_no_start_stop_buttons_without_callbacks(self):
        # Backward compatible: callers that do not pass the callbacks
        # get the old dialog with no Start/Stop buttons.
        import tkinter as tk
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("tkinter needs a display (run under Xvfb)")
        root.withdraw()
        try:
            from tray_app import config as cfg
            from tray_app import secrets as secrets_mod
            from tray_app import settings_ui
            import tempfile
            with tempfile.TemporaryDirectory() as d:
                with mock.patch.object(cfg, "config_path",
                                       return_value=Path(d) / "config.json"):
                    settings = cfg.Settings(host="127.0.0.1", port=8082)
                    fake = FakeSecrets()
                    secrets_mod.set_backend_for_test(fake)
                    try:
                        state = {}

                        def step_check():
                            for w in root.winfo_children():
                                if isinstance(w, tk.Toplevel) and "Settings" in (w.title() or ""):
                                    state["win"] = w
                                    labels = [b.cget("text") for b in self._buttons(w)]
                                    state["labels"] = labels
                                    break
                            root.after(100, step_finish)

                        def step_finish():
                            for w in list(root.winfo_children()):
                                if isinstance(w, tk.Toplevel):
                                    try:
                                        w.destroy()
                                    except tk.TclError:
                                        pass

                        root.after(200, step_check)
                        settings_ui.show_settings(
                            root, settings, on_saved=lambda s: None)
                        labels = state.get("labels", [])
                        self.assertNotIn("Start MCP", labels)
                        self.assertNotIn("Stop MCP", labels)
                        self.assertIn("Export…", labels)
                    finally:
                        secrets_mod.set_backend_for_test(None)
        finally:
            try:
                root.destroy()
            except tk.TclError:
                pass

    def test_toggle_server_uses_same_start_stop_path(self):
        # toggle_server must call the same start_server / stop_server
        # the tray menu calls — not a separate start path.
        from tray_app.app import TrayApp

        class SyncThread:
            def __init__(self, target=None, args=(), daemon=None, **kw):
                self._target = target
                self._args = args

            def start(self):
                self._target(*self._args)

        app = TrayApp.__new__(TrayApp)
        app.controllers = {
            "platform": mock.Mock(is_running=False, is_starting=False),
            "ableton": mock.Mock(is_running=True, is_starting=False)}
        # toggle_server decides on module_running (owned OR already
        # listening), not is_running.
        app.module_running = mock.Mock(side_effect=lambda k: k == "ableton")
        app.start_server = mock.Mock()
        app.stop_server = mock.Mock()
        with mock.patch("threading.Thread", SyncThread):
            TrayApp.toggle_server(app, "platform")
            app.start_server.assert_called_once_with("platform")
            app.stop_server.assert_not_called()
            TrayApp.toggle_server(app, "ableton")
            app.stop_server.assert_called_once_with("ableton")


class TestSettingsExportButton(unittest.TestCase):
    """Export button in the Settings dialog (tkinter, Xvfb)."""

    @staticmethod
    def _walk(widget):
        yield widget
        for child in widget.winfo_children():
            yield from TestSettingsExportButton._walk(child)

    def test_export_button_writes_json_matching_dialog(self):
        import tkinter as tk
        from tkinter import ttk
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("tkinter needs a display (run under Xvfb)")
        root.withdraw()
        try:
            from tray_app import config as cfg
            from tray_app import secrets as secrets_mod
            from tray_app import settings_ui
            import tempfile
            with tempfile.TemporaryDirectory() as d:
                with mock.patch.object(cfg, "config_path",
                                       return_value=Path(d) / "config.json"):
                    settings = cfg.Settings(host="1.2.3.4", port=8082)
                    fake = FakeSecrets()
                    fake.save_token_for("mcp-auth-token", "platform-token")
                    fake.save_token_for("ableton-mcp-auth-token", "ableton-token")
                    secrets_mod.set_backend_for_test(fake)
                    try:
                        export_path = Path(d) / "export.json"
                        state = {}
                        with mock.patch.object(
                                settings_ui.filedialog, "asksaveasfilename",
                                return_value=str(export_path)), \
                             mock.patch.object(
                                 settings_ui.messagebox, "showinfo") as showinfo:
                            def step_click():
                                for w in root.winfo_children():
                                    if isinstance(w, tk.Toplevel) and "Settings" in (w.title() or ""):
                                        state["win"] = w
                                        for b in self._walk(w):
                                            if isinstance(b, ttk.Button) and b.cget("text") == "Export…":
                                                b.invoke()
                                                break
                                        break
                                root.after(300, step_check)

                            def step_check():
                                state["data"] = json.loads(export_path.read_text())
                                # The post-export warning must be shown.
                                self.assertTrue(showinfo.called)
                                root.after(100, step_finish)

                            def step_finish():
                                for w in list(root.winfo_children()):
                                    if isinstance(w, tk.Toplevel):
                                        try:
                                            w.destroy()
                                        except tk.TclError:
                                            pass

                            root.after(200, step_click)
                            settings_ui.show_settings(
                                root, settings, on_saved=lambda s: None)
                        data = state["data"]
                        # Round-trip: the file matches the dialog.
                        self.assertEqual(data["autostart"], False)
                        by_key = {s["key"]: s for s in data["servers"]}
                        self.assertEqual(by_key["platform"]["host"], "1.2.3.4")
                        self.assertEqual(by_key["platform"]["port"], 8082)
                        self.assertEqual(by_key["platform"]["token"], "platform-token")
                        self.assertEqual(by_key["ableton"]["token"], "ableton-token")
                        self.assertIn("plain text", data["_warning"])
                    finally:
                        secrets_mod.set_backend_for_test(None)
        finally:
            try:
                root.destroy()
            except tk.TclError:
                pass

    def test_export_with_bad_port_writes_nothing(self):
        import tkinter as tk
        from tkinter import ttk
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("tkinter needs a display (run under Xvfb)")
        root.withdraw()
        try:
            from tray_app import config as cfg
            from tray_app import secrets as secrets_mod
            from tray_app import settings_ui
            import tempfile
            with tempfile.TemporaryDirectory() as d:
                with mock.patch.object(cfg, "config_path",
                                       return_value=Path(d) / "config.json"):
                    settings = cfg.Settings(host="127.0.0.1", port=8082)
                    fake = FakeSecrets()
                    secrets_mod.set_backend_for_test(fake)
                    try:
                        export_path = Path(d) / "export.json"
                        state = {}
                        with mock.patch.object(
                                settings_ui.filedialog, "asksaveasfilename",
                                return_value=str(export_path)), \
                             mock.patch.object(
                                 settings_ui.messagebox, "showerror") as showerror, \
                             mock.patch.object(
                                 settings_ui.messagebox, "showinfo"):
                            def step_break_port():
                                for w in root.winfo_children():
                                    if isinstance(w, tk.Toplevel) and "Settings" in (w.title() or ""):
                                        state["win"] = w
                                        # Break the platform port field.
                                        for child in self._walk(w):
                                            if isinstance(child, ttk.Entry):
                                                # The first entry is the platform token;
                                                # find the port entry by its value.
                                                if child.get() == "8082":
                                                    child.delete(0, "end")
                                                    child.insert(0, "abc")
                                                    break
                                        for b in self._walk(w):
                                            if isinstance(b, ttk.Button) and b.cget("text") == "Export…":
                                                b.invoke()
                                                break
                                        break
                                root.after(300, step_check)

                            def step_check():
                                state["error_shown"] = showerror.called
                                state["file_exists"] = export_path.exists()
                                root.after(100, step_finish)

                            def step_finish():
                                for w in list(root.winfo_children()):
                                    if isinstance(w, tk.Toplevel):
                                        try:
                                            w.destroy()
                                        except tk.TclError:
                                            pass

                            root.after(200, step_break_port)
                            settings_ui.show_settings(
                                root, settings, on_saved=lambda s: None)
                        self.assertTrue(state["error_shown"])
                        self.assertFalse(state["file_exists"])
                    finally:
                        secrets_mod.set_backend_for_test(None)
        finally:
            try:
                root.destroy()
            except tk.TclError:
                pass


class TestHiddenConsole(unittest.TestCase):
    """Item 2: the server subprocess must not pop a console window on
    Windows — not for uvx itself and not for anything it spawns
    (uvx -> uv / python). CREATE_NO_WINDOW alone leaves uvx with no
    console, so the grandchild gets a new VISIBLE one; the fix is a
    hidden console for the whole tree (CREATE_NEW_CONSOLE +
    STARTUPINFO SW_HIDE)."""

    class _FakeStartupInfo:
        def __init__(self):
            self.dwFlags = 0
            self.wShowWindow = None

    def _start_with_mocked_popen(self, system):
        controller = server.ServerController(_platform_module(), log=lambda m: None)
        proc = mock.Mock()
        proc.poll.return_value = None
        proc.stdout = []
        captured = {}
        probe_calls = {"n": 0}

        def fake_probe(host, port, timeout=3.0):
            # First call is start()'s port-in-use check (port free);
            # later calls are the wait loop (endpoint answers).
            probe_calls["n"] += 1
            return probe_calls["n"] > 1

        def fake_popen(cmd, **kwargs):
            captured.update(kwargs)
            return proc

        patches = [
            mock.patch("platform.system", return_value=system),
            mock.patch("tray_app.server.subprocess.Popen", fake_popen),
            mock.patch("tray_app.server.probe_running", fake_probe),
            mock.patch.object(server.subprocess, "STARTUPINFO",
                              self._FakeStartupInfo, create=True),
            mock.patch.object(server.subprocess, "STARTF_USESHOWWINDOW",
                              0x00000001, create=True),
            mock.patch.object(server.subprocess, "SW_HIDE", 0, create=True),
        ]
        for p in patches:
            p.start()
        try:
            ok, msg = controller.start("some-token")
        finally:
            for p in reversed(patches):
                p.stop()
        return ok, msg, captured

    def test_start_hides_console_on_windows(self):
        ok, msg, captured = self._start_with_mocked_popen("Windows")
        self.assertTrue(ok, msg)
        flags = captured.get("creationflags", 0)
        # CREATE_NEW_CONSOLE (0x10): the tree gets a console of its own…
        self.assertEqual(flags & 0x00000010, 0x00000010)
        # …but NOT the old flags: CREATE_NO_WINDOW leaves the
        # grandchild console-less (visible window), DETACHED_PROCESS
        # cannot combine with CREATE_NEW_CONSOLE.
        self.assertEqual(flags & 0x08000000, 0)  # CREATE_NO_WINDOW
        self.assertEqual(flags & 0x00000008, 0)  # DETACHED_PROCESS
        # …and the console window itself is created hidden.
        self.assertIn("startupinfo", captured)
        info = captured["startupinfo"]
        self.assertEqual(info.dwFlags & 0x00000001, 0x00000001)  # STARTF_USESHOWWINDOW
        self.assertEqual(info.wShowWindow, 0)  # SW_HIDE
        self.assertNotIn("start_new_session", captured)

    def test_start_uses_new_session_off_windows(self):
        ok, msg, captured = self._start_with_mocked_popen("Linux")
        self.assertTrue(ok, msg)
        self.assertNotIn("creationflags", captured)
        self.assertNotIn("startupinfo", captured)
        self.assertTrue(captured.get("start_new_session"))


class TestExternalRunning(unittest.TestCase):
    """Item 1 (server side): detect a server that is already
    listening and stop it, instead of offering Start and failing
    with the bind error."""

    NETSTAT = (
        "Active Connections\r\n"
        "  Proto  Local Address          Foreign Address        State           PID\r\n"
        "  TCP    100.64.0.1:8082     0.0.0.0:0              LISTENING       1234\r\n"
        "  TCP    0.0.0.0:8083           0.0.0.0:0              LISTENING       5678\r\n"
        "  TCP    100.64.0.1:8082     10.0.0.2:50000         ESTABLISHED     9999\r\n"
        "  UDP    0.0.0.0:5353           *:*                                    1111\r\n"
    )

    def test_find_listener_pids_windows_parses_netstat(self):
        self.assertEqual(server.find_listener_pids_windows(self.NETSTAT, 8082), [1234])
        self.assertEqual(server.find_listener_pids_windows(self.NETSTAT, 8083), [5678])
        self.assertEqual(server.find_listener_pids_windows(self.NETSTAT, 9999), [])
        self.assertEqual(server.find_listener_pids_windows("", 8082), [])

    def test_find_listener_pids_posix_parses_lsof(self):
        self.assertEqual(server.find_listener_pids_posix("1234\n5678\n"), [1234, 5678])
        self.assertEqual(server.find_listener_pids_posix("  \n"), [])
        self.assertEqual(server.find_listener_pids_posix("abc\n1234\n"), [1234])

    def test_is_external_running_property(self):
        controller = server.ServerController(_platform_module(), log=lambda m: None)
        with mock.patch("tray_app.server.probe_running", return_value=False):
            self.assertFalse(controller.is_external_running)
        with mock.patch("tray_app.server.probe_running", return_value=True):
            self.assertTrue(controller.is_external_running)  # no owned proc
        proc = mock.Mock()
        proc.poll.return_value = None
        controller._proc = proc
        with mock.patch("tray_app.server.probe_running", return_value=True):
            self.assertFalse(controller.is_external_running)  # owned

    def test_stop_when_nothing_running(self):
        controller = server.ServerController(_platform_module(), log=lambda m: None)
        with mock.patch("tray_app.server.probe_running", return_value=False):
            ok, msg = controller.stop()
            self.assertTrue(ok)
            self.assertIn("not running", msg)

    def test_stop_stops_externally_running_server(self):
        controller = server.ServerController(_platform_module(), log=lambda m: None)
        with mock.patch("tray_app.server.probe_running", return_value=True), \
             mock.patch("tray_app.server.stop_external_listener",
                        return_value=(True, "Stopped the server that was already running.")) as stop_ext:
            ok, msg = controller.stop()
            self.assertTrue(ok)
            stop_ext.assert_called_once_with("127.0.0.1", 8082)

    def test_stop_reports_external_stop_failure(self):
        controller = server.ServerController(_platform_module(), log=lambda m: None)
        with mock.patch("tray_app.server.probe_running", return_value=True), \
             mock.patch("tray_app.server.stop_external_listener",
                        return_value=(False, "Could not stop the server.")):
            ok, msg = controller.stop()
            self.assertFalse(ok)
            self.assertIn("Could not stop", msg)


class TestDesktopReady(unittest.TestCase):
    """Items 3 + 4: the tray icon can only be created once the
    desktop is ready (Explorer's tray window). At login on the ROG
    the shell lags boot by ~23 s, and a launch from a
    non-interactive session has no desktop at all.
    v1.2.1: readiness is the tray window alone — the session check
    kept reporting non-interactive for an interactive Explorer
    launch on the ROG, so the wait timed out and the icon never
    appeared even though Shell_TrayWnd existed."""

    def test_checks_are_true_off_windows(self):
        from tray_app import taskbar
        with mock.patch.object(taskbar.platform, "system", return_value="Linux"):
            self.assertTrue(taskbar.is_interactive_session())
            self.assertTrue(taskbar.tray_window_exists())
            self.assertTrue(taskbar.desktop_ready())

    def test_wait_returns_immediately_when_ready(self):
        from tray_app import taskbar
        calls = []

        def ready():
            calls.append(1)
            return True

        self.assertTrue(taskbar.wait_for_desktop_ready(
            timeout=5, interval=0.01, is_ready=ready))
        self.assertEqual(len(calls), 1)

    def test_wait_polls_until_ready(self):
        from tray_app import taskbar
        state = {"n": 0}

        def ready():
            state["n"] += 1
            return state["n"] >= 3

        self.assertTrue(taskbar.wait_for_desktop_ready(
            timeout=5, interval=0.001, is_ready=ready))
        self.assertEqual(state["n"], 3)

    def test_wait_times_out_and_returns_false(self):
        from tray_app import taskbar
        logs = []
        self.assertFalse(taskbar.wait_for_desktop_ready(
            timeout=0.05, interval=0.01, is_ready=lambda: False,
            log=logs.append))
        self.assertTrue(any("Waiting" in m for m in logs))
        self.assertTrue(any("did not become ready" in m for m in logs))


class TestAutostartStale(unittest.TestCase):
    """Item 4: the stale pre-rename autostart entries must not
    survive next to winMCP.lnk (both would launch on every boot and
    fight over the server port)."""

    def test_set_windows_autostart_removes_stale_shortcuts(self):
        from tray_app import autostart
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            startup = (Path(d) / "Microsoft" / "Windows" / "Start Menu"
                       / "Programs" / "Startup")
            startup.mkdir(parents=True)
            (startup / "MCP Tray.lnk").write_text("stale", encoding="utf-8")
            (startup / "MCP-Tray.lnk").write_text("stale", encoding="utf-8")
            with mock.patch.dict(os.environ, {"APPDATA": d}), \
                 mock.patch.object(autostart.subprocess, "run") as run:
                autostart.set_windows_autostart(True)
            self.assertFalse((startup / "MCP Tray.lnk").exists())
            self.assertFalse((startup / "MCP-Tray.lnk").exists())
            self.assertTrue(run.called)  # the new shortcut was still attempted

    def test_disable_autostart_also_removes_stale_shortcuts(self):
        from tray_app import autostart
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            startup = (Path(d) / "Microsoft" / "Windows" / "Start Menu"
                       / "Programs" / "Startup")
            startup.mkdir(parents=True)
            (startup / "MCP Tray.lnk").write_text("stale", encoding="utf-8")
            (startup / "winMCP.lnk").write_text("current", encoding="utf-8")
            with mock.patch.dict(os.environ, {"APPDATA": d}):
                autostart.set_windows_autostart(False)
            self.assertFalse((startup / "MCP Tray.lnk").exists())
            self.assertFalse((startup / "winMCP.lnk").exists())


class TestImport(unittest.TestCase):
    """Item 5: Import is the mirror of Export — same JSON document,
    read back in. Tokens go to the secret store, never to a file."""

    def _export_doc(self):
        from tray_app import export as export_mod
        return export_mod.build_export_data(
            "winMCP", "1.1.0", True,
            [{"key": "platform", "name": "MCP", "kind": "platform",
              "host": "1.2.3.4", "port": 8082, "token": "platform-token",
              "token_present": True},
             {"key": "ableton", "name": "Ableton MCP", "kind": "ableton",
              "host": "5.6.7.8", "port": 8083, "token": "ableton-token",
              "token_present": True}])

    def test_export_round_trips_through_import(self):
        from tray_app import config as cfg
        from tray_app import importer as importer_mod
        from tray_app import secrets as secrets_mod
        fake = FakeSecrets()
        secrets_mod.set_backend_for_test(fake)
        try:
            with mock.patch.object(cfg, "config_path") as mock_path:
                import tempfile
                with tempfile.TemporaryDirectory() as d:
                    mock_path.return_value = Path(d) / "config.json"
                    settings = cfg.Settings(host="127.0.0.1", port=8082)
                    data = importer_mod.parse_import_data(self._export_doc())
                    setter_calls = []
                    updated = importer_mod.apply_import_data(
                        settings, data, fake.save_token_for,
                        autostart_setter=lambda v: setter_calls.append(v))
                    self.assertEqual(sorted(updated), ["ableton", "platform"])
                    self.assertEqual(settings.host, "1.2.3.4")
                    self.assertEqual(settings.port, 8082)
                    self.assertEqual(settings.module("ableton").host, "5.6.7.8")
                    self.assertEqual(settings.module("ableton").port, 8083)
                    self.assertTrue(settings.autostart)
                    self.assertEqual(setter_calls, [True])
                    self.assertEqual(fake.load_token_for("mcp-auth-token"),
                                     "platform-token")
                    self.assertEqual(fake.load_token_for("ableton-mcp-auth-token"),
                                     "ableton-token")
                    # And the saved settings reload with the same values.
                    reloaded = cfg.Settings.load()
                    self.assertEqual(reloaded.host, "1.2.3.4")
                    self.assertEqual(reloaded.module("ableton").host, "5.6.7.8")
        finally:
            secrets_mod.set_backend_for_test(None)

    def test_parse_rejects_malformed_documents(self):
        from tray_app import importer as importer_mod
        bad_docs = [
            [], "nope", None,
            {"servers": "nope"},
            {"servers": [{"key": "platform"}]},
            {"servers": [{"key": "platform", "host": "x", "port": 0}]},
            {"servers": [{"key": "platform", "host": "x", "port": 70000}]},
            {"servers": [{"key": "platform", "host": "", "port": 8082}]},
            {"servers": [{"key": "platform", "host": "x", "port": "abc"}]},
            {"servers": [{"key": "platform", "host": "x", "port": 8082,
                          "token": 123}]},
            {"servers": [{"host": "x", "port": 8082}]},
            {"servers": [42]},
        ]
        for bad in bad_docs:
            with self.assertRaises(ValueError, msg=repr(bad)):
                importer_mod.parse_import_data(bad)

    def test_apply_skips_unknown_keys_and_kind_mismatches(self):
        from tray_app import config as cfg
        from tray_app import importer as importer_mod
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(cfg, "config_path",
                                   return_value=Path(d) / "config.json"):
                settings = cfg.Settings(host="127.0.0.1", port=8082)
                data = importer_mod.parse_import_data({
                    "autostart": False,
                    "servers": [
                        {"key": "platform", "name": "MCP", "kind": "ableton",
                         "host": "9.9.9.9", "port": 8090, "token": None,
                         "token_present": False},
                        {"key": "unknown-module", "name": "?", "kind": "platform",
                         "host": "9.9.9.9", "port": 8091, "token": None,
                         "token_present": False},
                        {"key": "ableton", "name": "Ableton MCP", "kind": "ableton",
                         "host": "5.6.7.8", "port": 8083, "token": None,
                         "token_present": False},
                    ]})
                saved = []
                updated = importer_mod.apply_import_data(
                    settings, data, lambda a, t: saved.append((a, t)))
                self.assertEqual(updated, ["ableton"])
                self.assertEqual(settings.host, "127.0.0.1")  # platform skipped
                self.assertEqual(settings.module("ableton").host, "5.6.7.8")
                self.assertEqual(saved, [])

    def test_apply_without_token_leaves_stored_token_alone(self):
        from tray_app import config as cfg
        from tray_app import importer as importer_mod
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(cfg, "config_path",
                                   return_value=Path(d) / "config.json"):
                settings = cfg.Settings(host="127.0.0.1", port=8082)
                data = importer_mod.parse_import_data({
                    "autostart": False,
                    "servers": [{"key": "platform", "name": "MCP",
                                 "kind": "platform", "host": "1.2.3.4",
                                 "port": 8082, "token": None,
                                 "token_present": True}]})
                calls = []
                importer_mod.apply_import_data(
                    settings, data, lambda a, t: calls.append((a, t)))
                self.assertEqual(calls, [])  # no token carried: nothing saved
                self.assertEqual(settings.host, "1.2.3.4")

    def test_read_import_file_round_trip_and_errors(self):
        from tray_app import importer as importer_mod
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            good = Path(d) / "export.json"
            good.write_text(json.dumps(self._export_doc()), encoding="utf-8")
            data = importer_mod.read_import_file(good)
            self.assertEqual(data["servers"]["platform"]["host"], "1.2.3.4")
            bad = Path(d) / "bad.json"
            bad.write_text("{not json", encoding="utf-8")
            with self.assertRaises(ValueError):
                importer_mod.read_import_file(bad)
            with self.assertRaises(OSError):
                importer_mod.read_import_file(Path(d) / "missing.json")

    def test_import_never_logs_tokens(self):
        # Same rule as export.py: the module handles plaintext
        # tokens, so no log call may exist in it.
        source = (Path(__file__).resolve().parent.parent / "tray_app" / "importer.py").read_text()
        self.assertNotIn("import logging", source)
        self.assertNotIn("logger", source)
        self.assertNotIn("print(", source)


class TestSettingsImportButton(unittest.TestCase):
    """Import button in the Settings dialog (tkinter, Xvfb)."""

    @staticmethod
    def _walk(widget):
        yield widget
        for child in widget.winfo_children():
            yield from TestSettingsImportButton._walk(child)

    def test_import_button_present(self):
        import tkinter as tk
        from tkinter import ttk
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("tkinter needs a display (run under Xvfb)")
        root.withdraw()
        try:
            from tray_app import config as cfg
            from tray_app import secrets as secrets_mod
            from tray_app import settings_ui
            import tempfile
            with tempfile.TemporaryDirectory() as d:
                with mock.patch.object(cfg, "config_path",
                                       return_value=Path(d) / "config.json"):
                    settings = cfg.Settings(host="127.0.0.1", port=8082)
                    fake = FakeSecrets()
                    secrets_mod.set_backend_for_test(fake)
                    try:
                        state = {}

                        def step_check():
                            for w in root.winfo_children():
                                if isinstance(w, tk.Toplevel) and "Settings" in (w.title() or ""):
                                    state["labels"] = [
                                        b.cget("text") for b in self._walk(w)
                                        if isinstance(b, ttk.Button)]
                                    break
                            root.after(100, step_finish)

                        def step_finish():
                            for w in list(root.winfo_children()):
                                if isinstance(w, tk.Toplevel):
                                    try:
                                        w.destroy()
                                    except tk.TclError:
                                        pass

                        root.after(200, step_check)
                        settings_ui.show_settings(
                            root, settings, on_saved=lambda s: None)
                        self.assertIn("Import…", state.get("labels", []))
                        self.assertIn("Export…", state.get("labels", []))
                    finally:
                        secrets_mod.set_backend_for_test(None)
        finally:
            try:
                root.destroy()
            except tk.TclError:
                pass

    def test_import_button_restores_settings_and_tokens(self):
        import tkinter as tk
        from tkinter import ttk
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("tkinter needs a display (run under Xvfb)")
        root.withdraw()
        try:
            from tray_app import config as cfg
            from tray_app import export as export_mod
            from tray_app import secrets as secrets_mod
            from tray_app import settings_ui
            import tempfile
            with tempfile.TemporaryDirectory() as d:
                with mock.patch.object(cfg, "config_path",
                                       return_value=Path(d) / "config.json"):
                    settings = cfg.Settings(host="127.0.0.1", port=8082)
                    fake = FakeSecrets()
                    secrets_mod.set_backend_for_test(fake)
                    try:
                        export_path = Path(d) / "export.json"
                        doc = export_mod.build_export_data(
                            "winMCP", "1.1.0", True,
                            [{"key": "platform", "name": "MCP", "kind": "platform",
                              "host": "9.9.9.9", "port": 8090,
                              "token": "imported-platform", "token_present": True},
                             {"key": "ableton", "name": "Ableton MCP", "kind": "ableton",
                              "host": "9.9.9.9", "port": 8091,
                              "token": "imported-ableton", "token_present": True}])
                        export_path.write_text(json.dumps(doc), encoding="utf-8")
                        state = {}
                        with mock.patch.object(
                                settings_ui.filedialog, "askopenfilename",
                                return_value=str(export_path)), \
                             mock.patch.object(
                                 settings_ui.messagebox, "showinfo") as showinfo, \
                             mock.patch.object(
                                 settings_ui.autostart, "set_autostart") as set_auto:
                            def step_click():
                                for w in root.winfo_children():
                                    if isinstance(w, tk.Toplevel) and "Settings" in (w.title() or ""):
                                        state["win"] = w
                                        for b in self._walk(w):
                                            if isinstance(b, ttk.Button) and b.cget("text") == "Import…":
                                                b.invoke()
                                                break
                                        break
                                root.after(300, step_check)

                            def step_check():
                                win = state.get("win")
                                state["entries"] = [
                                    child.get() for child in self._walk(win)
                                    if isinstance(child, ttk.Entry)]
                                state["labels"] = [
                                    child.cget("text") for child in self._walk(win)
                                    if isinstance(child, ttk.Label)]
                                root.after(100, step_finish)

                            def step_finish():
                                for w in list(root.winfo_children()):
                                    if isinstance(w, tk.Toplevel):
                                        try:
                                            w.destroy()
                                        except tk.TclError:
                                            pass

                            root.after(200, step_click)
                            settings_ui.show_settings(
                                root, settings,
                                on_saved=lambda s: state.setdefault("saved", s))
                        # Dialog fields now show the imported values.
                        self.assertIn("9.9.9.9", state["entries"])
                        self.assertIn("8090", state["entries"])
                        self.assertIn("8091", state["entries"])
                        # Tokens went to the secret store, not a file.
                        self.assertEqual(fake.load_token_for("mcp-auth-token"),
                                         "imported-platform")
                        self.assertEqual(fake.load_token_for("ableton-mcp-auth-token"),
                                         "imported-ableton")
                        self.assertTrue(showinfo.called)
                        self.assertEqual(set_auto.call_args[0], (True,))
                        self.assertTrue(settings.autostart)
                        self.assertIn("saved", state)
                    finally:
                        secrets_mod.set_backend_for_test(None)
        finally:
            try:
                root.destroy()
            except tk.TclError:
                pass

    def test_import_bad_file_shows_error_and_changes_nothing(self):
        import tkinter as tk
        from tkinter import ttk
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("tkinter needs a display (run under Xvfb)")
        root.withdraw()
        try:
            from tray_app import config as cfg
            from tray_app import secrets as secrets_mod
            from tray_app import settings_ui
            import tempfile
            with tempfile.TemporaryDirectory() as d:
                with mock.patch.object(cfg, "config_path",
                                       return_value=Path(d) / "config.json"):
                    settings = cfg.Settings(host="127.0.0.1", port=8082)
                    fake = FakeSecrets()
                    secrets_mod.set_backend_for_test(fake)
                    try:
                        bad_path = Path(d) / "bad.json"
                        bad_path.write_text("{not json", encoding="utf-8")
                        state = {}
                        with mock.patch.object(
                                settings_ui.filedialog, "askopenfilename",
                                return_value=str(bad_path)), \
                             mock.patch.object(
                                 settings_ui.messagebox, "showerror") as showerror:
                            def step_click():
                                for w in root.winfo_children():
                                    if isinstance(w, tk.Toplevel) and "Settings" in (w.title() or ""):
                                        state["win"] = w
                                        for b in self._walk(w):
                                            if isinstance(b, ttk.Button) and b.cget("text") == "Import…":
                                                b.invoke()
                                                break
                                        break
                                root.after(300, step_check)

                            def step_check():
                                state["error_shown"] = showerror.called
                                root.after(100, step_finish)

                            def step_finish():
                                for w in list(root.winfo_children()):
                                    if isinstance(w, tk.Toplevel):
                                        try:
                                            w.destroy()
                                        except tk.TclError:
                                            pass

                            root.after(200, step_click)
                            settings_ui.show_settings(
                                root, settings, on_saved=lambda s: None)
                        self.assertTrue(state["error_shown"])
                        self.assertEqual(settings.host, "127.0.0.1")
                        self.assertEqual(settings.port, 8082)
                        self.assertIsNone(fake.load_token_for("mcp-auth-token"))
                    finally:
                        secrets_mod.set_backend_for_test(None)
        finally:
            try:
                root.destroy()
            except tk.TclError:
                pass


class TestSettingsVersion(unittest.TestCase):
    """Item 6: the Settings dialog shows the app version."""

    def test_version_is_1_3_0(self):
        from tray_app import __version__
        self.assertEqual(__version__, "1.3.5")

    def test_version_label_in_settings_dialog(self):
        import tkinter as tk
        from tkinter import ttk
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("tkinter needs a display (run under Xvfb)")
        root.withdraw()
        try:
            from tray_app import __version__
            from tray_app import config as cfg
            from tray_app import secrets as secrets_mod
            from tray_app import settings_ui
            from tray_app.config import APP_NAME
            import tempfile
            with tempfile.TemporaryDirectory() as d:
                with mock.patch.object(cfg, "config_path",
                                       return_value=Path(d) / "config.json"):
                    settings = cfg.Settings(host="127.0.0.1", port=8082)
                    fake = FakeSecrets()
                    secrets_mod.set_backend_for_test(fake)
                    try:
                        state = {}

                        def step_check():
                            for w in root.winfo_children():
                                if isinstance(w, tk.Toplevel) and "Settings" in (w.title() or ""):
                                    state["texts"] = [
                                        child.cget("text") for child in
                                        TestSettingsImportButton._walk(w)
                                        if isinstance(child, ttk.Label)]
                                    break
                            root.after(100, step_finish)

                        def step_finish():
                            for w in list(root.winfo_children()):
                                if isinstance(w, tk.Toplevel):
                                    try:
                                        w.destroy()
                                    except tk.TclError:
                                        pass

                        root.after(200, step_check)
                        settings_ui.show_settings(
                            root, settings, on_saved=lambda s: None)
                        self.assertIn(f"{APP_NAME} {__version__}", state.get("texts", []))
                    finally:
                        secrets_mod.set_backend_for_test(None)
        finally:
            try:
                root.destroy()
            except tk.TclError:
                pass


class TestInstallWindows(unittest.TestCase):
    """Item 4 (installer): install-windows.ps1 removes the stale
    pre-rename autostart entry so it cannot recur."""

    def test_install_removes_stale_autostart_shortcut(self):
        source = (Path(__file__).resolve().parent.parent / "install-windows.ps1").read_text()
        self.assertIn("MCP Tray.lnk", source)
        self.assertIn("Remove-Item", source)


class TestTrayWaitIndefinite(unittest.TestCase):
    """v1.2.0: the tray wait has no 60 s cap in an interactive
    session (the ROG boots into the Xbox experience first and the
    user may stay there a while). In a non-interactive session the
    wait is still capped at 60 s, because the desktop will never
    become ready there."""

    def test_wait_indefinite_returns_when_ready(self):
        from tray_app import taskbar
        state = {"n": 0}

        def ready():
            state["n"] += 1
            return state["n"] >= 3

        # On Linux is_interactive_session() is True, so timeout=None
        # waits indefinitely — and returns as soon as the tray is ready.
        self.assertTrue(taskbar.wait_for_desktop_ready(
            timeout=None, interval=0.001, is_ready=ready))
        self.assertEqual(state["n"], 3)

    def test_wait_indefinite_logs_periodically(self):
        from tray_app import taskbar

        class FakeTime:
            def __init__(self):
                self.now = 0.0

            def monotonic(self):
                return self.now

            def sleep(self, seconds):
                self.now += seconds

        fake_time = FakeTime()
        state = {"n": 0}

        def ready():
            state["n"] += 1
            return state["n"] >= 5

        logs = []
        with mock.patch.object(taskbar, "time", fake_time):
            self.assertTrue(taskbar.wait_for_desktop_ready(
                timeout=None, interval=10.0, is_ready=ready,
                log=logs.append, log_every=15.0))
        # First poll at t=10 (not ready), second at t=20 (logs "Still
        # waiting" once the 15 s mark passes), then ready.
        self.assertTrue(any("Still waiting" in m for m in logs))
        self.assertTrue(any("Waiting" in m for m in logs))

    def test_wait_indefinite_caps_when_not_interactive(self):
        from tray_app import taskbar

        class FakeTime:
            def __init__(self):
                self.now = 0.0

            def monotonic(self):
                return self.now

            def sleep(self, seconds):
                self.now += seconds

        fake_time = FakeTime()
        logs = []
        with mock.patch.object(taskbar, "time", fake_time), \
             mock.patch.object(taskbar, "is_interactive_session",
                               return_value=False):
            result = taskbar.wait_for_desktop_ready(
                timeout=None, interval=1.0, is_ready=lambda: False,
                log=logs.append, log_every=30.0)
        self.assertFalse(result)
        # The fake clock advanced past the 60 s cap via sleep(1.0).
        self.assertGreaterEqual(fake_time.now, 60.0)
        self.assertTrue(any("did not become ready" in m for m in logs))

    def test_wait_for_tray_available_returns_when_ready(self):
        from tray_app import taskbar
        self.assertTrue(taskbar.wait_for_tray_available(
            is_ready=lambda: True, interval=0.001))


class TestTailscale(unittest.TestCase):
    """v1.2.0: winMCP ensures the Tailscale UI is running (launching
    it minimized if not) so the service connects and the platform
    host IP appears. Windows-only; a no-op elsewhere."""

    def test_ensure_noop_off_windows(self):
        from tray_app import tailscale
        with mock.patch.object(tailscale.platform, "system", return_value="Linux"):
            ok, msg = tailscale.ensure_tailscale_ui()
            self.assertTrue(ok)
            self.assertIn("Windows-only", msg)
            self.assertTrue(tailscale.is_tailscale_ui_running())
            ok, msg = tailscale.launch_tailscale_ui_minimized()
            self.assertTrue(ok)

    def test_is_running_parses_tasklist(self):
        from tray_app import tailscale
        running_out = (
            "Image Name                     PID Session Name        Session#    Mem Usage\n"
            "========================= ======== ================ =========== ============\n"
            "tailscale-ipn.exe            10284 Console                    1     25,000 K\n"
        )
        not_running_out = ("INFO: No tasks are running which match the "
                           "specified criteria.\n")
        with mock.patch.object(tailscale.platform, "system", return_value="Windows"):
            with mock.patch.object(tailscale.subprocess, "run") as run:
                run.return_value = mock.Mock(stdout=running_out)
                self.assertTrue(tailscale.is_tailscale_ui_running())
                args = run.call_args[0][0]
                self.assertEqual(args[0], "tasklist")
                self.assertIn("tailscale-ipn.exe", " ".join(args))
            with mock.patch.object(tailscale.subprocess, "run") as run:
                run.return_value = mock.Mock(stdout=not_running_out)
                self.assertFalse(tailscale.is_tailscale_ui_running())
            with mock.patch.object(tailscale.subprocess, "run",
                                   side_effect=OSError("boom")):
                self.assertFalse(tailscale.is_tailscale_ui_running())

    def test_launch_minimized_uses_showminimized(self):
        from tray_app import tailscale

        class FakeStartupInfo:
            def __init__(self):
                self.dwFlags = 0
                self.wShowWindow = None

        with mock.patch.object(tailscale.platform, "system", return_value="Windows"), \
             mock.patch.object(tailscale.subprocess, "STARTUPINFO",
                              FakeStartupInfo, create=True), \
             mock.patch.object(tailscale.subprocess, "STARTF_USESHOWWINDOW",
                              0x00000001, create=True), \
             mock.patch.object(tailscale.subprocess, "SW_SHOWMINIMIZED",
                              6, create=True), \
             mock.patch.object(tailscale.subprocess, "Popen") as popen:
            ok, msg = tailscale.launch_tailscale_ui_minimized()
            self.assertTrue(ok, msg)
            popen.assert_called_once()
            args, kwargs = popen.call_args
            self.assertEqual(args[0], [tailscale.TAILSCALE_UI_EXE])
            info = kwargs.get("startupinfo")
            self.assertIsNotNone(info)
            self.assertEqual(info.wShowWindow, 6)  # SW_SHOWMINIMIZED
            self.assertEqual(info.dwFlags & 0x00000001, 0x00000001)  # STARTF_USESHOWWINDOW
            self.assertEqual(kwargs.get("stdin"), tailscale.subprocess.DEVNULL)

    def test_launch_missing_exe_returns_false(self):
        from tray_app import tailscale
        with mock.patch.object(tailscale.platform, "system", return_value="Windows"), \
             mock.patch.object(tailscale.subprocess, "Popen",
                               side_effect=FileNotFoundError("nope")):
            ok, msg = tailscale.launch_tailscale_ui_minimized()
            self.assertFalse(ok)
            self.assertIn("not found", msg)

    def test_ensure_launches_when_not_running_and_skips_when_running(self):
        from tray_app import tailscale
        with mock.patch.object(tailscale.platform, "system", return_value="Windows"):
            with mock.patch.object(tailscale, "is_tailscale_ui_running",
                                   return_value=True), \
                 mock.patch.object(tailscale, "launch_tailscale_ui_minimized") as launch:
                ok, msg = tailscale.ensure_tailscale_ui()
                self.assertTrue(ok)
                self.assertIn("already running", msg)
                launch.assert_not_called()
            with mock.patch.object(tailscale, "is_tailscale_ui_running",
                                   return_value=False), \
                 mock.patch.object(tailscale, "launch_tailscale_ui_minimized",
                                   return_value=(True, "launched")) as launch:
                ok, msg = tailscale.ensure_tailscale_ui()
                self.assertTrue(ok)
                self.assertEqual(msg, "launched")
                launch.assert_called_once()


class TestHostIp(unittest.TestCase):
    """v1.2.0: the platform server is only started once its host IP
    is assigned to a local interface (the Tailscale IP does not exist
    until Tailscale connects)."""

    def test_localhost_is_assigned(self):
        from tray_app import hostip
        self.assertTrue(hostip.host_ip_assigned("127.0.0.1"))

    def test_unassigned_address_is_not_assigned(self):
        from tray_app import hostip
        # TEST-NET-1 (RFC 5737): reserved for documentation, never assigned.
        self.assertFalse(hostip.host_ip_assigned("192.0.2.123"))

    def test_wait_returns_immediately_when_assigned(self):
        from tray_app import hostip
        self.assertTrue(hostip.wait_for_host_ip("1.2.3.4", interval=0.001,
                                                is_assigned=lambda: True))

    def test_wait_polls_until_assigned(self):
        from tray_app import hostip
        state = {"n": 0}

        def check():
            state["n"] += 1
            return state["n"] >= 3

        self.assertTrue(hostip.wait_for_host_ip("1.2.3.4", interval=0.001,
                                                is_assigned=check))
        self.assertEqual(state["n"], 3)

    def test_wait_times_out(self):
        from tray_app import hostip
        logs = []
        self.assertFalse(hostip.wait_for_host_ip(
            "1.2.3.4", interval=0.01, is_assigned=lambda: False,
            log=logs.append, timeout=0.05))
        self.assertTrue(any("did not become available" in m for m in logs))

    def test_wait_indefinite_returns_when_assigned(self):
        from tray_app import hostip
        state = {"n": 0}

        def check():
            state["n"] += 1
            return state["n"] >= 3

        self.assertTrue(hostip.wait_for_host_ip("1.2.3.4", interval=0.001,
                                                is_assigned=check, timeout=None))


class TestPlatformAutostart(unittest.TestCase):
    """v1.2.0: the platform server auto-starts once, at startup on
    Windows, after the Tailscale UI is ensured and the platform host
    IP is assigned. Ableton/Resona are never auto-started, and no
    Settings dialog is opened at boot."""

    def _app(self, running=frozenset()):
        from tray_app import config as cfg
        from tray_app.app import TrayApp
        app = TrayApp.__new__(TrayApp)
        app.settings = cfg.Settings(host="100.64.0.1", port=8082)
        plat = mock.Mock()
        abl = mock.Mock()
        app.controllers = {"platform": plat, "ableton": abl}
        app._log = lambda m: None
        app._refresh_tray = mock.Mock()
        app.open_settings = mock.Mock()
        app.module_running = mock.Mock(side_effect=lambda k: k in running)
        app._module = lambda k: app.settings.module(k)
        return app, plat, abl

    def test_autostart_starts_platform_when_token_present(self):
        from tray_app import secrets as secrets_mod
        fake = FakeSecrets()
        fake.save_token_for("mcp-auth-token", "platform-token")
        secrets_mod.set_backend_for_test(fake)
        try:
            app, plat, abl = self._app(running=frozenset())
            plat.start.return_value = (True, "Server is running.")
            app._autostart_platform_server()
            plat.start.assert_called_once_with("platform-token")
            abl.start.assert_not_called()
            app._refresh_tray.assert_called()
        finally:
            secrets_mod.set_backend_for_test(None)

    def test_autostart_does_nothing_if_already_running(self):
        from tray_app import secrets as secrets_mod
        fake = FakeSecrets()
        fake.save_token_for("mcp-auth-token", "platform-token")
        secrets_mod.set_backend_for_test(fake)
        try:
            app, plat, abl = self._app(running={"platform"})
            app._autostart_platform_server()
            plat.start.assert_not_called()
            abl.start.assert_not_called()
        finally:
            secrets_mod.set_backend_for_test(None)

    def test_autostart_does_nothing_without_token_and_never_opens_settings(self):
        from tray_app import secrets as secrets_mod
        fake = FakeSecrets()
        secrets_mod.set_backend_for_test(fake)
        try:
            app, plat, abl = self._app(running=frozenset())
            app._autostart_platform_server()
            plat.start.assert_not_called()
            app.open_settings.assert_not_called()
        finally:
            secrets_mod.set_backend_for_test(None)

    def test_startup_sequence_order_tailscale_then_ip_then_server(self):
        from tray_app.app import TrayApp
        app, plat, abl = self._app(running=frozenset())
        calls = []

        def fake_ensure():
            calls.append("tailscale")
            return (True, "Tailscale UI is already running.")

        def fake_wait(host, log=None):
            calls.append("ip")
            return True

        def fake_auto():
            calls.append("server")

        with mock.patch("tray_app.tailscale.ensure_tailscale_ui",
                        side_effect=fake_ensure), \
             mock.patch("tray_app.hostip.wait_for_host_ip",
                        side_effect=fake_wait), \
             mock.patch.object(TrayApp, "_autostart_platform_server",
                               side_effect=fake_auto):
            app._startup_sequence_windows()
        self.assertEqual(calls, ["tailscale", "ip", "server"])

    def test_startup_sequence_skips_server_when_ip_never_appears(self):
        from tray_app.app import TrayApp
        app, plat, abl = self._app(running=frozenset())
        with mock.patch("tray_app.tailscale.ensure_tailscale_ui",
                        return_value=(True, "ok")), \
             mock.patch("tray_app.hostip.wait_for_host_ip",
                        return_value=False), \
             mock.patch.object(TrayApp, "_autostart_platform_server") as auto:
            app._startup_sequence_windows()
            auto.assert_not_called()

    def test_startup_sequence_continues_if_tailscale_ensure_fails(self):
        from tray_app.app import TrayApp
        app, plat, abl = self._app(running=frozenset())
        with mock.patch("tray_app.tailscale.ensure_tailscale_ui",
                        return_value=(False, "not found")), \
             mock.patch("tray_app.hostip.wait_for_host_ip",
                        return_value=True) as wait_ip, \
             mock.patch.object(TrayApp, "_autostart_platform_server") as auto:
            app._startup_sequence_windows()  # must not raise
            wait_ip.assert_called_once()
            auto.assert_called_once()


class TestSessionDiagnostics(unittest.TestCase):
    """v1.2.1 (items 1 + 2): the session check is diagnostics-only,
    and desktop readiness is the tray window alone. The 1.2.0 wait
    kept timing out on the ROG even though Shell_TrayWnd existed,
    with no evidence of which check was lying."""

    def test_desktop_ready_ignores_session_check(self):
        from tray_app import taskbar
        # Tray window exists, session check says non-interactive:
        # ready anyway — the tray window is the evidence.
        with mock.patch.object(taskbar, "tray_window_exists",
                               return_value=True), \
             mock.patch.object(taskbar, "is_interactive_session",
                               return_value=False):
            self.assertTrue(taskbar.desktop_ready())

    def test_desktop_ready_false_without_tray_window(self):
        from tray_app import taskbar
        # No tray window, even with an interactive session: not ready.
        with mock.patch.object(taskbar, "tray_window_exists",
                               return_value=False), \
             mock.patch.object(taskbar, "is_interactive_session",
                               return_value=True):
            self.assertFalse(taskbar.desktop_ready())

    def test_diagnostics_off_windows_reports_ready(self):
        from tray_app import taskbar
        facts = taskbar.session_diagnostics()
        self.assertEqual(facts["platform"], "Linux")
        self.assertTrue(facts["interactive"])
        self.assertTrue(facts["tray_window_exists"])

    def test_is_interactive_session_logs_failing_check(self):
        from tray_app import taskbar
        cases = [
            ({"session_id": 2, "active_console_session_id": 1,
              "window_station": "WinSta0"},
             ["session 2", "active console session 1"]),
            ({"session_id": 1, "active_console_session_id": 1,
              "window_station": "WinSta1"}, ["WinSta1"]),
            ({"session_id": 1, "active_console_session_id": 1,
              "window_station": False}, ["no window station"]),
        ]
        for facts, needles in cases:
            logs = []
            with mock.patch.object(taskbar.platform, "system",
                                   return_value="Windows"), \
                 mock.patch.object(taskbar, "_session_facts",
                                   return_value=facts):
                self.assertFalse(taskbar.is_interactive_session(log=logs.append))
            for needle in needles:
                self.assertTrue(any(needle in m for m in logs), (facts, logs))
        # Undetermined session: fail open, nothing logged.
        logs = []
        with mock.patch.object(taskbar.platform, "system",
                               return_value="Windows"), \
             mock.patch.object(taskbar, "_session_facts",
                               return_value={"session_id": None,
                                             "active_console_session_id": None,
                                             "window_station": None}):
            self.assertTrue(taskbar.is_interactive_session(log=logs.append))
        self.assertEqual(logs, [])

    def test_log_session_diagnostics_names_failing_check(self):
        from tray_app import taskbar
        logs = []
        facts = {"platform": "Windows", "session_id": 1,
                 "active_console_session_id": 1,
                 "window_station": "WinSta0", "interactive": False,
                 "tray_window_exists": False}
        with mock.patch.object(taskbar, "session_diagnostics",
                               return_value=facts):
            taskbar.log_session_diagnostics(logs.append)
        self.assertTrue(any("Desktop diagnostics" in m for m in logs))
        self.assertTrue(any("is_interactive_session() is False" in m
                            for m in logs))
        self.assertTrue(any("Shell_TrayWnd not found" in m for m in logs))
        # Ready: diagnostics line, but no "not ready" line.
        logs = []
        facts = dict(facts, interactive=True, tray_window_exists=True)
        with mock.patch.object(taskbar, "session_diagnostics",
                               return_value=facts):
            taskbar.log_session_diagnostics(logs.append)
        self.assertTrue(any("Desktop diagnostics" in m for m in logs))
        self.assertFalse(any("not ready because" in m for m in logs))

    def test_wait_logs_diagnostics_once_when_not_ready(self):
        from tray_app import taskbar
        logs = []
        self.assertFalse(taskbar.wait_for_desktop_ready(
            timeout=0.05, interval=0.01, is_ready=lambda: False,
            log=logs.append))
        diagnostics = [m for m in logs if "Desktop diagnostics" in m]
        self.assertEqual(len(diagnostics), 1)  # once, not per poll


class TestSingleInstance(unittest.TestCase):
    """v1.2.1 (item 3): a named mutex stops a second tray launch
    from piling up another winMCP process (eight instances after
    repeated double-clicks, Dec 2026)."""

    def test_noop_off_windows(self):
        from tray_app import singleinstance
        self.assertTrue(singleinstance.acquire_single_instance_mutex())

    def _fake_windll(self, last_error=0, handle=0x1234):
        kernel32 = mock.Mock()
        kernel32.CreateMutexW.return_value = handle
        kernel32.GetLastError.return_value = last_error
        windll = mock.Mock()
        windll.kernel32 = kernel32
        return windll, kernel32

    def _windows(self, windll):
        import ctypes
        from tray_app import singleinstance
        return (mock.patch.object(singleinstance.platform, "system",
                                  return_value="Windows"),
                mock.patch.object(ctypes, "windll", windll, create=True))

    def test_first_acquisition_returns_handle(self):
        import ctypes
        from tray_app import singleinstance
        windll, kernel32 = self._fake_windll(last_error=0, handle=0x1234)
        patches = self._windows(windll)
        with patches[0], patches[1]:
            self.assertEqual(singleinstance.acquire_single_instance_mutex(),
                             0x1234)
        kernel32.CreateMutexW.assert_called_once_with(
            None, False, singleinstance.MUTEX_NAME)

    def test_second_acquisition_returns_none_and_releases(self):
        import ctypes
        from tray_app import singleinstance
        windll, kernel32 = self._fake_windll(last_error=183, handle=0x1234)
        patches = self._windows(windll)
        with patches[0], patches[1]:
            self.assertIsNone(singleinstance.acquire_single_instance_mutex())
        kernel32.CloseHandle.assert_called_once_with(0x1234)

    def test_mutex_create_failure_fails_open(self):
        import ctypes
        from tray_app import singleinstance
        windll, kernel32 = self._fake_windll(last_error=0, handle=0)
        patches = self._windows(windll)
        with patches[0], patches[1]:
            # CreateMutexW returned NULL: the guard must not stop
            # the tray from starting.
            self.assertTrue(singleinstance.acquire_single_instance_mutex())

    def test_main_exits_when_another_instance_holds_mutex(self):
        from tray_app import app as app_mod
        import contextlib
        import io
        with mock.patch.object(app_mod.platform, "system",
                               return_value="Windows"), \
             mock.patch("tray_app.singleinstance.acquire_single_instance_mutex",
                        return_value=None), \
             mock.patch.object(app_mod, "ensure_tool_path"), \
             mock.patch.object(app_mod, "TrayApp") as tray_app, \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(app_mod.main(), 0)
            tray_app.assert_not_called()

    def test_main_proceeds_when_mutex_acquired(self):
        from tray_app import app as app_mod
        import tempfile
        with tempfile.TemporaryDirectory() as d, \
             mock.patch.object(app_mod.platform, "system",
                               return_value="Windows"), \
             mock.patch("tray_app.singleinstance.acquire_single_instance_mutex",
                        return_value=0x1234), \
             mock.patch.object(app_mod, "ensure_tool_path"), \
             mock.patch.object(app_mod, "config_dir",
                               return_value=Path(d)), \
             mock.patch.object(app_mod, "TrayApp") as tray_app:
            self.assertEqual(app_mod.main(), 0)
            tray_app.assert_called_once()


class TestTrayIconInitialState(unittest.TestCase):
    """v1.2.1 (item 4): the icon is created in the state the servers
    are actually in — green when a server is already running.
    Constructing it grey and refreshing before run_detached() did
    not stick."""

    def setUp(self):
        import types
        self._real_pystray = sys.modules.get("pystray")

        class FakeMenuItem:
            def __init__(self, text, action, checked=None, radio=False,
                         default=False, visible=True, enabled=True):
                self.text = text
                self.action = action
                self.checked = checked
                self._enabled = enabled

            @property
            def enabled(self):
                e = self._enabled
                return e(self) if callable(e) else bool(e)

        class FakeMenu:
            SEPARATOR = "SEPARATOR"

            def __init__(self, *items):
                self.items = list(items)

        class FakeIcon:
            instances = []

            def __init__(self, name, icon, title, menu=None):
                self.name = name
                self._icon = icon
                self.title = title
                self.menu = menu
                self.visible = False
                self._hwnd = None
                self.run_detached_called = False
                self.title_at_detach = None
                FakeIcon.instances.append(self)

            @property
            def icon(self):
                return self._icon

            @icon.setter
            def icon(self, value):
                self._icon = value

            def run_detached(self):
                self.run_detached_called = True
                # Snapshot the state at detach time: refresh() runs
                # after this, so the state must already be right.
                self.title_at_detach = self.title
                self.icon_at_detach = self._icon
                self.visible = True

            def update_menu(self):
                pass

        FakeIcon.instances.clear()
        self.FakeIcon = FakeIcon
        fake = types.ModuleType("pystray")
        fake.Menu = FakeMenu
        fake.MenuItem = FakeMenuItem
        fake.Icon = FakeIcon
        sys.modules["pystray"] = fake

    def tearDown(self):
        if self._real_pystray is None:
            sys.modules.pop("pystray", None)
        else:
            sys.modules["pystray"] = self._real_pystray

    def _fake_app(self, running=frozenset(), external=frozenset()):
        from tray_app import config as cfg
        app = mock.Mock()
        mods = [_platform_module("127.0.0.1", 8082),
                _ableton_module("127.0.0.1", 8083)]
        app.modules.return_value = mods
        app.is_running.side_effect = lambda k: k in running
        app.endpoint_running.side_effect = lambda k: k in external
        app.any_running.side_effect = lambda: bool(running or external)
        app.settings = cfg.Settings(host="127.0.0.1", port=8082)
        app.settings.autostart = False
        return app

    def _log_lines(self, app):
        return [c.args[0] for c in app._log.call_args_list]

    def test_icon_created_green_when_server_already_running(self):
        from tray_app.config import APP_NAME
        from tray_app.tray_ui import TrayUI, make_icon
        app = self._fake_app(external={"platform"})
        ui = TrayUI(app)
        ui.run()
        icon = self.FakeIcon.instances[-1]
        self.assertTrue(icon.run_detached_called)
        # Green already at detach time — not fixed up by refresh().
        self.assertEqual(icon.icon_at_detach.tobytes(),
                         make_icon(True).tobytes())
        self.assertIn("Running: MCP 127.0.0.1:8082", icon.title_at_detach)
        self.assertIn(f"{APP_NAME} — Running: MCP 127.0.0.1:8082", icon.title)
        self.assertTrue(any("green, server already running" in m
                            for m in self._log_lines(app)))

    def test_icon_created_grey_when_no_server_running(self):
        from tray_app.config import APP_NAME
        from tray_app.tray_ui import TrayUI, make_icon
        app = self._fake_app()
        ui = TrayUI(app)
        ui.run()
        icon = self.FakeIcon.instances[-1]
        self.assertEqual(icon.icon_at_detach.tobytes(),
                         make_icon(False).tobytes())
        self.assertEqual(icon.title_at_detach,
                         f"{APP_NAME} — Stopped (servers OFF by default)")
        self.assertTrue(any("grey, servers OFF by default" in m
                            for m in self._log_lines(app)))


class TestIconVerification(unittest.TestCase):
    """v1.2.1 (item 5): pystray ignores Shell_NotifyIcon's return
    value, so a dropped NIM_ADD still looked successful. The tray
    now verifies the icon against the OS with
    Shell_NotifyIconGetRect and logs the outcome."""

    def _ui_with_icon(self, hwnd=None, visible=False):
        from tray_app.tray_ui import TrayUI
        app = mock.Mock()
        ui = TrayUI(app)
        icon = mock.Mock()
        icon._hwnd = hwnd
        icon.visible = visible
        ui.icon = icon
        return ui, app, icon

    def test_verify_returns_none_off_windows(self):
        ui, app, icon = self._ui_with_icon(hwnd=0x5678, visible=True)
        self.assertIsNone(ui._verify_icon_shown())

    def test_verify_returns_none_without_window_handle(self):
        import ctypes
        from tray_app import tray_ui
        ui, app, icon = self._ui_with_icon(hwnd=None, visible=True)
        with mock.patch.object(tray_ui.platform, "system",
                               return_value="Windows"):
            self.assertIsNone(ui._verify_icon_shown())

    def _fake_shell32(self, result):
        import ctypes
        shell32 = mock.Mock()
        shell32.Shell_NotifyIconGetRect.return_value = result
        windll = mock.Mock()
        windll.shell32 = shell32
        return windll, shell32

    def test_verify_true_when_os_shows_icon(self):
        import ctypes
        from tray_app import tray_ui
        windll, shell32 = self._fake_shell32(result=0)  # S_OK
        ui, app, icon = self._ui_with_icon(hwnd=0x5678, visible=True)
        with mock.patch.object(tray_ui.platform, "system",
                               return_value="Windows"), \
             mock.patch.object(ctypes, "windll", windll, create=True):
            self.assertTrue(ui._verify_icon_shown())
        shell32.Shell_NotifyIconGetRect.assert_called_once()

    def test_verify_false_when_os_does_not_show_icon(self):
        import ctypes
        from tray_app import tray_ui
        windll, shell32 = self._fake_shell32(result=1)  # failure HRESULT
        ui, app, icon = self._ui_with_icon(hwnd=0x5678, visible=True)
        with mock.patch.object(tray_ui.platform, "system",
                               return_value="Windows"), \
             mock.patch.object(ctypes, "windll", windll, create=True):
            self.assertFalse(ui._verify_icon_shown())

    def test_verify_returns_none_when_shell_call_raises(self):
        import ctypes
        from tray_app import tray_ui
        windll, shell32 = self._fake_shell32(result=0)
        shell32.Shell_NotifyIconGetRect.side_effect = OSError("boom")
        ui, app, icon = self._ui_with_icon(hwnd=0x5678, visible=True)
        with mock.patch.object(tray_ui.platform, "system",
                               return_value="Windows"), \
             mock.patch.object(ctypes, "windll", windll, create=True):
            self.assertIsNone(ui._verify_icon_shown())

    def test_verify_and_log_off_windows_logs_nothing(self):
        ui, app, icon = self._ui_with_icon(hwnd=0x5678, visible=True)
        ui._verify_and_log_icon()
        app._log.assert_not_called()

    def test_verify_and_log_reports_shown_and_missing(self):
        import ctypes
        from tray_app import tray_ui
        for result, needle in ((0, "verified in the notification area"),
                               (1, "NOT visible in the notification area")):
            windll, shell32 = self._fake_shell32(result=result)
            ui, app, icon = self._ui_with_icon(hwnd=0x5678, visible=True)
            with mock.patch.object(tray_ui.platform, "system",
                                   return_value="Windows"), \
                 mock.patch.object(ctypes, "windll", windll, create=True):
                ui._verify_and_log_icon()
            lines = [c.args[0] for c in app._log.call_args_list]
            self.assertTrue(any(needle in m for m in lines), lines)

    def test_wait_for_icon_shown(self):
        ui, app, icon = self._ui_with_icon(hwnd=0x5678, visible=True)
        self.assertTrue(ui._wait_for_icon_shown(timeout=1.0))
        ui, app, icon = self._ui_with_icon(hwnd=None, visible=False)
        self.assertFalse(ui._wait_for_icon_shown(timeout=0.05))


class TestEndpointProbeCache(unittest.TestCase):
    """v1.3.2: endpoint state is probed on background threads and
    cached; UI reads never block on the network (a stopped module
    whose address drops the connection used to freeze Settings for
    the full 1 s probe timeout on every 500 ms poll)."""

    def _module(self, key="ableton", kind="ableton", port=8083):
        return ModuleSpec(key=key, name=key, host="100.64.0.1",
                          port=port, auth_env="MCP_PROXY_AUTH_TOKEN",
                          token_account=f"{key}-token", kind=kind)

    def test_get_never_blocks_while_probe_hangs(self):
        import threading
        import time
        release = threading.Event()
        calls = []

        def hanging_probe(host, port, timeout):
            calls.append((host, port, timeout))
            release.wait(5)
            return True

        module = self._module()
        cache = server.EndpointProbeCache(
            lambda: [module], probe=hanging_probe, interval=0.01)
        cache.start()
        try:
            start = time.monotonic()
            for _ in range(20):
                self.assertFalse(cache.get("ableton"))
            self.assertLess(time.monotonic() - start, 0.5)
            # Probe runs in the background with the same 1 s timeout.
            deadline = time.monotonic() + 2
            while not calls and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(calls[0], ("100.64.0.1", 8083, 1.0))
            release.set()
            deadline = time.monotonic() + 2
            while not cache.get("ableton") and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(cache.get("ableton"))
        finally:
            release.set()
            cache.stop()

    def test_probe_once_caches_result_and_failure(self):
        module = self._module()
        cache = server.EndpointProbeCache(
            lambda: [module], probe=lambda h, p, timeout: True)
        self.assertTrue(cache.probe_once(module))
        self.assertTrue(cache.get("ableton"))

        def boom(host, port, timeout):
            raise OSError("dropped")

        cache = server.EndpointProbeCache(lambda: [module], probe=boom)
        self.assertFalse(cache.probe_once(module))
        self.assertFalse(cache.get("ableton"))
        self.assertFalse(cache.get("unknown"))

    def test_funnel_module_is_probed_for_untracked_backend(self):
        # v1.3.3: the cached background probe of 8086 surfaces an
        # untracked backend so the UI can offer Stop as the remedy.
        probed = []
        funnel = self._module(key="funnel", kind="funnel", port=8086)
        cache = server.EndpointProbeCache(
            lambda: [funnel],
            probe=lambda h, p, timeout: probed.append(p) or True,
            interval=0.01)
        cache.start()
        try:
            import time
            deadline = time.monotonic() + 2
            while not cache.get("funnel") and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertIn(8086, probed)
            self.assertTrue(cache.get("funnel"))
        finally:
            cache.stop()

    def test_probe_listening_is_tcp_only_and_sends_nothing(self):
        # v1.3.4: presence probe must not send an HTTP request, or
        # the server logs a 401 twice a second.
        import socket
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(2)
        port = listener.getsockname()[1]
        try:
            self.assertTrue(server.probe_listening("127.0.0.1", port,
                                                  timeout=1.0))
            conn, _ = listener.accept()
            conn.settimeout(1)
            self.assertEqual(conn.recv(1024), b"")  # closed, no bytes
            conn.close()
        finally:
            listener.close()
        self.assertFalse(server.probe_listening("127.0.0.1", port,
                                               timeout=0.5))

    def test_probe_cache_default_probe_is_tcp_listening(self):
        cache = server.EndpointProbeCache(lambda: [])
        self.assertIs(cache._probe, server.probe_listening)

    def test_tray_app_endpoint_running_reads_cache_not_network(self):
        from tray_app.app import TrayApp
        app = object.__new__(TrayApp)
        module = self._module()
        app.settings = mock.Mock()
        app.settings.servers = [module]
        app.settings.module = lambda key: module if key == "ableton" else None
        app.controllers = {}
        app._endpoint_cache = mock.Mock()
        app._endpoint_cache.get.return_value = True
        with mock.patch("tray_app.server.probe_running") as probe:
            self.assertTrue(app.endpoint_running("ableton"))
            self.assertTrue(app.module_running("ableton"))
            self.assertTrue(app.any_running())
            probe.assert_not_called()
        app._endpoint_cache.get.assert_called_with("ableton")


class TestStartSerializationAndTreeStop(unittest.TestCase):
    """v1.3.3: slow uvx installs, double-start, tree teardown."""

    def test_backend_wait_covers_slow_install(self):
        self.assertEqual(server.START_TIMEOUT_SECONDS, 120.0)
        controller = server.ServerController(
            _platform_module(), log=lambda m: None)
        proc = mock.Mock()
        proc.poll.return_value = None
        proc.stdout = iter(())
        probes = {"n": 0}

        def probe(host, port, timeout=3.0):
            probes["n"] += 1
            # Port-free check first, then a long install: the
            # endpoint answers only on the 12th probe.
            return probes["n"] >= 12

        with mock.patch.object(server.subprocess, "Popen",
                               return_value=proc), \
                mock.patch.object(server, "probe_running", probe), \
                mock.patch.object(server, "PROBE_INTERVAL_SECONDS", 0):
            ok, message = controller.start("token")
        self.assertTrue(ok, message)
        self.assertGreaterEqual(probes["n"], 12)

    def test_second_start_during_startup_launches_nothing(self):
        import threading
        controller = server.ServerController(
            _platform_module(), log=lambda m: None)
        proc = mock.Mock()
        proc.poll.return_value = None
        proc.stdout = iter(())
        entered = threading.Event()
        release = threading.Event()
        probes = {"n": 0}

        def probe(host, port, timeout=3.0):
            probes["n"] += 1
            if probes["n"] == 1:
                return False  # port-free check
            entered.set()
            release.wait(5)
            return True

        result = {}
        with mock.patch.object(server.subprocess, "Popen",
                               return_value=proc) as popen, \
                mock.patch.object(server, "probe_running", probe), \
                mock.patch.object(server, "PROBE_INTERVAL_SECONDS", 0):
            thread = threading.Thread(
                target=lambda: result.update(r=controller.start("token")))
            thread.start()
            try:
                self.assertTrue(entered.wait(5))
                self.assertTrue(controller.is_starting)
                ok, message = controller.start("token")
                self.assertFalse(ok)
                self.assertIn("already starting", message)
            finally:
                release.set()
                thread.join(5)
        self.assertEqual(popen.call_count, 1)
        self.assertTrue(result["r"][0], result["r"])
        self.assertFalse(controller.is_starting)

    def test_windows_terminate_kills_whole_tree(self):
        controller = server.ServerController(
            _platform_module(), log=lambda m: None)
        proc = mock.Mock()
        proc.pid = 1234
        with mock.patch.object(server.platform, "system",
                               return_value="Windows"), \
                mock.patch.object(server.subprocess, "run") as run:
            controller._terminate_tree(proc)
        cmd = run.call_args.args[0]
        self.assertEqual(cmd, ["taskkill", "/T", "/PID", "1234"])
        proc.terminate.assert_not_called()

    def test_stop_verifies_port_free_and_clears_survivor(self):
        controller = server.ServerController(
            _platform_module(), log=lambda m: None)
        proc = mock.Mock()
        proc.poll.return_value = 0
        controller._proc = proc
        held = {"up": True}

        def probe(host, port, timeout=3.0):
            return held["up"]

        cleared = []

        def stop_external(host, port, timeout=5.0):
            cleared.append((host, port))
            held["up"] = False
            return True, "stopped survivor"

        with mock.patch.object(server, "probe_running", probe), \
                mock.patch.object(server, "stop_external_listener",
                                  stop_external):
            ok, message = controller.stop()
        self.assertTrue(ok, message)
        self.assertEqual(cleared, [("127.0.0.1", 8082)])
        self.assertFalse(held["up"])


if __name__ == "__main__":
    unittest.main()

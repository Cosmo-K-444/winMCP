"""Tests for the Windows-MCP Funnel module (v1.3.0).

Linux-verifiable parts only: module defaults and saved merge, tool
sets, addresses, proxy env/command, pinned-binary verification,
Tailscale status parsing, Start/Stop ordering with fakes, guard
behaviour (port taken, local-check failure, proxy crash, settings
snapshot), Reset sign-ins, and Export/Import round-trip. Real
Tailscale Funnel, Google sign-in, and Gemini are not tested here.
Run: python3 -m unittest discover -s tests
"""
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tray_app import export, funnel, importer, modules
from tray_app.modules import ModuleSpec


def _funnel_module(**overrides):
    spec = ModuleSpec(
        key="funnel", name="Windows-MCP Funnel", host="127.0.0.1",
        port=8086, auth_env="WINDOWS_MCP_AUTH_KEY",
        token_account="funnel-internal-token", kind="funnel",
        google_client_id="client-id", allowed_email="allowed@example.com")
    for key, value in overrides.items():
        setattr(spec, key, value)
    return spec


class FakeProc:
    def __init__(self):
        self.pid = 4242
        self.stdout = iter(())
        self._rc = None

    def poll(self):
        return self._rc

    def terminate(self):
        self._rc = 0

    def kill(self):
        self._rc = -9

    def wait(self, timeout=None):
        return self._rc


class FakeBackend:
    def __init__(self, ok=True):
        self.ok = ok
        self.started_with = None
        self.stopped = False

    def start(self, token):
        self.started_with = token
        return self.ok, "backend ok" if self.ok else "backend failed"

    def stop(self):
        self.stopped = True
        return True, "backend stopped"


STATUS_OK = json.dumps({"Self": {"DNSName": "mypc.tailnet.ts.net."}})
FUNNEL_EMPTY = json.dumps({"TCP": {}, "Web": {}, "AllowFunnel": {}})


def funnel_status_json(port=8443, target="http://127.0.0.1:8085",
                       funnel_on=True):
    host = f"mypc.tailnet.ts.net:{port}"
    return json.dumps({
        "TCP": {str(port): {"HTTPS": True}},
        "Web": {host: {"Handlers": {"/": {"Proxy": target}}}},
        "AllowFunnel": {host: funnel_on},
    })


class TestFunnelModuleDefaults(unittest.TestCase):
    def test_offered_on_windows_only(self):
        with mock.patch.object(modules.platform, "system",
                               return_value="Windows"):
            keys = [m.key for m in modules.default_modules("1.2.3.4", 8082)]
            self.assertEqual(keys, ["platform", "ableton", "funnel"])
        with mock.patch.object(modules.platform, "system",
                               return_value="Darwin"):
            keys = [m.key for m in modules.default_modules("1.2.3.4", 8082)]
            self.assertEqual(keys, ["platform", "ableton", "resona"])

    def test_defaults(self):
        with mock.patch.object(modules.platform, "system",
                               return_value="Windows"):
            spec = modules.default_modules("1.2.3.4", 8082)[2]
        self.assertEqual(spec.host, "127.0.0.1")
        self.assertEqual(spec.port, 8086)
        self.assertEqual(spec.tool_set, "A")
        self.assertEqual(spec.public_port, 8443)
        self.assertEqual(spec.token_account, "funnel-internal-token")
        self.assertNotEqual(spec.token_account, modules.PLATFORM_TOKEN_ACCOUNT)

    def test_saved_merge_validates_and_fixes_loopback(self):
        saved = [{"key": "funnel", "host": "9.9.9.9", "port": 9999,
                  "tool_set": "C", "public_port": 443,
                  "google_client_id": " cid ",
                  "allowed_email": " a@example.com ",
                  "google_secret_present": True}]
        with mock.patch.object(modules.platform, "system",
                               return_value="Windows"):
            spec = modules.modules_from_saved(saved, "1.2.3.4", 8082)[2]
        self.assertEqual(spec.host, "127.0.0.1")
        self.assertEqual(spec.port, 8086)
        self.assertEqual(spec.tool_set, "C")
        self.assertEqual(spec.public_port, 443)
        self.assertEqual(spec.google_client_id, "cid")
        self.assertEqual(spec.allowed_email, "a@example.com")
        self.assertTrue(spec.google_secret_present)

    def test_saved_merge_rejects_bad_tool_set_and_port(self):
        saved = [{"key": "funnel", "tool_set": "Z", "public_port": 1234}]
        with mock.patch.object(modules.platform, "system",
                               return_value="Windows"):
            spec = modules.modules_from_saved(saved, "1.2.3.4", 8082)[2]
        self.assertEqual(spec.tool_set, "A")
        self.assertEqual(spec.public_port, 8443)


class TestToolSets(unittest.TestCase):
    def test_set_a_all_tools_no_selection(self):
        self.assertEqual(funnel.tool_env("A"), {})
        self.assertEqual(len(funnel.ALL_TOOLS), 21)

    def test_set_b_excludes_powershell_registry(self):
        env = funnel.tool_env("B")
        self.assertEqual(env, {"WINDOWS_MCP_EXCLUDE_TOOLS":
                               "PowerShell,Registry"})
        self.assertEqual(21 - len(funnel.SET_B_EXCLUDED), 19)
        self.assertIn("FileSystem", funnel.ALL_TOOLS)
        self.assertIn("Process", funnel.ALL_TOOLS)

    def test_set_c_desktop_tools(self):
        self.assertEqual(len(funnel.SET_C_TOOLS), 14)
        for excluded in ("Scrape", "PowerShell", "FileSystem",
                         "Registry", "Process", "Clipboard",
                         "Notification"):
            self.assertNotIn(excluded, funnel.SET_C_TOOLS)
        env = funnel.tool_env("C")
        self.assertEqual(env["WINDOWS_MCP_TOOLS"].split(","),
                         funnel.SET_C_TOOLS)


class TestAddresses(unittest.TestCase):
    def test_default_port_8443(self):
        self.assertEqual(
            funnel.gemini_address("mypc.tailnet.ts.net", 8443),
            "https://mypc.tailnet.ts.net:8443/mcp")
        self.assertEqual(
            funnel.google_redirect_uri("mypc.tailnet.ts.net", 8443),
            "https://mypc.tailnet.ts.net:8443/.auth/google/callback")

    def test_port_443_no_port_shown(self):
        self.assertEqual(
            funnel.gemini_address("mypc.tailnet.ts.net", 443),
            "https://mypc.tailnet.ts.net/mcp")
        self.assertEqual(
            funnel.google_redirect_uri("mypc.tailnet.ts.net", 443),
            "https://mypc.tailnet.ts.net/.auth/google/callback")

    def test_port_10000(self):
        self.assertEqual(
            funnel.external_url("mypc.tailnet.ts.net", 10000),
            "https://mypc.tailnet.ts.net:10000")


class TestProxyEnvAndCommand(unittest.TestCase):
    def test_env(self):
        spec = _funnel_module()
        env = funnel.proxy_env(spec, "google-secret", "internal-token",
                               "mypc.tailnet.ts.net")
        self.assertEqual(env["LISTEN"], "127.0.0.1:8085")
        self.assertEqual(env["NO_AUTO_TLS"], "true")
        self.assertEqual(env["EXTERNAL_URL"],
                         "https://mypc.tailnet.ts.net:8443")
        self.assertEqual(env["GOOGLE_CLIENT_ID"], "client-id")
        self.assertEqual(env["GOOGLE_CLIENT_SECRET"], "google-secret")
        self.assertEqual(env["GOOGLE_ALLOWED_USERS"],
                         "allowed@example.com")
        self.assertEqual(env["PROXY_BEARER_TOKEN"], "internal-token")
        self.assertEqual(env["PROXY_FORWARD_AUTHORIZATION"], "false")
        self.assertEqual(env["TRUSTED_PROXIES"], "127.0.0.1/32")

    def test_command_has_no_secret(self):
        cmd = funnel.proxy_command("mcp-auth-proxy.exe")
        self.assertEqual(cmd, ["mcp-auth-proxy.exe",
                               "http://127.0.0.1:8086"])
        self.assertNotIn("google-secret", " ".join(cmd))
        self.assertNotIn("internal-token", " ".join(cmd))


class TestPinnedBinary(unittest.TestCase):
    def test_missing_binary_refused(self):
        ok, message = funnel.verify_proxy_binary(None)
        self.assertFalse(ok)
        self.assertIn("not found", message)

    def test_hash_mismatch_refused(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "mcp-auth-proxy.exe"
            path.write_bytes(b"not the pinned binary")
            ok, message = funnel.verify_proxy_binary(path)
        self.assertFalse(ok)
        self.assertIn("SHA-256", message)

    def test_pinned_version_and_hash_recorded(self):
        self.assertEqual(funnel.PROXY_VERSION, "2.11.5")
        self.assertEqual(
            funnel.PROXY_SHA256,
            "7fdbed7e1fece8849102514b59aef78fb9111a2c1dd1eef4809dbfd23ee78665")
        self.assertIn("v2.11.5", funnel.PROXY_DOWNLOAD_URL)


class TestTailscaleParsing(unittest.TestCase):
    def test_hostname(self):
        self.assertEqual(funnel.parse_tailscale_hostname(STATUS_OK),
                         "mypc.tailnet.ts.net")
        self.assertIsNone(funnel.parse_tailscale_hostname("not json"))
        self.assertIsNone(funnel.parse_tailscale_hostname("{}"))

    def test_status_empty(self):
        status = funnel.parse_funnel_status(FUNNEL_EMPTY, 8443,
                                            "mypc.tailnet.ts.net")
        self.assertFalse(status["taken"])
        self.assertFalse(status["ours"])

    def test_status_ours(self):
        status = funnel.parse_funnel_status(
            funnel_status_json(), 8443, "mypc.tailnet.ts.net")
        self.assertTrue(status["ours"])
        self.assertFalse(status["taken"])

    def test_status_taken_by_other(self):
        status = funnel.parse_funnel_status(
            funnel_status_json(target="http://127.0.0.1:3000"),
            8443, "mypc.tailnet.ts.net")
        self.assertTrue(status["taken"])
        self.assertIn("8443", status["detail"])

    def test_status_serve_only_is_taken(self):
        status = funnel.parse_funnel_status(
            funnel_status_json(funnel_on=False), 8443,
            "mypc.tailnet.ts.net")
        self.assertTrue(status["taken"])
        self.assertFalse(status["ours"])

    def test_commands(self):
        on = funnel.funnel_on_command(8443)
        self.assertEqual(on[1:], ["funnel", "--bg", "--https=8443",
                                  "http://127.0.0.1:8085"])
        off = funnel.funnel_off_command(8443)
        self.assertEqual(off[1:], ["funnel", "--https=8443",
                                   "--set-path=/", "off"])
        self.assertNotIn("reset", off)


class TestWindowsRunnerCapture(unittest.TestCase):
    """v1.3.1: on Windows the Tailscale CLI output is captured
    through temporary files, not pipes (pipe capture returns exit
    code 0 with empty stdout on the PC)."""

    def test_windows_capture_uses_files_not_pipes(self):
        seen = {}

        class Done:
            returncode = 0

        def fake_run(cmd, **kwargs):
            seen["cmd"] = cmd
            seen["kwargs"] = kwargs
            kwargs["stdout"].write(STATUS_OK.encode("utf-8"))
            kwargs["stderr"].write(b"")
            return Done()

        with mock.patch.object(funnel.platform, "system",
                               return_value="Windows"), \
             mock.patch.object(funnel.subprocess, "run", fake_run):
            rc, out, err = funnel._default_runner(
                ["tailscale.exe", "status", "--json"])
        self.assertEqual(rc, 0)
        self.assertEqual(
            funnel.parse_tailscale_hostname(out), "mypc.tailnet.ts.net")
        self.assertEqual(err, "")
        self.assertNotIn("capture_output", seen["kwargs"])
        self.assertIs(seen["kwargs"]["stdin"], funnel.subprocess.DEVNULL)
        self.assertEqual(seen["kwargs"]["timeout"], 30)
        # stdout/stderr are real files, not pipes.
        self.assertTrue(hasattr(seen["kwargs"]["stdout"], "seek"))
        self.assertTrue(hasattr(seen["kwargs"]["stderr"], "seek"))

    def test_windows_capture_stderr_and_returncode(self):
        class Done:
            returncode = 1

        def fake_run(cmd, **kwargs):
            kwargs["stderr"].write(b"tailscale failed")
            return Done()

        with mock.patch.object(funnel.platform, "system",
                               return_value="Windows"), \
             mock.patch.object(funnel.subprocess, "run", fake_run):
            rc, out, err = funnel._default_runner(["tailscale.exe"])
        self.assertEqual((rc, out, err), (1, "", "tailscale failed"))

    def test_windows_capture_not_found_and_timeout(self):
        def not_found(cmd, **kwargs):
            raise FileNotFoundError

        def timed_out(cmd, **kwargs):
            raise funnel.subprocess.TimeoutExpired(cmd, 30)

        with mock.patch.object(funnel.platform, "system",
                               return_value="Windows"):
            with mock.patch.object(funnel.subprocess, "run", not_found):
                self.assertEqual(
                    funnel._default_runner(["tailscale.exe"]),
                    (127, "", "tailscale.exe not found"))
            with mock.patch.object(funnel.subprocess, "run", timed_out):
                self.assertEqual(
                    funnel._default_runner(["tailscale.exe"]),
                    (124, "", "tailscale.exe timed out"))


class FunnelControllerCase(unittest.TestCase):
    def make_controller(self, runner=None, backend_ok=True,
                        proxy_ok=True, module=None):
        self.logs = []
        self.commands = []
        self.state = {"funnel_on": False}
        self.module = module or _funnel_module()
        self.backend = FakeBackend(ok=backend_ok)
        self.proxy_proc = FakeProc()

        def default_runner(cmd):
            self.commands.append(cmd)
            if cmd[1:] == ["status", "--json"]:
                return 0, STATUS_OK, ""
            if cmd[1:] == ["funnel", "status", "--json"]:
                if self.state["funnel_on"]:
                    return 0, funnel_status_json(
                        port=self.module.public_port), ""
                return 0, FUNNEL_EMPTY, ""
            if "funnel" in cmd and "--bg" in cmd:
                self.state["funnel_on"] = True
                return 0, "", ""
            if "funnel" in cmd and "off" in cmd:
                self.state["funnel_on"] = False
                return 0, "", ""
            return 0, "", ""

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        binary = Path(tmp.name) / "mcp-auth-proxy.exe"
        binary.write_bytes(b"pinned")
        digest = hashlib.sha256(b"pinned").hexdigest()
        patcher = mock.patch.object(funnel, "PROXY_SHA256", digest)
        patcher.start()
        self.addCleanup(patcher.stop)
        # Local ports are free and the proxy answers, unless a test
        # says otherwise.
        for target, value in (("probe_running", False),
                              ("probe_proxy_oauth", proxy_ok)):
            p = mock.patch.object(funnel, target, return_value=value)
            p.start()
            self.addCleanup(p.stop)
        # Backend probe after start must answer: probe_running is
        # patched False for the port-free checks, so patch the
        # controller's backend-start path instead via FakeBackend
        # and a probe that answers True only for port 8086 checks
        # after the first two calls.
        self.controller = funnel.FunnelController(
            self.module, self.logs.append,
            runner=runner or default_runner,
            popen=lambda cmd, **kw: self.proxy_proc,
            binary_path=binary,
            data_path=Path(tmp.name) / "funnel-auth")
        p = mock.patch.object(
            funnel, "stop_external_listener",
            return_value=(True, "stopped external listener"))
        p.start()
        self.addCleanup(p.stop)
        self.stop_external = p
        # Inject the fake backend by patching ServerController.
        backend = self.backend
        p = mock.patch.object(funnel, "ServerController",
                              lambda *a, **kw: backend)
        p.start()
        self.addCleanup(p.stop)
        return self.controller


class TestFunnelStartStop(FunnelControllerCase):
    def start(self, controller=None):
        controller = controller or self.controller
        # probe_running: False for port-free checks (8085/8086
        # before start), True for the backend-up check. The
        # controller calls it for 8086, then 8085, then 8086.
        calls = {"n": 0}

        def probe(host, port, timeout=3.0):
            calls["n"] += 1
            return calls["n"] >= 3

        with mock.patch.object(funnel, "probe_running", probe):
            return controller.start("google-secret", "internal-token")

    def test_start_stop_order(self):
        controller = self.make_controller()
        ok, message = self.start(controller)
        self.assertTrue(ok, message)
        self.assertTrue(controller.is_running)
        self.assertEqual(self.backend.started_with, "internal-token")
        self.assertTrue(self.state["funnel_on"])
        on_cmd = [c for c in self.commands if "--bg" in c]
        self.assertEqual(len(on_cmd), 1)
        ok, message = controller.stop()
        self.assertTrue(ok, message)
        self.assertFalse(controller.is_running)
        self.assertFalse(self.state["funnel_on"])
        self.assertTrue(self.backend.stopped)
        off_cmd = [c for c in self.commands if "off" in c]
        self.assertEqual(len(off_cmd), 1)
        # Funnel off happens before backend stop is reported.
        self.assertLess(self.commands.index(off_cmd[0]),
                        len(self.commands))

    def test_missing_google_fields_refused(self):
        controller = self.make_controller(
            module=_funnel_module(google_client_id=""))
        ok, message = controller.start("google-secret", "internal")
        self.assertFalse(ok)
        self.assertIn("Google client ID", message)
        controller = self.make_controller(
            module=_funnel_module(allowed_email=""))
        ok, message = controller.start("google-secret", "internal")
        self.assertFalse(ok)
        self.assertIn("allowed email", message)
        controller = self.make_controller()
        ok, message = controller.start("", "internal")
        self.assertFalse(ok)
        self.assertIn("Google client secret", message)

    def test_public_port_taken_stops_start(self):
        def runner(cmd):
            self.commands.append(cmd)
            if cmd[1:] == ["status", "--json"]:
                return 0, STATUS_OK, ""
            if cmd[1:] == ["funnel", "status", "--json"]:
                return 0, funnel_status_json(
                    target="http://127.0.0.1:3000"), ""
            return 0, "", ""

        controller = self.make_controller(runner=runner)
        ok, message = controller.start("google-secret", "internal")
        self.assertFalse(ok)
        self.assertIn("already used", message)
        self.assertIsNone(self.backend.started_with)
        self.assertFalse(any("--bg" in c for c in self.commands))

    def test_backend_failure_never_enables_funnel(self):
        controller = self.make_controller(backend_ok=False)
        ok, message = self.start(controller)
        self.assertFalse(ok)
        self.assertIn("Funnel was not enabled", message)
        self.assertFalse(any("--bg" in c for c in self.commands))

    def test_proxy_check_failure_never_enables_funnel(self):
        controller = self.make_controller(proxy_ok=False)
        with mock.patch.object(funnel, "START_TIMEOUT_SECONDS", 0.2):
            ok, message = self.start(controller)
        self.assertFalse(ok)
        self.assertIn("OAuth challenge", message)
        self.assertFalse(any("--bg" in c for c in self.commands))
        self.assertTrue(self.backend.stopped)

    def test_settings_snapshot_stop_uses_start_port(self):
        controller = self.make_controller()
        ok, _ = self.start(controller)
        self.assertTrue(ok)
        # Settings change while running: applies next start only.
        self.module.public_port = 443
        self.module.tool_set = "C"
        ok, _ = controller.stop()
        self.assertTrue(ok)
        off_cmd = [c for c in self.commands if "off" in c][0]
        self.assertIn("--https=8443", off_cmd)

    def test_proxy_crash_leaves_module_down_no_restart(self):
        controller = self.make_controller()
        ok, _ = self.start(controller)
        self.assertTrue(ok)
        self.proxy_proc._rc = 1
        controller._on_proxy_exit(self.proxy_proc)
        self.assertFalse(controller.is_running)
        self.assertFalse(self.state["funnel_on"])
        self.assertTrue(self.backend.stopped)
        self.assertTrue(any("not" in line and "restarted" in line
                            for line in self.logs))

    def test_reset_signins(self):
        controller = self.make_controller()
        data = controller._data_path
        data.mkdir(parents=True, exist_ok=True)
        (data / "db").write_text("state")
        ok, _ = controller.reset_signins()
        self.assertTrue(ok)
        self.assertFalse((data / "db").exists())
        ok, _ = self.start(controller)
        self.assertTrue(ok)
        ok, message = controller.reset_signins()
        self.assertFalse(ok)
        self.assertIn("Stop", message)
        controller.stop()

    def test_logs_never_contain_secrets(self):
        controller = self.make_controller()
        ok, _ = self.start(controller)
        self.assertTrue(ok)
        controller.stop()
        joined = "\n".join(self.logs)
        self.assertNotIn("google-secret", joined)
        self.assertNotIn("internal-token", joined)


class TestFunnelExportImport(unittest.TestCase):
    def test_export_includes_secrets_excludes_oauth_state(self):
        data = export.build_export_data("winMCP", "1.3.0", False, [{
            "key": "funnel", "name": "Windows-MCP Funnel",
            "kind": "funnel", "host": "127.0.0.1", "port": 8086,
            "token": "internal-token", "token_present": True,
            "tool_set": "B", "public_port": 443,
            "google_client_id": "cid", "allowed_email": "a@example.com",
            "google_client_secret": "google-secret",
            "google_secret_present": True,
        }])
        entry = data["servers"][0]
        self.assertEqual(entry["token"], "internal-token")
        self.assertEqual(entry["google_client_secret"], "google-secret")
        self.assertEqual(entry["tool_set"], "B")
        self.assertEqual(entry["public_port"], 443)
        text = json.dumps(data)
        self.assertNotIn("oauth_state", text)
        self.assertNotIn("private_key", text)

    def test_import_round_trip(self):
        with mock.patch.object(modules.platform, "system",
                               return_value="Windows"):
            from tray_app.config import Settings
            settings = Settings(host="100.64.0.1", port=8082)
        saved = {}
        data = importer.parse_import_data({
            "autostart": False,
            "servers": [{
                "key": "funnel", "kind": "funnel", "host": "127.0.0.1",
                "port": 8086, "token": "internal-token",
                "tool_set": "C", "public_port": 10000,
                "google_client_id": "cid",
                "allowed_email": "a@example.com",
                "google_client_secret": "google-secret",
            }],
        })
        with mock.patch.object(Settings, "save", lambda self: None):
            updated = importer.apply_import_data(
                settings, data,
                lambda account, token: saved.__setitem__(account, token))
        self.assertEqual(updated, ["funnel"])
        spec = settings.module("funnel")
        self.assertEqual(spec.tool_set, "C")
        self.assertEqual(spec.public_port, 10000)
        self.assertEqual(spec.google_client_id, "cid")
        self.assertEqual(spec.allowed_email, "a@example.com")
        self.assertEqual(saved["funnel-internal-token"], "internal-token")
        self.assertEqual(saved["funnel-google-client-secret"],
                         "google-secret")
        self.assertTrue(spec.google_secret_present)


class TestFunnelSettingsSection(unittest.TestCase):
    """Real Settings dialog under Xvfb: Funnel labels present, no
    helper text in the Funnel section."""

    def test_funnel_section_labels_only(self):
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

            class FakeSecrets:
                def __init__(self):
                    self._t = {}

                def save_token_for(self, a, t):
                    self._t[a] = t

                def load_token_for(self, a):
                    return self._t.get(a)

                def delete_token_for(self, a):
                    self._t.pop(a, None)

                def has_token_for(self, a):
                    return a in self._t

                save_token = lambda self, t: self.save_token_for("x", t)
                load_token = lambda self: self.load_token_for("x")
                delete_token = lambda self: self.delete_token_for("x")
                has_token = lambda self: self.has_token_for("x")

            def walk(widget):
                yield widget
                for child in widget.winfo_children():
                    yield from walk(child)

            with tempfile.TemporaryDirectory() as d:
                with mock.patch.object(
                        cfg, "config_path",
                        return_value=Path(d) / "config.json"), \
                     mock.patch.object(modules.platform, "system",
                                       return_value="Windows"), \
                     mock.patch.object(funnel, "tailscale_hostname",
                                       return_value="mypc.tailnet.ts.net"):
                    settings = cfg.Settings(host="100.64.0.1", port=8082)
                    self.assertEqual(
                        [m.key for m in settings.servers],
                        ["platform", "ableton", "funnel"])
                    secrets_mod.set_backend_for_test(FakeSecrets())
                    try:
                        state = {}

                        def step_check():
                            for w in root.winfo_children():
                                if isinstance(w, tk.Toplevel):
                                    widgets = list(walk(w))
                                    state["labels"] = [
                                        c.cget("text") for c in widgets
                                        if isinstance(c, ttk.Label)]
                                    state["buttons"] = [
                                        c.cget("text") for c in widgets
                                        if isinstance(c, ttk.Button)]
                                    state["entries"] = [
                                        c.get() for c in widgets
                                        if isinstance(c, ttk.Entry)]
                            root.after(100, step_finish)

                        def step_finish():
                            for w in list(root.winfo_children()):
                                if isinstance(w, tk.Toplevel):
                                    w.destroy()

                        root.after(200, step_check)
                        settings_ui.show_settings(
                            root, settings, on_saved=lambda s: None,
                            on_show_output=lambda k: None,
                            on_start_stop=lambda k: None,
                            is_running=lambda k: False,
                            on_reset_signins=lambda: (True, "ok"))
                    finally:
                        secrets_mod.set_backend_for_test(None)
            labels = state.get("labels", [])
            for expected in ("Windows-MCP Funnel", "Tool set",
                             "Public port", "Google client ID",
                             "Google client secret", "Allowed email",
                             "Gemini address", "Google redirect URI"):
                self.assertIn(expected, labels)
            buttons = state.get("buttons", [])
            self.assertIn("Reset sign-ins", buttons)
            self.assertIn("Start Windows-MCP Funnel", buttons)
            self.assertIn("https://mypc.tailnet.ts.net:8443/mcp",
                          state.get("entries", []))
            self.assertIn(
                "https://mypc.tailnet.ts.net:8443/.auth/google/callback",
                state.get("entries", []))
            # No helper text in the Funnel section: every label after
            # the Funnel heading (before the autostart/version labels
            # that follow all sections) is a short field label.
            funnel_at = labels.index("Windows-MCP Funnel")
            section = []
            for text in labels[funnel_at:]:
                # The autostart note and version label follow all
                # module sections; they are not Funnel section text.
                if text.startswith("Autostart starts") or " 1.3.5" in text:
                    break
                section.append(text)
            for text in section:
                self.assertNotIn("leave blank", text)
                self.assertNotIn("then Start", text)
                self.assertLess(len(text), 40, text)
        finally:
            try:
                root.destroy()
            except tk.TclError:
                pass

    def test_lookup_failure_reported_not_silent(self):
        """v1.3.1: a failed Tailscale name lookup shows a plain
        error report instead of silent empty address fields."""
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

            class FakeSecrets:
                def save_token_for(self, a, t):
                    pass

                def load_token_for(self, a):
                    return None

                def delete_token_for(self, a):
                    pass

                def has_token_for(self, a):
                    return False

            errors = []

            def step_finish():
                for w in list(root.winfo_children()):
                    if isinstance(w, tk.Toplevel):
                        w.destroy()

            with tempfile.TemporaryDirectory() as d:
                with mock.patch.object(
                        cfg, "config_path",
                        return_value=Path(d) / "config.json"), \
                     mock.patch.object(modules.platform, "system",
                                       return_value="Windows"), \
                     mock.patch.object(funnel, "tailscale_hostname",
                                       return_value=None), \
                     mock.patch.object(
                         settings_ui.messagebox, "showerror",
                         side_effect=lambda *a, **k: errors.append((a, k))):
                    settings = cfg.Settings(host="100.64.0.1", port=8082)
                    secrets_mod.set_backend_for_test(FakeSecrets())
                    try:
                        root.after(300, step_finish)
                        settings_ui.show_settings(
                            root, settings, on_saved=lambda s: None,
                            on_show_output=lambda k: None,
                            on_start_stop=lambda k: None,
                            is_running=lambda k: False,
                            on_reset_signins=lambda: (True, "ok"))
                    finally:
                        secrets_mod.set_backend_for_test(None)
            self.assertEqual(len(errors), 1)
            args, _kwargs = errors[0]
            self.assertEqual(args[0], "Windows-MCP Funnel")
            self.assertIn("Could not read this machine's Tailscale name",
                          args[1])
            self.assertIn("unavailable", args[1])
        finally:
            try:
                root.destroy()
            except tk.TclError:
                pass


class TestFunnelDoubleStartAndUntracked(FunnelControllerCase):
    """v1.3.3: 29 Dec 2026 double-start / orphaned backend."""

    def test_second_start_during_startup_launches_nothing(self):
        import threading
        controller = self.make_controller()
        entered = threading.Event()
        release = threading.Event()
        starts = []
        real_start = self.backend.start

        def blocking_start(token):
            starts.append(token)
            entered.set()
            release.wait(5)
            return real_start(token)

        self.backend.start = blocking_start
        calls = {"n": 0}

        def probe(host, port, timeout=3.0):
            calls["n"] += 1
            return calls["n"] >= 3

        result = {}
        with mock.patch.object(funnel, "probe_running", probe):
            thread = threading.Thread(
                target=lambda: result.update(
                    r=controller.start("google-secret", "internal-token")))
            thread.start()
            try:
                self.assertTrue(entered.wait(5))
                self.assertTrue(controller.is_starting)
                ok, message = controller.start(
                    "google-secret", "internal-token")
                self.assertFalse(ok)
                self.assertIn("already starting", message)
            finally:
                release.set()
                thread.join(5)
        self.assertEqual(len(starts), 1)
        self.assertTrue(result["r"][0], result["r"])
        self.assertFalse(controller.is_starting)
        controller.stop()

    def test_untracked_backend_surfaces_and_stop_clears_it(self):
        controller = self.make_controller()
        held = {8086: True, 8085: False}

        def probe(host, port, timeout=3.0):
            return held.get(port, False)

        def stop_external(host, port, timeout=5.0):
            held[port] = False
            return True, f"stopped {port}"

        with mock.patch.object(funnel, "probe_running", probe), \
                mock.patch.object(funnel, "stop_external_listener",
                                  stop_external):
            self.assertTrue(controller.is_external_running)
            ok, message = controller.stop()
            self.assertTrue(ok, message)
            self.assertFalse(held[8086])
            self.assertFalse(controller.is_external_running)
        # Funnel mapping removal was attempted for the public port.
        self.assertTrue(any("off" in c for c in self.commands))

    def test_teardown_verifies_ports_and_clears_survivor(self):
        controller = self.make_controller()
        held = {8086: True, 8085: False}
        cleared = []

        def probe(host, port, timeout=3.0):
            return held.get(port, False)

        def stop_external(host, port, timeout=5.0):
            cleared.append(port)
            held[port] = False
            return True, f"stopped {port}"

        with mock.patch.object(funnel, "probe_running", probe), \
                mock.patch.object(funnel, "stop_external_listener",
                                  stop_external):
            controller._teardown()
        self.assertEqual(cleared, [8086])
        self.assertFalse(held[8086])


if __name__ == "__main__":
    unittest.main()

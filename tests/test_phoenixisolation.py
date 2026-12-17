import importlib.util
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import phoenixisolation as iso
import phoenixwindows_isolation as win


class ScopeTests(unittest.TestCase):
    def test_path_inside_scope_allowed(self):
        root = Path(tempfile.gettempdir()) / "agent"
        scopes = iso.PermissionScopes(filesystem_write=[str(root)])
        self.assertEqual(scopes.check_path(str(root / "a.txt"), True),
                         str((root / "a.txt").resolve()))

    def test_path_outside_scope_refused(self):
        scopes = iso.PermissionScopes(filesystem_write=["/tmp/agent"])
        with self.assertRaises(iso.IsolationRefusal):
            scopes.check_path("/tmp/other/secret.txt", True)

    def test_traversal_refused(self):
        scopes = iso.PermissionScopes(filesystem_write=["/tmp/agent"])
        with self.assertRaises(iso.IsolationRefusal):
            scopes.check_path("/tmp/agent/../other/secret.txt", True)

    def test_relative_path_refused(self):
        scopes = iso.PermissionScopes(filesystem_write=["/tmp/agent"])
        with self.assertRaises(iso.IsolationRefusal):
            scopes.check_path("agent/a.txt", True)

    def test_application_allowlist_resolved(self):
        scopes = iso.PermissionScopes(applications=["python3"])
        resolved = scopes.check_application(["python3", "x"])
        self.assertTrue(os.path.isabs(resolved))
        self.assertEqual(resolved, os.path.realpath(resolved))
        with self.assertRaises(iso.IsolationRefusal):
            scopes.check_application(["curl", "https://example.com"])

    def test_empty_application_allowlist_refused(self):
        with self.assertRaises(iso.IsolationRefusal):
            iso.PermissionScopes().check_application(["python3"])

    def test_same_named_planted_binary_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            planted = Path(tmp) / "python3"
            planted.write_text("#!/bin/sh\nexit 0\n")
            planted.chmod(0o755)
            scopes = iso.PermissionScopes(applications=["python3"])
            with self.assertRaises(iso.IsolationRefusal):
                scopes.check_application([str(planted)])
            allowed = iso.PermissionScopes(
                applications=[str(planted)])
            self.assertEqual(
                allowed.check_application([str(planted)]),
                str(planted.resolve()))

    def test_relative_executable_path_refused(self):
        scopes = iso.PermissionScopes(applications=["python3"])
        with self.assertRaises(iso.IsolationRefusal):
            scopes.check_application(["./python3"])

    def test_network_deny_default(self):
        self.assertFalse(iso.PermissionScopes().check_network())
        self.assertTrue(
            iso.PermissionScopes(network="allow").check_network())

    def test_bad_agent_id_refused(self):
        for bad in ("../escape", "a.b", "a/b", "", "con", "-alpha",
                    "alpha-", "a" * 65):
            with self.assertRaises(iso.IsolationRefusal):
                iso.IsolationSpec(agent_id=bad).validate()

    def test_bad_limits_refused(self):
        with self.assertRaises(iso.IsolationRefusal):
            iso.IsolationSpec(
                agent_id="alpha",
                limits=iso.ResourceLimits(cpu_seconds=0)).validate()
        with self.assertRaises(iso.IsolationRefusal):
            iso.IsolationSpec(
                agent_id="alpha",
                limits=iso.ResourceLimits(memory_mb=True)).validate()


@unittest.skipUnless(sys.platform.startswith("linux"), "linux only")
class LinuxEnvironmentTests(unittest.TestCase):
    def make_env(self, tmp, **scope_kwargs):
        scope_kwargs.setdefault("applications", ["python3"])
        spec = iso.IsolationSpec(
            agent_id="alpha",
            scopes=iso.PermissionScopes(**scope_kwargs))
        env = iso.IsolatedEnvironment(spec, tmp)
        env._make_profile()
        env.display_number = 321
        env.display_name = ":321"
        return env

    def test_session_env_allowlist_no_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self.make_env(tmp)
            with mock.patch.dict(
                    os.environ,
                    {"PHOENIX_TEST_SECRET": "s3cr3tvalue",
                     "AWS_SECRET_ACCESS_KEY": "alsosecret",
                     "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/x"}):
                session = env.session_env()
            self.assertNotIn("PHOENIX_TEST_SECRET", session)
            self.assertNotIn("AWS_SECRET_ACCESS_KEY", session)
            self.assertNotIn("DBUS_SESSION_BUS_ADDRESS", session)
            self.assertNotIn("s3cr3tvalue", session.values())
            self.assertEqual(session["PATH"], iso.SAFE_PATH)
            self.assertEqual(session["HOME"], str(env.home))

    def test_sandbox_argv_namespaces_clearenv_narrow_binds(self):
        if not iso.sandbox_available()["netns"]:
            self.skipTest("network namespace unavailable on this host")
        with tempfile.TemporaryDirectory() as tmp:
            shared = Path(tmp) / "shared"
            shared.mkdir()
            env = self.make_env(
                tmp, filesystem_read=[str(shared)], network="deny")
            exe = env.spec.scopes.check_application(["python3"])
            with mock.patch.dict(
                    os.environ, {"PHOENIX_TEST_SECRET": "s3cr3tvalue"}):
                cmd = env._sandbox_argv(
                    ["python3", "-c", "pass"], exe, str(env.home))
            joined = "\0".join(cmd)
            self.assertIn("--clearenv", cmd)
            self.assertIn("--unshare-pid", cmd)
            self.assertIn("--unshare-ipc", cmd)
            self.assertIn("--unshare-uts", cmd)
            self.assertIn("--cap-drop", cmd)
            self.assertNotIn("s3cr3tvalue", joined)
            self.assertNotIn("PHOENIX_TEST_SECRET", joined)
            pairs = list(zip(cmd, cmd[1:], cmd[2:]))
            self.assertNotIn(("--ro-bind", "/etc", "/etc"), pairs)
            self.assertNotIn(("--bind", "/", "/"), pairs)
            self.assertIn("--chdir", cmd)
            self.assertEqual(cmd[cmd.index("--chdir") + 1],
                             str(env.home))
            self.assertEqual(cmd[-3:], [exe, "-c", "pass"])

    def test_sandbox_mount_order_scope_then_profile_then_socket(self):
        with tempfile.TemporaryDirectory() as tmp:
            shared = Path(tmp) / "shared"
            shared.mkdir()
            env = self.make_env(
                tmp, filesystem_write=[str(shared)], network="allow")
            exe = env.spec.scopes.check_application(["python3"])
            cmd = env._sandbox_argv(["python3"], exe, str(shared))
            scope_at = cmd.index(str(shared))
            home_at = cmd.index(str(env.home))
            socket_at = cmd.index("/tmp/.X11-unix/X321")
            auth_at = cmd.index(str(env.xauthority))
            tmpfs_at = cmd.index("/tmp")
            self.assertLess(tmpfs_at, scope_at)
            self.assertLess(scope_at, home_at)
            self.assertLess(home_at, socket_at)
            self.assertLess(socket_at, auth_at)
            self.assertEqual(cmd[cmd.index("--chdir") + 1],
                             str(shared.resolve()))

    def test_sandbox_broad_scope_root_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self.make_env(tmp, filesystem_read=[tmp],
                                network="allow")
            exe = env.spec.scopes.check_application(["python3"])
            with self.assertRaises(iso.IsolationRefusal):
                env._sandbox_argv(["python3"], exe, str(env.home))

    def test_sandbox_missing_scope_root_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = str(Path(tmp) / "missing")
            env = self.make_env(tmp, filesystem_read=[missing],
                                network="allow")
            exe = env.spec.scopes.check_application(["python3"])
            with self.assertRaises(iso.IsolationRefusal):
                env._sandbox_argv(["python3"], exe, str(env.home))

    def test_cwd_outside_bound_dirs_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self.make_env(tmp)
            with self.assertRaises(iso.IsolationRefusal):
                env._check_cwd(str(env.base))
            self.assertEqual(env._check_cwd(str(env.home)),
                             str(env.home.resolve()))

    def test_quota_refuses_launch(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self.make_env(tmp)
            env.spec.limits.disk_mb = 1
            (env.home / "big.bin").write_bytes(b"x" * (2 * 1024 * 1024))
            with self.assertRaises(iso.IsolationRefusal):
                env.launch(["python3", "-c", "pass"])

    def test_screenshot_scope_refused_before_capture(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self.make_env(tmp)
            with self.assertRaises(iso.IsolationRefusal):
                env.screenshot_png("/tmp/outside_shot.png")
            with self.assertRaises(iso.IsolationRefusal):
                env.screenshot_png(str(env.home / "shot.txt"))

    def test_input_guards(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self.make_env(tmp)
            for x, y in ((-1, 0), (0, -1), (env.spec.width, 0),
                         (0, env.spec.height), (True, 0)):
                with self.assertRaises(iso.IsolationRefusal):
                    env.click(x, y)
            with self.assertRaises(iso.IsolationRefusal):
                env.type_text("")
            with self.assertRaises(iso.IsolationRefusal):
                env.type_text("x" * (iso.MAX_TEXT_INPUT + 1))
            with self.assertRaises(iso.IsolationRefusal):
                env.clipboard_set("x" * (iso.MAX_CLIPBOARD + 1))

    def test_disk_usage_ignores_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self.make_env(tmp)
            outside = Path(tmp) / "outside.bin"
            outside.write_bytes(b"x" * 100000)
            (env.home / "link.bin").symlink_to(outside)
            self.assertLess(env.disk_usage_mb(), 0.05)


@unittest.skipUnless(
    sys.platform.startswith("linux")
    and importlib.util.find_spec("Xlib") is not None
    and iso.sandbox_available()["available"],
    "linux sandbox or Xlib unavailable")
@unittest.skipUnless(sys.platform.startswith("linux"), "linux only")
class LinuxLiveTests(unittest.TestCase):
    def test_launch_reap_and_stop_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            spec = iso.IsolationSpec(
                agent_id="alpha", width=640, height=480,
                scopes=iso.PermissionScopes(
                    applications=[sys.executable], network="deny"))
            env = iso.IsolatedEnvironment(spec, tmp)
            try:
                env.start()
                marker = env.home / "env.json"
                code = (
                    "import json,os,socket,time;"
                    "s=socket.socket();s.settimeout(1);"
                    "net=s.connect_ex(('1.1.1.1',53));"
                    "open(os.path.join(os.environ['HOME'],"
                    "'env.json'),'w').write(json.dumps({"
                    "'keys':sorted(os.environ),'net':net,"
                    "'home':os.environ['HOME']}));"
                    "time.sleep(30)")
                with mock.patch.dict(
                        os.environ,
                        {"PHOENIX_TEST_SECRET": "s3cr3tvalue"}):
                    info = env.launch([sys.executable, "-c", code])
                deadline = time.time() + 15
                while time.time() < deadline and not marker.exists():
                    time.sleep(0.1)
                self.assertTrue(marker.exists())
                payload = json.loads(marker.read_text())
                self.assertNotIn("PHOENIX_TEST_SECRET",
                                 payload["keys"])
                self.assertNotEqual(payload["net"], 0)
                self.assertEqual(payload["home"], str(env.home))
                self.assertIn(info["pid"], env._procs)
                env.stop()
                self.assertEqual(env._procs, {})
                self.assertEqual(env.apps, {})
                self.assertFalse(env.alive())
            finally:
                env.stop()

    def test_finished_app_reaped(self):
        with tempfile.TemporaryDirectory() as tmp:
            spec = iso.IsolationSpec(
                agent_id="beta", width=640, height=480,
                scopes=iso.PermissionScopes(
                    applications=[sys.executable], network="deny"))
            env = iso.IsolatedEnvironment(spec, tmp)
            try:
                env.start()
                info = env.launch(
                    [sys.executable, "-c", "pass"])
                deadline = time.time() + 15
                reaped = []
                while time.time() < deadline:
                    reaped = env.reap_apps()
                    if reaped:
                        break
                    time.sleep(0.1)
                self.assertEqual(len(reaped), 1)
                self.assertEqual(reaped[0]["pid"], info["pid"])
                self.assertEqual(reaped[0]["returncode"], 0)
                self.assertEqual(env.apps, {})
            finally:
                env.stop()


class WindowsPlanTests(unittest.TestCase):
    def test_collision_proof_names(self):
        names = {win.desktop_name(a) for a in
                 ("alpha-1", "alpha_1", "Alpha", "alpha")}
        self.assertEqual(len(names), 4)
        stations = {win.station_name(a) for a in
                    ("alpha-1", "alpha_1", "Alpha", "alpha")}
        self.assertEqual(len(stations), 4)
        self.assertTrue(win.desktop_name("alpha").startswith(
            "PhoenixAgent_alpha_"))
        self.assertTrue(win.station_name("alpha").startswith(
            "PhoenixStation_alpha_"))

    def test_bad_agent_id_refused_everywhere(self):
        for bad in ("../escape", "a.b", "con", ""):
            with self.assertRaises(iso.IsolationRefusal):
                win.desktop_name(bad)
            with self.assertRaises(iso.IsolationRefusal):
                win.WindowsIsolatedEnvironment(bad, "/tmp/agents")

    def test_environment_block_double_null(self):
        block = win.environment_block({"B": "2", "A": "1"})
        self.assertTrue(block.endswith("\0\0"))
        self.assertIn("A=1", block)
        with self.assertRaises(iso.IsolationRefusal):
            win.environment_block({"BAD=KEY": "1"})

    def test_profile_env_allowlist_no_secrets(self):
        profile = win.WindowsAgentProfile("alpha", "/tmp/agents")
        with mock.patch.dict(
                os.environ,
                {"PHOENIX_TEST_SECRET": "s3cr3tvalue",
                 "AWS_SECRET_ACCESS_KEY": "alsosecret"}):
            env = profile.env()
        self.assertNotIn("PHOENIX_TEST_SECRET", env)
        self.assertNotIn("AWS_SECRET_ACCESS_KEY", env)
        self.assertNotIn("s3cr3tvalue", env.values())
        self.assertIn("alpha", env["HOME"])
        self.assertIn("alpha", env["PHOENIX_BROWSER_PROFILE"])
        self.assertEqual(env["PHOENIX_AGENT_ID"], "alpha")
        allowed = set(win.ENV_ALLOWLIST) | set(win.ENV_PROFILE_KEYS)
        self.assertLessEqual(set(env), allowed)

    def test_profile_base_collision_proof(self):
        one = win.WindowsAgentProfile("Alpha", "/tmp/agents")
        two = win.WindowsAgentProfile("alpha", "/tmp/agents")
        self.assertNotEqual(str(one.base).lower(),
                            str(two.base).lower())

    def test_state_names_pc_unproven_and_network_limit(self):
        env = win.WindowsIsolatedEnvironment("alpha", "/tmp/agents")
        state = env.state()
        self.assertFalse(state["proven"])
        self.assertIn("pending", state["reason"])
        self.assertEqual(state["desktop"], win.desktop_name("alpha"))
        self.assertIn("refused", state["network_enforcement"])

    def test_start_refuses_off_windows(self):
        if win.IS_WINDOWS:
            self.skipTest("windows host")
        env = win.WindowsIsolatedEnvironment("alpha", "/tmp/agents")
        with self.assertRaises(iso.IsolationRefusal):
            env.start()

    def test_network_deny_launch_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = win.WindowsIsolatedEnvironment(
                "alpha", tmp,
                scopes=iso.PermissionScopes(
                    applications=[sys.executable], network="deny"))
            with self.assertRaises(iso.IsolationRefusal):
                env.launch([sys.executable, "-c", "pass"])

    def test_empty_allowlist_launch_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = win.WindowsIsolatedEnvironment(
                "alpha", tmp,
                scopes=iso.PermissionScopes(network="allow"))
            with self.assertRaises(iso.IsolationRefusal):
                env.launch([sys.executable, "-c", "pass"])

    def test_filesystem_scopes_launch_and_screenshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = win.WindowsIsolatedEnvironment(
                "alpha", tmp,
                scopes=iso.PermissionScopes(
                    applications=[sys.executable], network="allow"))
            env.profile.ensure()
            with self.assertRaises(iso.IsolationRefusal):
                env.launch([sys.executable, "/tmp/outside.py"])
            with self.assertRaises(iso.IsolationRefusal):
                env.launch([sys.executable, "-c", "pass"],
                           cwd="/tmp")
            with self.assertRaises(iso.IsolationRefusal):
                env.screenshot_window(123, "/tmp/shot.png")
            with self.assertRaises(iso.IsolationRefusal):
                env.screenshot_window(
                    123, str(env.profile.home / "shot.txt"))

    def test_input_guards(self):
        env = win.WindowsIsolatedEnvironment("alpha", "/tmp/agents")
        for hwnd, x, y in ((0, 0, 0), (-1, 0, 0), (True, 0, 0),
                           (10, -1, 0), (10, 0, -1)):
            with self.assertRaises(iso.IsolationRefusal):
                env.click(hwnd, x, y)
        with self.assertRaises(iso.IsolationRefusal):
            env.type_text(10, "")
        with self.assertRaises(iso.IsolationRefusal):
            env.clipboard_set("x" * (win.MAX_CLIPBOARD + 1))

    def test_foreign_hwnd_and_bounds_helpers(self):
        self.assertTrue(win.hwnd_allowed(50, [10, 20], 10, 7, [7]))
        self.assertFalse(win.hwnd_allowed(50, [10, 20], 99, 7, [7]))
        self.assertFalse(win.hwnd_allowed(50, [10, 20], 10, 8, [7]))
        self.assertTrue(win.click_in_bounds(0, 0, 100, 50))
        self.assertFalse(win.click_in_bounds(100, 0, 100, 50))
        self.assertFalse(win.click_in_bounds(0, 50, 100, 50))

    def test_job_limit_flags_cover_cpu_memory_process_kill(self):
        flags = win.job_limit_flags()
        for flag in (win.JOB_OBJECT_LIMIT_PROCESS_TIME,
                     win.JOB_OBJECT_LIMIT_JOB_TIME,
                     win.JOB_OBJECT_LIMIT_ACTIVE_PROCESS,
                     win.JOB_OBJECT_LIMIT_PROCESS_MEMORY,
                     win.JOB_OBJECT_LIMIT_JOB_MEMORY,
                     win.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE):
            self.assertTrue(flags & flag)

    def test_host_config_validation_no_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = win.WindowsIsolatedEnvironment(
                "alpha", tmp,
                scopes=iso.PermissionScopes(
                    applications=[sys.executable], network="allow"))
            env.profile.ensure()
            config = env._config()
            self.assertEqual(win.validate_host_config(config), config)
            bad = json.loads(json.dumps(config))
            bad["env"]["PHOENIX_TEST_SECRET"] = "s3cr3tvalue"
            with self.assertRaises(iso.IsolationRefusal):
                win.validate_host_config(bad)
            bad = json.loads(json.dumps(config))
            bad["desktop"] = win.desktop_name("beta")
            with self.assertRaises(iso.IsolationRefusal):
                win.validate_host_config(bad)
            bad = json.loads(json.dumps(config))
            bad["extra"] = True
            with self.assertRaises(iso.IsolationRefusal):
                win.validate_host_config(bad)

    def test_host_launch_refusal_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = win.WindowsIsolatedEnvironment(
                "alpha", tmp,
                scopes=iso.PermissionScopes(
                    applications=[sys.executable], network="deny"))
            env.profile.ensure()
            config = env._config()
            exe = os.path.realpath(sys.executable)
            refusal = win.host_launch_refusal(
                config, [exe, "-c", "pass"], exe,
                str(env.profile.home))
            self.assertIn("network deny", refusal)
            config["scopes"]["network"] = "allow"
            self.assertIsNone(win.host_launch_refusal(
                config, [exe, "-c", "pass"], exe,
                str(env.profile.home)))
            self.assertIsNotNone(win.host_launch_refusal(
                config, [exe, "/tmp/outside.py"], exe,
                str(env.profile.home)))


class FakeHost:
    def __init__(self, replies, stderr_lines=()):
        self.stdout = io.StringIO(
            "".join(json.dumps(r) + "\n" for r in replies))
        self.stderr = io.StringIO(
            "".join(line + "\n" for line in stderr_lines))
        self.stdin = io.StringIO()
        self.pid = 4242
        self._poll = None
        self.terminated = False
        self.killed = False

    def poll(self):
        return self._poll

    def terminate(self):
        self.terminated = True
        self._poll = 1

    def kill(self):
        self.killed = True
        self._poll = 1

    def wait(self, timeout=None):
        self._poll = 1
        return 1


class WindowsProtocolTests(unittest.TestCase):
    def make_env(self, tmp):
        return win.WindowsIsolatedEnvironment(
            "alpha", tmp,
            scopes=iso.PermissionScopes(
                applications=[sys.executable], network="allow"))

    def test_reply_sequence_matching_and_stderr_drain(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self.make_env(tmp)
            host = FakeHost(
                [{"ok": True, "seq": 1, "pong": True}],
                stderr_lines=["noise %d" % i for i in range(300)])
            env.host = host
            env._attach_host(host)
            reply = env.command("ping")
            self.assertTrue(reply["ok"])
            self.assertTrue(reply["pong"])
            sent = json.loads(host.stdin.getvalue())
            self.assertEqual(sent["seq"], 1)
            self.assertEqual(sent["action"], "ping")
            deadline = time.time() + 5
            while time.time() < deadline \
                    and len(env._stderr_tail) < win.MAX_STDERR_LINES:
                time.sleep(0.05)
            self.assertEqual(len(env._stderr_tail),
                             win.MAX_STDERR_LINES)
            env.stop()

    def test_reply_sequence_mismatch_kills_host(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self.make_env(tmp)
            host = FakeHost([{"ok": True, "seq": 99}])
            env.host = host
            env._attach_host(host)
            reply = env.command("ping")
            self.assertFalse(reply["ok"])
            self.assertIn("sequence mismatch", reply["reason"])
            self.assertTrue(host.terminated)
            self.assertIsNone(env.host)

    def test_stop_is_final_until_recover(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self.make_env(tmp)
            host = FakeHost([{"ok": True, "seq": 1,
                              "stopped": True}])
            env.host = host
            env._attach_host(host)
            env.stop()
            self.assertIsNone(env.host)
            with self.assertRaises(iso.IsolationRefusal):
                env.command("ping")


if __name__ == "__main__":
    unittest.main()

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import phoenixisolation as iso
import phoenixwindows_isolation as win


class ScopeTests(unittest.TestCase):
    def test_path_inside_scope_allowed(self):
        import tempfile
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

    def test_application_allowlist(self):
        scopes = iso.PermissionScopes(applications=["python3"])
        self.assertEqual(scopes.check_application(["python3", "x"]),
                         "python3")
        with self.assertRaises(iso.IsolationRefusal):
            scopes.check_application(["curl", "https://example.com"])

    def test_network_deny_default(self):
        self.assertFalse(iso.PermissionScopes().check_network())
        self.assertTrue(
            iso.PermissionScopes(network="allow").check_network())

    def test_bad_agent_id_refused(self):
        with self.assertRaises(iso.IsolationRefusal):
            iso.IsolationSpec(agent_id="../escape").validate()


class WindowsPlanTests(unittest.TestCase):
    def test_desktop_and_station_names(self):
        self.assertEqual(win.desktop_name("alpha-1"),
                         "PhoenixAgent_alpha_1")
        self.assertEqual(win.station_name("alpha-1"),
                         "PhoenixStation_alpha_1")

    def test_environment_block_double_null(self):
        block = win.environment_block({"B": "2", "A": "1"})
        self.assertTrue(block.endswith("\0\0"))
        self.assertIn("A=1", block)

    def test_profile_env_points_inside_agent_tree(self):
        profile = win.WindowsAgentProfile("alpha", "/tmp/agents")
        env = profile.env()
        self.assertIn("alpha", env["HOME"])
        self.assertIn("alpha", env["PHOENIX_BROWSER_PROFILE"])
        self.assertEqual(env["PHOENIX_AGENT_ID"], "alpha")

    def test_state_names_pc_unproven(self):
        env = win.WindowsIsolatedEnvironment("alpha", "/tmp/agents")
        state = env.state()
        self.assertFalse(state["proven"])
        self.assertIn("pending", state["reason"])
        self.assertEqual(state["desktop"], "PhoenixAgent_alpha")

    def test_start_refuses_off_windows(self):
        if win.IS_WINDOWS:
            self.skipTest("windows host")
        env = win.WindowsIsolatedEnvironment("alpha", "/tmp/agents")
        with self.assertRaises(iso.IsolationRefusal):
            env.start()


if __name__ == "__main__":
    unittest.main()

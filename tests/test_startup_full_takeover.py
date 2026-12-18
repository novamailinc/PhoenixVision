import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from mock_backend import MockBackend
from phoenixvision import BridgeState


class StartupFullTakeoverTests(unittest.TestCase):
    def make_state(self, root):
        return BridgeState(
            backend=MockBackend(), token="test",
            audit_path=root / "audit.jsonl", stop_path=root / "STOP")

    def test_default_startup_arms_full_access_full_takeover(self):
        with tempfile.TemporaryDirectory() as folder:
            state = self.make_state(Path(folder))
            self.assertTrue(state.settings["startup_full_takeover"])
            self.assertEqual(state.settings["audio_mode"], "full_takeover")
            status = state.arm_startup_default()
            self.assertTrue(status["armed"])
            self.assertEqual(status["armed_scope"], "full")
            self.assertTrue(status["full_takeover"])
            self.assertEqual(status["effective_mode"], "full_takeover")

    def test_emergency_stop_disarms_live_session(self):
        with tempfile.TemporaryDirectory() as folder:
            state = self.make_state(Path(folder))
            state.arm_startup_default()
            status = state.disarm("Emergency stop")
            self.assertFalse(status["armed"])
            self.assertEqual(status["armed_scope"], "none")
            self.assertFalse(status["full_takeover"])

    def test_stop_file_blocks_startup_default(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "STOP").write_text("stop", encoding="ascii")
            state = self.make_state(root)
            status = state.arm_startup_default()
            self.assertFalse(status["armed"])
            self.assertFalse(status["full_takeover"])

    def test_local_nonfull_mode_turns_startup_default_off(self):
        with tempfile.TemporaryDirectory() as folder:
            state = self.make_state(Path(folder))
            state.arm_startup_default()
            settings = state.update_settings({"audio_mode": "guide"})["settings"]
            self.assertFalse(settings["startup_full_takeover"])
            self.assertFalse(state.full_takeover)


if __name__ == "__main__":
    unittest.main()

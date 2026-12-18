import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1] / "engine"
sys.path.insert(0, str(APP_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import phoenixvision  # noqa: E402
from mock_backend import MockBackend  # noqa: E402
from phoenixvision import BridgeState  # noqa: E402


class PcNavigationRegressionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.backend = MockBackend()
        self.state = BridgeState(
            backend=self.backend,
            token="test-token",
            audit_path=self.root / "audit.jsonl",
            stop_path=self.root / "STOP",
        )
        self.state.settings["audio_mode"] = "drive"
        self.state.arm(5, "regression test", scope="full", full_takeover=True)

    def tearDown(self):
        self.temp.cleanup()

    def note_age(self, age_ms):
        self.state.latest_frame_captured_monotonic_ms = (
            time.monotonic() * 1000.0 - age_ms)

    def test_persisted_low_gate_migrates_to_floor(self):
        self.state.update_settings({"max_frame_age_ms": 200})
        self.assertEqual(self.state.settings["max_frame_age_ms"], 750)

    def test_measured_cadence_covers_exact_pc_action_ages(self):
        self.state.settings["max_frame_age_ms"] = 200
        self.state.frame_intervals_ms = [286.0] * 12
        self.state.frame_capture_durations_ms = [266.0] * 12
        self.assertGreater(
            self.state.effective_frame_age_limit_ms(), 453.0)
        for age in (203.0, 234.0, 375.0, 453.0):
            self.note_age(age)
            result = self.state.perform(
                {"type": "move", "x": 200, "y": 200})
            self.assertTrue(result["ok"], age)
        self.assertEqual(self.state.action_count, 4)

    def test_stale_action_waits_and_captures_fresh_sight(self):
        self.state.settings["max_frame_age_ms"] = 750
        self.note_age(5000)
        started = time.monotonic()
        result = self.state.perform({"type": "move", "x": 300, "y": 300})
        self.assertTrue(result["ok"])
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertLess(self.state.measured_frame_age_ms(), 750)

    def test_frozen_capture_still_refuses_after_bounded_wait(self):
        self.state.settings["max_frame_age_ms"] = 750
        self.note_age(5000)

        def frozen():
            raise RuntimeError("capture frozen")

        self.backend.screenshot_rgba = frozen
        original = phoenixvision.FRESH_FRAME_WAIT_SECONDS
        phoenixvision.FRESH_FRAME_WAIT_SECONDS = 0.45
        try:
            started = time.monotonic()
            with self.assertRaises(PermissionError):
                self.state.perform({"type": "move", "x": 300, "y": 300})
            self.assertLess(time.monotonic() - started, 1.0)
        finally:
            phoenixvision.FRESH_FRAME_WAIT_SECONDS = original

    def test_hung_focus_times_out_without_wedging_engine(self):
        self.note_age(0)
        release = threading.Event()

        def hung_focus(_title):
            release.wait(5)
            return {"title": "late"}

        self.backend.focus_window = hung_focus
        original = phoenixvision.WINDOW_OPERATION_TIMEOUT_SECONDS
        phoenixvision.WINDOW_OPERATION_TIMEOUT_SECONDS = 0.2
        try:
            started = time.monotonic()
            with self.assertRaises(TimeoutError):
                self.state.perform(
                    {"type": "focus_window", "title": "Chrome"})
            self.assertLess(time.monotonic() - started, 1.0)

            # State, frame and mouse remain responsive while the
            # hung window thread is still outstanding.
            status = self.state.status()
            self.assertTrue(status["armed"])
            _image, metadata = self.state.frame(
                max_width=640, image_format="jpeg", quality=60)
            self.assertGreater(metadata["frame"], 0)
            self.note_age(0)
            result = self.state.perform(
                {"type": "move", "x": 250, "y": 250})
            self.assertTrue(result["ok"])

            # A second window operation fails fast instead of
            # piling another blocked thread onto the engine.
            started = time.monotonic()
            with self.assertRaises(TimeoutError):
                self.state.perform(
                    {"type": "focus_window", "title": "Chrome"})
            self.assertLess(time.monotonic() - started, 0.5)
        finally:
            phoenixvision.WINDOW_OPERATION_TIMEOUT_SECONDS = original
            release.set()


if __name__ == "__main__":
    unittest.main()

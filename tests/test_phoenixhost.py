import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
from phoenixhost import PhoenixHostDecisionProvider, write_decision


class HostProviderTests(unittest.TestCase):
    def event(self):
        return {"kind": "wake_command", "command": "open browser",
                "transcript": "Phoenix open browser",
                "frame": {"metadata": {"width": 1280}, "image": b"jpeg",
                          "age_ms": 12, "sequence": 7},
                "audio": {"metadata": {}, "pcm": b"1234"}}

    def test_phoenix_decision_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            provider = PhoenixHostDecisionProvider(tmp, timeout_seconds=5)

            def decide():
                latest = Path(tmp) / "latest-observation.json"
                while not latest.exists():
                    time.sleep(0.01)
                obs = json.loads(latest.read_text())
                write_decision(tmp, obs["observation_id"],
                               [{"type": "move", "x": 10, "y": 20}],
                               "Phoenix chose visible target")
            threading.Thread(target=decide, daemon=True).start()
            self.assertEqual(provider(self.event()),
                             [{"type": "move", "x": 10, "y": 20}])
            self.assertEqual(provider.decisions, 1)

    def test_no_decision_holds(self):
        with tempfile.TemporaryDirectory() as tmp:
            provider = PhoenixHostDecisionProvider(tmp, timeout_seconds=1)
            self.assertEqual(provider(self.event()), [])
            self.assertEqual(provider.holds, 1)

    def test_wrong_provider_rejected(self):
        with self.assertRaises(ValueError):
            PhoenixHostDecisionProvider._validate(
                {"observation_id": "x", "provider": "fixed",
                 "actions": []}, "x")


if __name__ == "__main__":
    unittest.main()

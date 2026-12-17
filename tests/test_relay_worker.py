import shutil
import subprocess
import unittest
from pathlib import Path


HARNESS = Path(__file__).resolve().parent / "relay_worker_harness.mjs"


class RelayWorkerFreshnessTests(unittest.TestCase):
    def test_worker_frame_freshness_and_counters(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is required for the relay worker harness")
        result = subprocess.run(
            [node, str(HARNESS)],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(
            result.returncode, 0,
            "worker harness failed\nstdout: %s\nstderr: %s" % (
                result.stdout, result.stderr))
        self.assertIn('"ok":true', result.stdout)


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine"))

from phoenixswarm import (SWARM_SIZE, WORKER_COLORS, WORKER_NAMES,
                          PhoenixSwarm, SwarmRefusal,
                          windows_swarm_plan)


class SwarmTests(unittest.TestCase):
    def test_default_size_is_seven_reserve_workers(self):
        self.assertEqual(SWARM_SIZE, 7)

    def test_reserved_color_per_swarm_agent(self):
        self.assertEqual(WORKER_COLORS[:7],
                         ("blue", "red", "orange", "indigo", "green",
                          "violet", "gold"))
        self.assertEqual(len(set(WORKER_COLORS[:7])), 7)
        self.assertEqual(WORKER_NAMES[:7],
                         ("atlas", "beacon", "comet", "delta", "ember",
                          "flare", "glint"))

    def test_bad_size_refused(self):
        with self.assertRaises(SwarmRefusal):
            PhoenixSwarm("/tmp/phoenix_swarm_unit", size=0)
        with self.assertRaises(SwarmRefusal):
            windows_swarm_plan(99)

    def test_submit_before_start_refused(self):
        swarm = PhoenixSwarm("/tmp/phoenix_swarm_unit", size=7)
        with self.assertRaises(SwarmRefusal):
            swarm.submit("work", lambda worker: None)

    def test_windows_plan_honest_unproven(self):
        plan = windows_swarm_plan(7)
        self.assertFalse(plan["proven"])
        self.assertEqual(len(plan["workers"]), 7)
        names = {w["desktop"] for w in plan["workers"]}
        self.assertEqual(len(names), 7)
        self.assertTrue(plan["limits"])

    def test_state_shape_before_start(self):
        swarm = PhoenixSwarm("/tmp/phoenix_swarm_unit", size=7)
        state = swarm.state()
        self.assertEqual(state["coordinator"], "phoenix")
        self.assertEqual(state["size"], 7)
        self.assertTrue(state["user_cursor_untouched"])


if __name__ == "__main__":
    unittest.main()

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
from phoenixextreme import ExtremePhoenix, LatencySample


class ExtremeTests(unittest.TestCase):
    def test_hybrid_router_prefers_accessibility(self):
        extreme = ExtremePhoenix()
        route = extreme.router.choose({"available_paths": ["vision", "dom", "accessibility"]})
        self.assertEqual(route["path"], "accessibility")
        self.assertLess(route["expected_action_ms"], 50)

    def test_latency_budget_targets(self):
        extreme = ExtremePhoenix()
        for _ in range(20):
            extreme.latency.add(LatencySample(12, 8, 5, 45, 20, 15, 40, 18000))
        report = extreme.latency.report()
        self.assertTrue(report["beats_target"])
        self.assertLess(report["reaction_p50_ms"], 150)

    def test_voice_duplex_negation_and_barge_in(self):
        extreme = ExtremePhoenix()
        self.assertTrue(extreme.voice.partial_event("no wait open Chrome")["negation_detected"])
        self.assertTrue(extreme.voice.barge_in("stop and open Files")["redirect"])
        self.assertTrue(extreme.voice.final_event("open Files", True)["execute_now"])

    def test_skill_replay_and_verification(self):
        extreme = ExtremePhoenix()
        extreme.skills.teach("open chrome", [{"action": "launch", "app": "chrome"}])
        self.assertTrue(extreme.skills.replay("open chrome")["deterministic"])
        result = extreme.verifier.verify({"frame_hash": "a"}, {"frame_hash": "b"})
        self.assertTrue(result["passed"])

    def test_capabilities_exceed_single_session(self):
        extreme = ExtremePhoenix()
        report = extreme.capability_report()
        self.assertTrue(report["multi_session_parallel"])
        self.assertTrue(report["never_retake_pointer_without_resume"])
        self.assertTrue(report["spoken_replies"])


if __name__ == "__main__":
    unittest.main()


class CompanionTests(unittest.TestCase):
    def test_companion_states_and_modes(self):
        from phoenixextreme import CompanionCursor
        cursor = CompanionCursor()
        self.assertEqual(cursor.set_mode("background")["rules"]["pointer_moves"], False)
        result = cursor.set_state("working", {"x": 500, "y": 300, "name": "Continue"})
        self.assertTrue(result["design"]["trail"])
        self.assertTrue(result["black_and_white"])

    def test_instant_commands_no_model(self):
        from phoenixextreme import InstantCommands
        result = InstantCommands().parse("scroll down")
        self.assertFalse(result["model_call"])
        self.assertEqual(result["expected_ms"], 1)

    def test_six_clocks(self):
        from phoenixextreme import SixClocks
        result = SixClocks().record(10, 5, 40, 3, 20, 12)
        self.assertEqual(result["total_ms"], 90)
        self.assertEqual(result["slowest"], "inference_ms")

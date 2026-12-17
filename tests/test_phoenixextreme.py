import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import phoenixextreme as extreme_module
from phoenixextreme import (CompanionCursor, ExtremePhoenix, LatencyBudget,
                            LatencySample, ProvenanceMemory, SixClocks,
                            SkillReplay, UndoJournal)


class ExtremeTests(unittest.TestCase):
    def test_hybrid_router_prefers_accessibility(self):
        extreme = ExtremePhoenix()
        route = extreme.router.choose(
            {"available_paths": ["vision", "dom", "accessibility", "dom"]})
        self.assertEqual(route["path"], "accessibility")
        self.assertEqual(route["fallback_paths"], ["dom", "vision"])
        self.assertIsNone(route["confidence"])
        self.assertIsNone(route["expected_action_ms"])

    def test_hybrid_router_invents_no_path(self):
        extreme = ExtremePhoenix()
        route = extreme.router.choose({"available_paths": ["unknown"]})
        self.assertIsNone(route["path"])
        self.assertEqual(route["fallback_paths"], [])
        with self.assertRaises(ValueError):
            extreme.router.choose({"available_paths": ["dom"],
                                   "confidence": math.nan})

    def test_latency_budget_targets_and_bounds(self):
        latency = LatencyBudget(max_samples=3)
        for _ in range(20):
            latency.add(LatencySample(12, 8, 5, 45, 20, 15, 40, 18000))
        report = latency.report()
        self.assertTrue(report["beats_target"])
        self.assertLess(report["reaction_p50_ms"], 150)
        self.assertEqual(report["samples"], 3)
        self.assertEqual(report["dropped_samples"], 17)
        with self.assertRaises(ValueError):
            LatencySample(math.nan, 8, 5, 45, 20, 15, 40)
        with self.assertRaises(ValueError):
            LatencySample(12, 8, 5, 45, 20, 15, -1)

    def test_voice_words_never_become_commands(self):
        extreme = ExtremePhoenix()
        partial = extreme.voice.partial_event("stop cancel click scroll down")
        self.assertFalse(partial["prepare_action"])
        self.assertFalse(partial["execute_now"])
        self.assertTrue(partial["decision_required"])
        final = extreme.voice.final_event("scroll down and click", True)
        self.assertFalse(final["execute_now"])
        self.assertFalse(final["spoken_reply"])
        self.assertTrue(final["decision_required"])
        barge = extreme.voice.barge_in("open Files")
        self.assertTrue(barge["interrupted"])
        self.assertFalse(barge["redirect"])
        self.assertFalse(barge["execute_now"])
        self.assertFalse(hasattr(extreme_module, "InstantCommands"))

    def test_skill_storage_is_bounded_and_not_replay(self):
        extreme = ExtremePhoenix()
        extreme.skills = SkillReplay(max_skills=1)
        taught = extreme.skills.teach(
            "open chrome", [{"action": "launch", "app": "chrome"}])
        self.assertTrue(taught["stored_only"])
        self.assertFalse(taught["deterministic_replay"])
        with self.assertRaises(ValueError):
            extreme.skills.teach("open chrome", [{"action": "launch"}])
        with self.assertRaises(RuntimeError):
            extreme.skills.teach("other", [{"action": "launch"}])
        replay = extreme.skills.replay("open chrome")
        self.assertFalse(replay["deterministic"])
        self.assertFalse(replay["executed"])
        replay["actions"][0]["app"] = "changed"
        self.assertEqual(
            extreme.skills.replay("open chrome")["actions"][0]["app"],
            "chrome")
        with self.assertRaises(ValueError):
            SkillReplay().teach("bad", [{"value": math.nan}])

    def test_verification_needs_supplied_facts(self):
        extreme = ExtremePhoenix()
        self.assertTrue(extreme.verifier.verify(
            {"frame_hash": "a"}, {"frame_hash": "b"})["passed"])
        missing = extreme.verifier.verify({}, {})
        self.assertFalse(missing["passed"])
        self.assertIsNone(missing["changed"])
        self.assertFalse(missing["independent"])
        expected = extreme.verifier.verify(
            {"frame_hash": "a"}, {"frame_hash": "a", "ready": True},
            {"ready": True})
        self.assertTrue(expected["passed"])
        self.assertFalse(extreme.verifier.verify(
            {}, {"ready": False}, {"ready": True})["passed"])

    def test_capability_report_claims_only_local_work(self):
        report = ExtremePhoenix().capability_report()
        self.assertTrue(report["hybrid_path_choice"])
        self.assertTrue(report["session_registry"])
        self.assertTrue(report["provenance_memory"])
        for key in ("speculative_parallel_branches", "undo_journal_rollback",
                    "multi_session_parallel", "full_duplex_voice",
                    "spoken_replies", "independent_verification",
                    "teach_skill_replay", "ghost_preview",
                    "confidence_heatmap", "risk_scored_actions",
                    "never_retake_pointer_without_resume",
                    "live_latency_hud", "adaptive_stream_routing",
                    "open_benchmark_traces", "windows_first",
                    "keyword_commands"):
            self.assertFalse(report[key], key)

    def test_duplicate_sessions_and_session_limit(self):
        extreme = ExtremePhoenix(max_sessions=2)
        first = extreme.start_session("one")
        self.assertEqual(first["state"], "registered")
        self.assertFalse(first["background"])
        with self.assertRaises(ValueError):
            extreme.start_session("one")
        extreme.start_session("two")
        with self.assertRaises(RuntimeError):
            extreme.start_session("three")
        listed = extreme.list_sessions()
        listed[0]["state"] = "changed"
        self.assertEqual(extreme.list_sessions()[0]["state"], "registered")
        self.assertTrue(extreme.end_session("one"))
        self.assertFalse(extreme.end_session("one"))
        extreme.start_session("three")

    def test_bounded_journal_memory_and_planner(self):
        extreme = ExtremePhoenix()
        extreme.journal = UndoJournal(max_entries=2)
        ids = [extreme.journal.record({"action": str(index)}, {})["id"]
               for index in range(4)]
        self.assertEqual(ids, [1, 2, 3, 4])
        self.assertEqual([entry["id"] for entry in extreme.journal.rollback_plan()],
                         [4, 3])
        self.assertTrue(extreme.journal.mark_rolled_back(4))
        self.assertEqual([entry["id"] for entry in extreme.journal.rollback_plan()],
                         [3])

        extreme.memory = ProvenanceMemory(max_items=2)
        self.assertFalse(extreme.memory.remember("fact", "user")["duplicate"])
        self.assertTrue(extreme.memory.remember("fact", "user")["duplicate"])
        extreme.memory.remember("second", "user")
        extreme.memory.remember("third", "user")
        self.assertEqual(len(extreme.memory.items), 2)

        branches = extreme.planner.branches("open", {"ranked_elements": [
            {"name": "Save", "score": 0.9},
            {"name": "Save", "score": 0.8},
            {"name": "Open"},
        ] + [{"name": "Item " + str(index)} for index in range(10)]})
        self.assertLessEqual(len(branches), 5)
        self.assertEqual(branches[0]["predicted_target"], "Save")
        self.assertFalse(branches[0]["executed"])
        self.assertIsNone(branches[1]["confidence"])

    def test_ghost_preview_plan_renders_nothing(self):
        preview = ExtremePhoenix().ghost_preview(
            {"name": "Save", "available_paths": ["dom"]})
        self.assertEqual(preview["route"]["path"], "dom")
        self.assertFalse(preview["ghost_cursor"])
        self.assertFalse(preview["preview_rendered"])
        self.assertIsNone(preview["click_after_preview_ms"])


class CompanionTests(unittest.TestCase):
    def test_companion_states_modes_and_bounded_trail(self):
        cursor = CompanionCursor(max_trail_points=3)
        self.assertEqual(cursor.mode, "dry_run")
        self.assertEqual(cursor.set_mode("background")["rules"]["pointer_moves"],
                         False)
        result = None
        for index in range(10):
            result = cursor.set_state(
                "working", {"x": index, "y": index, "name": "Continue"})
        self.assertTrue(result["design"]["trail"])
        self.assertTrue(result["black_and_white"])
        self.assertEqual(result["trail_points"], 3)
        self.assertFalse(result["rendered_by_this_module"])
        self.assertFalse(result["pointer_moved_by_this_module"])
        result["position"]["x"] = 999
        self.assertNotEqual(cursor.position["x"], 999)
        with self.assertRaises(ValueError):
            cursor.set_state("working", {"x": math.inf, "y": 0})

    def test_six_clocks(self):
        result = SixClocks().record(10, 5, 40, 3, 20, 12)
        self.assertEqual(result["total_ms"], 90)
        self.assertEqual(result["slowest"], "inference_ms")
        with self.assertRaises(ValueError):
            SixClocks().record(10, 5, math.nan, 3, 20, 12)
        with self.assertRaises(ValueError):
            SixClocks().record(10, 5, -1, 3, 20, 12)


if __name__ == "__main__":
    unittest.main()

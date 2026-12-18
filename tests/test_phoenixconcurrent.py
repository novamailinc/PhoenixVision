import asyncio
import json
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from phoenixconcurrent import (
    ActionProposal,
    ActionScheduler,
    BoundedEventQueue,
    ConcurrentController,
    ConcurrentRuntime,
    Event,
    PRIORITY_BACKGROUND,
    PRIORITY_CORRECTION,
    PRIORITY_USER,
    SafetyController,
    monotonic_ms,
)


def run(coro):
    return asyncio.run(coro)


async def wait_until(predicate, timeout=10.0):
    # Real time deadline, not iteration count. Small asyncio sleeps
    # can return almost immediately on Windows, so counting loop
    # iterations does not measure elapsed time there.
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.01)
    return predicate()


class QueueTests(unittest.TestCase):
    def test_latest_queue_discards_obsolete_and_retains_timing(self):
        async def scenario():
            queue = BoundedEventQueue("visual", 3, "latest")
            for sequence in range(20):
                await queue.put(Event("frame", {"phase": "transition"}, sequence=sequence))
            state = queue.state()
            self.assertEqual(state["depth"], 3)
            self.assertEqual(state["max_depth"], 3)
            self.assertEqual(state["discarded_stale"], 17)
            self.assertTrue(state["recent_discards"])
            latest = await queue.drain_latest()
            self.assertEqual(latest[0].sequence, 19)
            self.assertEqual(queue.qsize(), 0)

        run(scenario())

    def test_priority_queue_rejects_low_priority_when_full(self):
        async def scenario():
            queue = BoundedEventQueue("safety", 2, "priority")
            self.assertTrue(await queue.put(Event("a", priority=10)))
            self.assertTrue(await queue.put(Event("b", priority=20)))
            self.assertFalse(await queue.put(Event("c", priority=80)))
            self.assertTrue(await queue.put(Event("d", priority=0)))
            self.assertEqual(queue.qsize(), 2)
            self.assertEqual(queue.discarded, 2)

        run(scenario())

    def test_scheduler_priority_and_generation_cancel(self):
        async def scenario():
            scheduler = ActionScheduler(capacity=8)
            await scheduler.put(ActionProposal({"type": "scroll"}, generation=1, priority=PRIORITY_BACKGROUND, id="old"))
            await scheduler.put(ActionProposal({"type": "move"}, generation=2, priority=PRIORITY_USER, id="user"))
            await scheduler.put(ActionProposal({"type": "click"}, generation=2, priority=PRIORITY_CORRECTION, id="fix"))
            self.assertEqual((await scheduler.get()).id, "fix")
            removed = await scheduler.cancel_generation(2, include_current=True)
            self.assertEqual(removed, 2)
            self.assertEqual(scheduler.qsize(), 0)

        run(scenario())


class SafetyTests(unittest.TestCase):
    def test_frame_age_gate_and_required_label(self):
        safety = SafetyController(mode="drive", max_frame_age_ms=100)
        stale = ActionProposal(
            {"type": "click", "x": 1, "y": 2},
            generation=1,
            frame_captured_monotonic_ms=monotonic_ms() - 500,
        )
        decision = safety.check(stale, current_generation=1, final_instruction=True)
        self.assertEqual(decision["decision"], "reject")
        self.assertIn("frame too old", decision["reason"])
        missing = ActionProposal(
            {"type": "click_element", "name": "Save", "requires_label": "Save"},
            generation=1,
            frame_captured_monotonic_ms=monotonic_ms(),
        )
        decision = safety.check(missing, current_generation=1, final_instruction=True, latest_labels=["Cancel"])
        self.assertEqual(decision["decision"], "reject")

    def test_modes_and_early_risky_gate(self):
        proposal = ActionProposal({"type": "delete"}, generation=1)
        self.assertEqual(
            SafetyController("guide").check(proposal, current_generation=1, final_instruction=True)["decision"],
            "reject",
        )
        self.assertEqual(
            SafetyController("drive").check(proposal, current_generation=1, final_instruction=False)["decision"],
            "wait_final",
        )
        self.assertEqual(
            SafetyController("full_takeover").check(proposal, current_generation=1, final_instruction=False)["decision"],
            "allow",
        )
        early = ActionProposal({"type": "launch_app", "target": "Photoshop", "reversible": True}, generation=1)
        self.assertEqual(
            SafetyController("drive").check(early, current_generation=1, final_instruction=False)["decision"],
            "allow",
        )

    def test_self_asserted_safety_fields_do_not_bypass(self):
        safety = SafetyController(mode="drive", max_frame_age_ms=750)
        now = monotonic_ms()
        cases = [
            ActionProposal(
                {"type": "delete", "reversible": True, "risk": "low",
                 "confirm": "APPROVED"},
                generation=1, frame_captured_monotonic_ms=now),
            ActionProposal(
                {"type": "click", "x": 1, "y": 2, "reversible": True},
                generation=1, frame_captured_monotonic_ms=now),
            ActionProposal(
                {"type": "browser", "action": "submit",
                 "reversible": True},
                generation=1, frame_captured_monotonic_ms=now),
        ]
        for proposal in cases:
            decision = safety.check(
                proposal, current_generation=1, final_instruction=False)
            self.assertEqual(decision["decision"], "wait_final", decision)
        unknown = ActionProposal(
            {"type": "teleport", "reversible": True}, generation=1,
            frame_captured_monotonic_ms=now)
        self.assertEqual(safety.check(
            unknown, current_generation=1,
            final_instruction=True)["decision"], "reject")
        for generation in (0, 2):
            proposal = ActionProposal(
                {"type": "move", "x": 1, "y": 2}, generation=generation,
                frame_captured_monotonic_ms=now)
            self.assertEqual(safety.check(
                proposal, current_generation=1,
                final_instruction=True)["decision"], "reject")
        for captured in (None, now + 1000, float("nan")):
            proposal = ActionProposal(
                {"type": "click", "x": 1, "y": 2}, generation=1,
                frame_captured_monotonic_ms=captured)
            self.assertEqual(safety.check(
                proposal, current_generation=1,
                final_instruction=True)["decision"], "reject")
        named = ActionProposal(
            {"type": "click_element", "name": "Save"}, generation=1,
            frame_captured_monotonic_ms=now)
        self.assertEqual(safety.check(
            named, current_generation=1, final_instruction=True,
            latest_labels=["Cancel"])["decision"], "reject")


class RuntimeTests(unittest.TestCase):
    def test_concurrent_early_action_next_instruction_and_barge(self):
        async def scenario():
            executed = []
            labels = ["Desktop"]

            def executor(action):
                executed.append(action["type"])
                if action["type"] == "launch_app":
                    labels[:] = ["Photoshop", "Subject", "Remove Background"]
                    time.sleep(0.03)
                elif action["type"] == "hover":
                    time.sleep(0.25)
                    labels.append("Layers Panel")
                return {"ok": True}

            async def screen():
                sequence = 0
                while True:
                    sequence += 1
                    yield {"sequence": sequence, "labels": list(labels), "changed": True, "signature": str(sequence)}
                    await asyncio.sleep(0.005)

            def model(snapshot):
                time.sleep(0.04)
                return (snapshot.get("instruction") or {}).get("actions", [])

            runtime = ConcurrentRuntime(executor=executor, model=model, screen_source=screen, visual_capacity=3)
            await runtime.start()
            try:
                await runtime.submit_instruction(
                    "Open Photoshop and remove",
                    partial=True,
                    instruction_id="task",
                    actions=[{"action": {"type": "launch_app", "target": "Photoshop", "reversible": True}, "expected_labels": ["Photoshop"]}],
                )
                await wait_until(lambda: "launch_app" in executed)
                self.assertIn("launch_app", executed, str(runtime.state()) + str(list(runtime.event_log)[-20:]))
                await runtime.submit_instruction(
                    "Hover layers",
                    instruction_id="hover task",
                    actions=[{"action": {"type": "hover", "x": 1, "y": 2, "reversible": True}, "expected_labels": ["Layers Panel"]}],
                )
                await wait_until(lambda: runtime.action_busy)
                self.assertTrue(runtime.action_busy)
                result = await runtime.submit_instruction(
                    "Scroll now",
                    instruction_id="scroll task",
                    actions=[{"action": {"type": "scroll", "x": 1, "y": 2, "delta_y": 1, "reversible": True}}],
                )
                self.assertTrue(result["accepted_while_busy"])
                await wait_until(lambda: "scroll" in executed)
                self.assertIn("scroll", executed)
                await runtime.barge_in("changed mind")
                state = runtime.state()
                self.assertTrue(all(worker["running"] for worker in state["workers"].values()))
                self.assertLessEqual(state["queues"]["visual"]["max_depth"], 3)
                self.assertGreater(state["metrics"]["overlap_events"], 0)
                self.assertEqual(state["architecture"]["terminal_interaction"], False)
            finally:
                await runtime.stop()

        run(scenario())

    def test_slow_model_fast_capture_never_accumulates_stale_video(self):
        async def scenario():
            executed = []

            def model(snapshot):
                time.sleep(0.2)
                return (snapshot.get("instruction") or {}).get("actions", [])

            runtime = ConcurrentRuntime(
                executor=lambda action: executed.append(action) or {"ok": True},
                model=model,
                visual_capacity=4,
                model_capacity=4,
            )
            await runtime.start()
            try:
                await runtime.submit_instruction(
                    "Move",
                    instruction_id="move task",
                    actions=[{"action": {"type": "move", "x": 10, "y": 10, "reversible": True}}],
                )
                for sequence in range(300):
                    await runtime.feed_frame({"sequence": sequence, "labels": ["Desktop"], "signature": str(sequence), "changed": True})
                await asyncio.sleep(0.35)
                state = runtime.state()
                self.assertLessEqual(state["queues"]["visual"]["depth"], 4)
                self.assertLessEqual(state["queues"]["visual"]["max_depth"], 4)
                self.assertGreater(state["metrics"]["stale_frames_discarded"], 200)
                self.assertEqual(state["visual"]["latest"]["sequence"], 299)
                self.assertLess(state["visual"]["latest_age_ms"], 500)
            finally:
                await runtime.stop()

        run(scenario())

    def test_verification_failure_correction_and_followup(self):
        async def scenario():
            labels = ["Photoshop", "Subject", "Remove Background"]
            attempts = {"remove": 0}

            def executor(action):
                if action.get("name") == "Remove Background":
                    attempts["remove"] += 1
                    labels[:] = ["Photoshop", "Subject", "Wrong Tool"] if attempts["remove"] == 1 else ["Photoshop", "Transparent Layer"]
                elif action.get("name") == "Subject":
                    labels[:] = ["Photoshop", "Subject Selected", "Remove Background"]
                return {"ok": True}

            async def screen():
                sequence = 0
                while True:
                    sequence += 1
                    yield {"sequence": sequence, "labels": list(labels), "changed": True, "signature": "|".join(labels) + str(sequence)}
                    await asyncio.sleep(0.005)

            runtime = ConcurrentRuntime(executor=executor, screen_source=screen)
            await runtime.start()
            try:
                await runtime.submit_instruction(
                    "Remove background",
                    instruction_id="remove task",
                    actions=[
                        {
                            "action": {"type": "click_element", "name": "Remove Background", "requires_label": "Remove Background"},
                            "expected_labels": ["Transparent Layer"],
                            "verify_timeout_ms": 600,
                            "correction": {
                                "action": {"type": "click_element", "name": "Subject"},
                                "expected_labels": ["Subject Selected"],
                                "followup": {
                                    "action": {"type": "click_element", "name": "Remove Background", "requires_label": "Remove Background"},
                                    "expected_labels": ["Transparent Layer"],
                                },
                            },
                        }
                    ],
                )
                await wait_until(lambda: "Transparent Layer" in labels, timeout=15.0)
                self.assertIn("Transparent Layer", labels, str(runtime.state()) + str(list(runtime.event_log)[-20:]))
                self.assertEqual(attempts["remove"], 2)
                await wait_until(lambda: runtime.observer.verified >= 2)
                state = runtime.state()
                self.assertGreaterEqual(state["observer"]["failed"], 1)
                self.assertGreaterEqual(state["observer"]["corrections"], 1)
                self.assertGreaterEqual(state["observer"]["verified"], 2)
            finally:
                await runtime.stop()

        run(scenario())

    def test_executor_failure_queues_correction(self):
        async def scenario():
            calls = []

            def executor(action):
                calls.append(action["type"])
                if action["type"] == "click":
                    raise RuntimeError("missed")
                return {"ok": True}

            runtime = ConcurrentRuntime(executor=executor)
            await runtime.start()
            try:
                await runtime.feed_frame({"labels": ["Desktop"], "changed": True})
                await runtime.submit_instruction(
                    "Click then move",
                    instruction_id="failure task",
                    actions=[
                        {
                            "action": {"type": "click", "x": 1, "y": 2},
                            "correction": {"action": {"type": "move", "x": 3, "y": 4, "reversible": True}},
                        }
                    ],
                )
                await wait_until(lambda: "move" in calls)
                self.assertEqual(calls[:2], ["click", "move"])
                self.assertEqual(runtime.state()["metrics"]["actions_failed"], 1)
            finally:
                await runtime.stop()

        run(scenario())

    def test_controller_thread_and_persistence(self):
        import tempfile

        with tempfile.TemporaryDirectory() as folder:
            state_path = Path(folder) / "concurrent_state.json"
            executed = []
            runtime = ConcurrentRuntime(
                executor=lambda action: executed.append(action) or {"ok": True},
                state_path=state_path,
            )
            controller = ConcurrentController(runtime)
            try:
                state = controller.start()
                self.assertTrue(state["running"])
                controller.feed_frame({"labels": ["Desktop"], "changed": True})
                result = controller.submit_instruction(
                    "Move",
                    instruction_id="controller task",
                    actions=[{"action": {"type": "move", "x": 5, "y": 6, "reversible": True}}],
                )
                self.assertTrue(result["ok"])
                deadline = time.time() + 3
                while not executed and time.time() < deadline:
                    time.sleep(0.01)
                self.assertTrue(executed)
                self.assertTrue(state_path.exists())
                saved = json.loads(state_path.read_text())
                self.assertEqual(saved["version"], "5.0.11")
            finally:
                controller.stop()

    def test_keyword_planning_removed_and_final_not_self_asserted(self):
        async def scenario():
            executed = []
            runtime = ConcurrentRuntime(
                executor=lambda action: executed.append(action) or {"ok": True})
            await runtime.start()
            try:
                await runtime.feed_frame(
                    {"sequence": 1, "labels": ["Save", "Photoshop"]})
                await runtime.submit_instruction(
                    "Open Photoshop in the browser and click Save",
                    instruction_id="words only")
                await asyncio.sleep(0.2)
                self.assertEqual(executed, [])
                await runtime.propose_action(
                    {"type": "delete", "reversible": True,
                     "confirm": "APPROVED"},
                    instruction_id="not final", final=True)
                await asyncio.sleep(0.2)
                self.assertEqual(executed, [])
                self.assertGreaterEqual(runtime.safety.waiting_final, 1)
            finally:
                await runtime.stop()

        run(scenario())

    def test_stale_coordinates_repropose_on_fresh_sight(self):
        async def scenario():
            executed = []
            runtime = ConcurrentRuntime(
                executor=lambda action: executed.append(action) or {"ok": True},
                max_frame_age_ms=100)
            await runtime.start()
            try:
                await runtime.feed_frame({
                    "sequence": 1, "labels": ["Continue"],
                    "captured_monotonic_ms": monotonic_ms() - 1000})
                await runtime.submit_instruction(
                    "Click Continue", instruction_id="click task",
                    actions=[{"action": {"type": "click", "x": 10, "y": 20}}])
                await asyncio.sleep(0.2)
                self.assertEqual(executed, [])
                await runtime.feed_frame(
                    {"sequence": 2, "labels": ["Continue"]})
                self.assertTrue(await wait_until(lambda: bool(executed)))
                self.assertEqual(executed[0]["type"], "click")
            finally:
                await runtime.stop()

        run(scenario())


class BridgeIntegrationTests(unittest.TestCase):
    def test_bridge_concurrent_http_flow(self):
        import threading
        import urllib.request
        from http.server import ThreadingHTTPServer
        import phoenixvision

        from mock_backend import MockBackend
        state = phoenixvision.BridgeState(backend=MockBackend(), token="<redacted>")
        server = ThreadingHTTPServer(("127.0.0.1", 0), phoenixvision.make_handler(state))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = "http://127.0.0.1:%d" % server.server_address[1]

        def call(method, path, payload=None):
            data = json.dumps(payload).encode() if payload is not None else None
            request = urllib.request.Request(
                base + path,
                data=data,
                method=method,
                headers={"Authorization": "Bearer <redacted>", "Content-Type": "application/json"},
            )
            with urllib.request.urlopen(request, timeout=10) as response:
                return json.loads(response.read())

        try:
            call("POST", "/arm", {"minutes": 5, "reason": "test", "scope": "full", "full_takeover": True})
            state.frame(max_width=640)
            started = call("POST", "/concurrent/start", {"mode": "guide"})
            self.assertEqual(
                started["concurrent_runtime"]["safety"]["mode"], "full_takeover")
            self.assertTrue(started["concurrent_runtime"]["running"])
            result = call(
                "POST",
                "/concurrent/instruction",
                {
                    "text": "Move to Continue",
                    "partial": False,
                    "instruction_id": "bridge task",
                    "actions": [{"action": {"type": "move", "x": 640, "y": 360, "reversible": True}}],
                },
            )
            self.assertTrue(result["ok"])
            deadline = time.time() + 5
            while time.time() < deadline:
                current = call("GET", "/concurrent_state")["concurrent_runtime"]
                if current["metrics"]["actions_executed"] >= 1:
                    break
                time.sleep(0.05)
            self.assertGreaterEqual(current["metrics"]["actions_executed"], 1)
            self.assertTrue(all(worker["running"] for worker in current["workers"].values()))
            interrupted = call("POST", "/concurrent/interrupt", {"reason": "test", "barge_in": True})
            self.assertTrue(interrupted["barge_in"])
            stopped = call("POST", "/concurrent/stop", {})
            self.assertFalse(stopped["concurrent_runtime"]["running"])
        finally:
            if state.concurrent_controller is not None:
                try:
                    state.concurrent_controller.stop()
                except Exception:
                    pass
            state.stop_frame_pump()
            server.shutdown()
            server.server_close()

    def test_bridge_exposes_concurrent_endpoints_and_state(self):
        import phoenixvision

        source = Path(phoenixvision.__file__).read_text()
        for path in (
            "/concurrent_state",
            "/concurrent/start",
            "/concurrent/stop",
            "/concurrent/instruction",
            "/concurrent/action",
            "/concurrent/interrupt",
        ):
            self.assertIn(path, source)
        self.assertEqual(phoenixvision.VERSION, "5.0.11")
        self.assertTrue(hasattr(phoenixvision.BridgeState, "concurrent_instruction"))
        self.assertTrue(hasattr(phoenixvision.Client, "concurrent_instruction"))


if __name__ == "__main__":
    unittest.main()

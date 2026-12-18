import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import phoenixcontroller as pc


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name) / "controller.json"
        self.labels = []
        self.executed = []

        def execute(action):
            self.executed.append(action.name)
            if action.payload.get("label"):
                self.labels.append(action.payload["label"])
            return {"ok": True}

        self.controller = pc.PersistentController(self.state, executor=execute, observer=lambda: list(self.labels))

    def tearDown(self):
        self.tmp.cleanup()

    def test_priority_order(self):
        self.controller.arm(mode="drive")
        self.controller.note_frame()
        self.controller.schedule("Background tidy", "observe", priority="background")
        self.controller.schedule("User click", "click", priority="user", payload={"x": 10, "y": 20})
        self.controller.schedule("Correction click", "click", priority="correction")
        results = self.controller.drain()
        self.assertEqual([item["action"] for item in results], ["Correction click", "User click", "Background tidy"])
        self.assertEqual(self.executed, ["Correction click", "User click", "Background tidy"])

    def test_interrupt_drops_queue_and_voice_stop(self):
        self.controller.arm(mode="drive")
        self.controller.schedule("Queued click", "click")
        result = self.controller.instruction("stop")
        self.assertEqual(result["dropped"], 1)
        self.assertEqual(self.controller.health()["queue_depth"], 0)

    def test_barge_in_generation(self):
        self.controller.arm(mode="drive")
        self.controller.schedule("Old click", "click")
        self.controller.interrupt("Direction changed")
        self.controller.schedule("New click", "click")
        results = self.controller.drain()
        self.assertEqual([item["action"] for item in results], ["New click"])

    def test_verification_and_correction(self):
        self.controller.arm(mode="drive")
        self.controller.note_frame()
        self.controller.schedule("Remove background", "click", payload={"label": "Transparent Layer"}, expect="Transparent Layer")
        result = self.controller.run_next(frame_age_ms=40)
        self.assertTrue(result["verified"])
        self.controller.schedule("Wrong tool", "click", expect="Missing Label")
        failed = self.controller.run_next(frame_age_ms=40)
        self.assertFalse(failed["verified"])
        self.assertEqual(failed["correction_queued"], "Wrong tool")

    def test_stale_frame_refused(self):
        self.controller.arm(mode="drive")
        self.controller.schedule("Precise click", "click")
        result = self.controller.run_next(frame_age_ms=2000)
        self.assertEqual(result["refused"], "stale_frame")
        self.assertEqual(self.executed, [])

    def test_guide_and_disarmed_hold(self):
        self.controller.schedule("Held click", "click")
        self.assertEqual(self.controller.run_next()["held_by_mode"], "guide")
        self.controller.mode = "drive"
        self.controller.schedule("Refused click", "click")
        self.assertEqual(self.controller.run_next()["refused"], "disarmed")

    def test_persistence_disarms_on_restart(self):
        self.controller.arm(scope="full", full_takeover=True, mode="drive")
        self.controller.instruction("Open Photoshop")
        self.controller.heartbeat("visual stream", "live")
        restored = pc.PersistentController(self.state)
        self.assertTrue(restored.recovered)
        self.assertFalse(restored.armed)
        self.assertFalse(restored.full_takeover)
        self.assertEqual(restored.last_instruction, "Open Photoshop")
        self.assertIn("disarmed", restored.recovery_note)

    def test_corrupt_state_recovers_clean(self):
        self.state.write_text("not json", encoding="utf-8")
        restored = pc.PersistentController(self.state)
        self.assertTrue(restored.recovered)
        self.assertFalse(restored.armed)

    def test_cursor_tray_metrics(self):
        self.controller.arm(mode="drive")
        self.controller.note_frame()
        self.controller.schedule("Move and click", "click", payload={"x": 44, "y": 55})
        self.controller.run_next(frame_age_ms=25)
        tray = self.controller.tray_payload()
        self.assertEqual(tray["state"], "armed")
        self.assertEqual(tray["cursor"]["state"], "done")
        self.assertIn("Emergency stop", tray["menu"])
        metrics = self.controller.metrics.snapshot()
        self.assertEqual(metrics["action_latency"]["count"], 1)
        self.assertEqual(metrics["frame_age"]["maximum_ms"], 25.0)

    def test_update_check_requires_consent(self):
        result = pc.check_for_update(fetcher=lambda url: {"version": "9.9.0", "download_url": "https://example.com/app.zip"})
        self.assertTrue(result["update_available"])
        self.assertTrue(result["install_requires_consent"])
        same = pc.check_for_update(fetcher=lambda url: {"version": pc.VERSION})
        self.assertFalse(same["update_available"])
        failed = pc.check_for_update(fetcher=lambda url: (_ for _ in ()).throw(OSError("offline")))
        self.assertFalse(failed["ok"])

    def test_relay_health(self):
        result = pc.relay_health(fetcher=lambda url: {"ok": True})
        self.assertTrue(result["ok"])
        failed = pc.relay_health(fetcher=lambda url: (_ for _ in ()).throw(OSError("down")))
        self.assertFalse(failed["ok"])

    def test_version(self):
        self.assertEqual(pc.VERSION, "5.0.11")

    def test_bounded_queue_and_idempotent_schedule(self):
        controller = pc.PersistentController(
            Path(self.tmp.name) / "bounded.json",
            executor=lambda action: {"ok": True}, queue_capacity=3)
        controller.arm(mode="drive")
        controller.note_frame()
        first = controller.schedule(
            "First", "click", priority="background",
            payload={"x": 1, "y": 1, "idempotency_key": "same"})
        duplicate = controller.schedule(
            "First again", "click", priority="background",
            payload={"x": 1, "y": 1, "idempotency_key": "same"})
        self.assertIs(duplicate, first)
        controller.schedule("Second", "click", priority="background")
        controller.schedule("Third", "click", priority="background")
        dropped = controller.schedule(
            "Fourth", "click", priority="background")
        self.assertFalse(dropped.accepted)
        self.assertEqual(controller.health()["queue_depth"], 3)
        urgent = controller.schedule("Stop work", "observe", priority="stop")
        self.assertTrue(urgent.accepted)
        self.assertEqual(controller.health()["queue_depth"], 3)
        self.assertEqual(
            controller.metrics.snapshot()["counters"]
            ["actions_dropped_queue_full"], 1)

    def test_measured_frame_age_cannot_be_lowered(self):
        self.controller.arm(mode="drive")
        self.controller.note_frame(
            captured_monotonic_ms=pc._monotonic_ms() - 1000)
        self.controller.schedule("Old click", "click", payload={"x": 1, "y": 2})
        result = self.controller.run_next(frame_age_ms=1)
        self.assertEqual(result["refused"], "stale_frame")
        self.assertGreater(result["frame_age_ms"], 750)
        self.assertEqual(self.executed, [])
        self.controller.schedule("Unknown click", "click")
        result = self.controller.run_next(frame_age_ms=0)
        self.assertEqual(result["refused"], "stale_frame")

    def test_guide_holds_all_actions_and_persists_held_state(self):
        for kind in ("point", "observe", "click", "type"):
            self.controller.schedule("Held " + kind, kind)
        result = self.controller.run_next()
        self.assertTrue(result["held"])
        self.assertEqual(result["held_depth"], 4)
        health = self.controller.health()
        self.assertEqual(health["held_depth"], 4)
        self.assertIsNotNone(health["held_action"])
        restored = pc.PersistentController(self.state)
        self.assertFalse(restored.armed)
        self.assertEqual(restored.health()["queue_depth"], 4)
        self.assertEqual(restored.health()["held_depth"], 4)
        self.assertEqual(self.executed, [])

    def test_correction_is_idempotent(self):
        self.controller.arm(mode="drive")
        self.controller.note_frame()
        self.controller.schedule(
            "Wrong tool", "click", expect="Missing Label")
        failed = self.controller.run_next()
        self.assertEqual(failed["correction_queued"], "Wrong tool")
        correction = self.controller.run_next()
        self.assertFalse(correction["verified"])
        self.assertIsNone(correction["correction_queued"])
        self.assertEqual(self.controller.health()["queue_depth"], 0)
        self.assertEqual(self.controller.drain(), [])
        self.assertEqual(self.executed, ["Wrong tool", "Wrong tool"])

    def test_supplied_frame_age_cannot_create_sight(self):
        self.controller.arm(mode="drive")
        self.controller.schedule("Claimed fresh click", "click")
        result = self.controller.run_next(frame_age_ms=1)
        self.assertEqual(result["refused"], "stale_frame")
        self.assertEqual(self.executed, [])

    def test_executed_idempotency_record_survives_restart(self):
        self.controller.arm(mode="drive")
        self.controller.note_frame()
        self.controller.schedule(
            "Pay once", "click",
            payload={"x": 1, "y": 1, "idempotency_key": "command one"})
        first = self.controller.run_next()
        self.assertTrue(first["ok"])
        duplicate = self.controller.schedule(
            "Pay once again", "click",
            payload={"x": 1, "y": 1, "idempotency_key": "command one"})
        self.assertTrue(duplicate.duplicate)
        self.assertEqual(
            duplicate.duplicate_record["status"], "executed")
        restored = pc.PersistentController(
            self.state,
            executor=lambda action: self.executed.append("again"))
        restored.arm(mode="drive")
        restored.note_frame()
        replay = restored.schedule(
            "Pay once after restart", "click",
            payload={"x": 1, "y": 1, "idempotency_key": "command one"})
        self.assertTrue(replay.duplicate)
        self.assertEqual(restored.drain(), [])
        self.assertEqual(self.executed, ["Pay once"])

    def test_arm_scope_cannot_bypass_guide(self):
        health = self.controller.arm(scope="view", mode="drive")
        self.assertEqual(health["mode"], "guide")
        self.controller.schedule("Point", "point")
        self.assertTrue(self.controller.run_next()["held"])
        with self.assertRaises(ValueError):
            self.controller.arm(scope="control", full_takeover=True)


class BridgeControllerIntegrationTests(unittest.TestCase):
    def setUp(self):
        import json
        import threading
        import urllib.error
        import urllib.request
        from http.server import ThreadingHTTPServer
        import phoenixvision

        self.json = json
        self.urllib_error = urllib.error
        self.urllib_request = urllib.request
        self.phoenixvision = phoenixvision
        self.tmp = tempfile.TemporaryDirectory()
        audit = Path(self.tmp.name) / "audit.jsonl"
        from mock_backend import MockBackend
        self.state = phoenixvision.BridgeState(backend=MockBackend(), token="testtoken", audit_path=audit)
        self.state.settings["max_frame_age_ms"] = 5000
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), phoenixvision.make_handler(self.state))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def call(self, method, path, payload=None):
        data = self.json.dumps(payload).encode() if payload is not None else None
        request = self.urllib_request.Request(
            self.base + path,
            data=data,
            method=method,
            headers={"Authorization": "Bearer testtoken", "Content-Type": "application/json"},
        )
        try:
            with self.urllib_request.urlopen(request, timeout=10) as response:
                return response.status, self.json.loads(response.read())
        except self.urllib_error.HTTPError as exc:
            return exc.code, self.json.loads(exc.read())

    def test_controller_http_flow_and_tray(self):
        status, health = self.call("GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(health["version"], "5.0.11")
        status, refused = self.call("POST", "/controller/action", {"name": "Click", "kind": "click", "payload": {"x": 10, "y": 10}})
        self.assertEqual(status, 403)
        status, armed = self.call("POST", "/arm", {"minutes": 5, "reason": "test", "scope": "full", "full_takeover": True})
        self.assertEqual(status, 200)
        self.assertTrue(armed["published_controller"]["health"]["armed"])
        self.assertEqual(armed["version"], "5.0.11")
        status, heard = self.call("POST", "/controller/instruction", {"text": "Move to Continue and click it"})
        self.assertEqual(status, 200)
        self.assertTrue(heard["ok"])
        self.state.frame(max_width=640)
        status, acted = self.call(
            "POST",
            "/controller/action",
            {"name": "Click Continue", "kind": "click", "payload": {"x": 220, "y": 288}, "expect": "Continue", "frame_age_ms": 30},
        )
        self.assertEqual(status, 200)
        self.assertTrue(acted["ok"], acted)
        self.assertTrue(acted["results"][0]["verified"])
        self.state.frame(max_width=640)
        status, typed = self.call(
            "POST",
            "/controller/action",
            {"name": "Type greeting", "kind": "type", "payload": {"text": "hello"}, "frame_age_ms": 30},
        )
        self.assertTrue(typed["ok"], typed)
        self.assertEqual(self.state.backend.typed, "hello")
        import time as _time
        # Clearly beyond the 5000 millisecond test limit. An exact
        # boundary stamp can read as exactly 5000 on a coarse
        # Windows monotonic clock and correctly pass the gate.
        old_stamp = _time.monotonic() * 1000.0 - 6000
        self.state.latest_frame_captured_monotonic_ms = old_stamp
        self.state.published_controller.latest_frame_captured_monotonic_ms = old_stamp
        status, stale = self.call(
            "POST",
            "/controller/action",
            {"name": "Stale click", "kind": "click", "payload": {"x": 220, "y": 288}, "frame_age_ms": 1},
        )
        self.assertEqual(status, 200)
        self.assertFalse(stale["ok"])
        self.assertEqual(stale["results"][0]["refused"], "stale_frame")
        status, bad = self.call("POST", "/controller/action", {"name": "Bad", "kind": "terminal", "payload": {}})
        self.assertEqual(status, 400)
        status, tray = self.call("GET", "/controller/tray")
        self.assertEqual(status, 200)
        self.assertEqual(tray["tray"]["state"], "armed")
        self.assertIn("Check for updates", tray["tray"]["menu"])
        self.assertIn("Emergency stop", tray["tray"]["menu"])
        status, update = self.call("POST", "/controller/update_check", {"manifest": {"version": "4.4.0"}})
        self.assertEqual(status, 200)
        self.assertFalse(update["update_available"])
        self.assertTrue(update["install_requires_consent"])
        status, relay = self.call("POST", "/controller/relay_health", {"detail": {"ok": True}})
        self.assertTrue(relay["ok"])
        status, stopped = self.call("POST", "/controller/interrupt", {"reason": "Emergency stop", "disarm": True})
        self.assertEqual(status, 200)
        self.assertFalse(stopped["armed"])
        status, current = self.call("GET", "/controller_state")
        self.assertFalse(current["published_controller"]["health"]["armed"])
        self.assertTrue((Path(self.tmp.name) / "controller_state.json").exists())

    def test_direct_action_stale_guide_and_duplicate_gates(self):
        # Startup default is full takeover. Choosing guide locally
        # turns that default off, and arming control alone must
        # not turn guide into drive on any path.
        self.state.update_settings({"audio_mode": "guide"})
        status, armed = self.call(
            "POST", "/arm",
            {"minutes": 5, "reason": "test", "scope": "control"})
        self.assertEqual(status, 200)
        self.assertEqual(armed["effective_mode"], "guide")
        self.state.frame(max_width=640)
        status, held = self.call(
            "POST", "/action",
            {"type": "click", "x": 10, "y": 10, "frame_age_ms": 1})
        self.assertEqual(status, 403)
        self.assertIn("guide mode never executes", held["error"])
        # Local mode change to drive. Caller claimed age is ignored.
        # Stale measured sight triggers fresh capture before action,
        # so a slow capture cadence cannot refuse every command.
        self.state.update_settings({"audio_mode": "drive"})
        import time as _time
        self.state.latest_frame_captured_monotonic_ms = (
            _time.monotonic() * 1000.0 - 6000)
        status, recovered = self.call(
            "POST", "/action",
            {"type": "click", "x": 10, "y": 10, "frame_age_ms": 1})
        self.assertEqual(status, 200, recovered)
        self.assertLess(
            self.state.measured_frame_age_ms(),
            self.state.effective_frame_age_limit_ms())
        # Frozen capture still refuses after the bounded wait.
        self.state.latest_frame_captured_monotonic_ms = (
            _time.monotonic() * 1000.0 - 6000)
        original_screenshot = self.state.backend.screenshot_rgba

        def frozen_capture():
            raise RuntimeError("capture frozen")

        self.state.backend.screenshot_rgba = frozen_capture
        try:
            status, stale = self.call(
                "POST", "/action",
                {"type": "click", "x": 10, "y": 10, "frame_age_ms": 1})
        finally:
            self.state.backend.screenshot_rgba = original_screenshot
        self.assertEqual(status, 403)
        self.assertIn("stale frame refused", stale["error"])
        # Fresh measured sight executes once. The same command id
        # returns the executed record and never clicks twice.
        self.state.frame(max_width=640)
        command = {"type": "click", "x": 10, "y": 10,
                   "command_id": "direct command one"}
        status, first = self.call("POST", "/action", command)
        self.assertEqual(status, 200, first)
        self.assertFalse(first["duplicate"])
        clicks = len([item for item in self.state.backend.actions if item.get("type") == "click"])
        status, replay = self.call("POST", "/action", command)
        self.assertEqual(status, 200, replay)
        self.assertTrue(replay["duplicate"])
        self.assertEqual(
            replay["executed_record"]["status"], "executed")
        self.assertEqual(len([item for item in self.state.backend.actions if item.get("type") == "click"]), clicks)
        status, mismatch = self.call(
            "POST", "/action",
            {"type": "click", "x": 20, "y": 20,
             "command_id": "direct command one"})
        self.assertEqual(status, 400)
        self.assertIn("different command", mismatch["error"])

    def test_voice_stop_disarms_bridge_and_controller(self):
        self.call("POST", "/arm", {"minutes": 5, "reason": "test", "scope": "full", "full_takeover": True})
        status, result = self.call("POST", "/controller/instruction", {"text": "stop"})
        self.assertEqual(status, 200)
        self.assertFalse(self.state.refresh_armed())
        self.assertFalse(result["published_controller"]["health"]["armed"])

    def test_interrupt_during_execution_is_immediate(self):
        import threading
        import time

        started = threading.Event()
        release = threading.Event()

        def slow(action):
            started.set()
            release.wait(timeout=5)
            return {"ok": True}

        controller = pc.PersistentController(Path(self.tmp.name) / "slow.json", executor=slow)
        controller.arm(mode="drive")
        controller.note_frame()
        controller.schedule("Slow click", "click")
        outcome = {}
        worker = threading.Thread(target=lambda: outcome.update(controller.run_next()))
        worker.start()
        self.assertTrue(started.wait(timeout=5))
        began = time.perf_counter()
        interrupted = controller.interrupt("Barge in")
        elapsed_ms = (time.perf_counter() - began) * 1000.0
        self.assertTrue(interrupted["ok"])
        self.assertLess(elapsed_ms, 500)
        release.set()
        worker.join(timeout=5)
        self.assertTrue(outcome["interrupted"])
        self.assertFalse(outcome["ok"])


if __name__ == "__main__":
    unittest.main()


class ShippedBackendTests(unittest.TestCase):
    def test_shipped_backend_has_no_mock_or_demo_choice(self):
        import phoenixvision
        self.assertFalse(hasattr(phoenixvision, "MockBackend"))
        source = Path(phoenixvision.__file__).read_text()
        self.assertNotIn("class MockBackend", source)
        self.assertNotIn('"mock"', source.split("def choose_backend")[1].split("def serve")[0].replace("No mock or demo backend exists", ""))
        with self.assertRaises(ValueError):
            phoenixvision.choose_backend("mock")
        with self.assertRaises(ValueError):
            phoenixvision.choose_backend("demo")

    def test_auto_backend_is_real_or_refuses_plainly(self):
        import os
        import phoenixvision
        if os.name == "nt":
            self.skipTest("real Windows desktop present")
        try:
            backend = phoenixvision.choose_backend("auto")
        except RuntimeError as caught:
            self.assertIn("Nothing was simulated", str(caught))
        else:
            # Linux X11 desktop present: real backend, never simulated.
            from phoenixx11 import X11Backend
            self.assertIsInstance(
                backend, (phoenixvision.PyAutoGuiBackend, X11Backend))
            info = backend.screen_info()
            self.assertGreater(info.width, 0)

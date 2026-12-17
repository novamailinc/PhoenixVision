"""Direct transport, tile damage, fast downscale, settle tests."""

import os
import sys
import time
import unittest

ENGINE = os.path.join(os.path.dirname(__file__), "..", "engine")
sys.path.insert(0, os.path.abspath(ENGINE))

from phoenixagent import AgentSession, wait_for_settle  # noqa: E402
from phoenixstream import VisualStreamEngine, resize_rgba  # noqa: E402
from phoenixtransport import (  # noqa: E402
    DirectTransportClient, DirectTransportServer, TransportError,
    encode_frame, decode_frame, HEADER_SIZE, _apply_send_timeout)


def solid(width, height, rgb=(40, 80, 120)):
    return bytes([rgb[0], rgb[1], rgb[2], 255]) * (width * height)


class TransportTest(unittest.TestCase):
    def setUp(self):
        self.actions = []

        def executor(action):
            self.actions.append(action)
            return {"ok": True}

        def verifier(action, result):
            return {"verified": True}

        self.session = AgentSession(executor, verifier,
                                    auth_token="test-token")
        self.server = DirectTransportServer(self.session, port=0)
        self.server.start()
        self.client = DirectTransportClient(
            port=self.server.port, auth_token="test-token")

    def tearDown(self):
        self.client.close()
        self.server.stop()

    def test_binary_frame_round_trip_no_base64(self):
        import socket
        left, right = socket.socketpair()
        image = b"\xff\xd8fakejpegbytes"
        left.sendall(encode_frame("screen_observation", 7, 0,
                                  {"sequence": 7}, image))
        frame = decode_frame(right)
        self.assertEqual(frame["payload"], image)
        self.assertEqual(frame["header"]["sequence"], 7)
        self.assertLess(frame["wire_bytes"], HEADER_SIZE + 64 + len(image))
        left.close(); right.close()

    def test_session_action_ack_verification_interrupt(self):
        welcome = self.client.connect()
        self.assertFalse(welcome.get("error"))
        result = self.client.submit_action(
            {"type": "click", "x": 10, "y": 20}, task_id="t1")
        self.assertIsNotNone(result["ack"])
        payload = result["result"]["payload"]
        self.assertTrue(payload["verification"]["verified"])
        self.assertEqual(self.actions[0]["type"], "click")
        self.client.interrupt("change direction", supersede=True,
                              new_task_id="t2")
        time.sleep(0.05)
        stale = self.client.submit_action(
            {"type": "click", "x": 1, "y": 1}, task_id="t1")
        # Client generation resynced from server acks, so the new
        # action belongs to the current generation and executes.
        self.assertIn("result", stale)
        self.assertGreaterEqual(self.server.state()["metrics"]
                                ["interrupts_received"], 1)

    def test_screen_push_latest_and_ping(self):
        self.client.connect()
        engine = VisualStreamEngine()
        packet = engine.ingest(0, 0, 640, 360, solid(640, 360),
                               context_width=320, force=True)
        self.server.push_screen(packet.metadata(), packet.data)
        frame = self.client.wait_screen(after_sequence=0, timeout=3)
        self.assertIsNotNone(frame)
        self.assertEqual(frame["payload"][:2], b"\xff\xd8")
        self.assertLess(frame["frame_age_ms"], 1000)
        rtt = self.client.ping()
        self.assertLess(rtt, 100)

    def test_batch_typing_and_key_actions(self):
        self.client.connect()
        results = self.client.submit_actions([
            {"type": "type_text", "text": "hello"},
            {"type": "press_key", "keys": "enter"},
            {"type": "type", "text": "alias"},
            {"type": "key", "keys": "tab"},
        ], task_id="batch")
        self.assertEqual(len(results), 4)
        for result in results:
            payload = result["result"]["payload"]
            self.assertTrue(payload["verification"]["verified"])
        self.assertEqual([a["type"] for a in self.actions],
                         ["type_text", "press_key", "type_text",
                          "press_key"])

    def test_wrong_token_refused(self):
        bad = DirectTransportClient(port=self.server.port,
                                    auth_token="wrong")
        try:
            welcome = bad.connect(timeout=2)
            self.assertTrue(welcome.get("error"))
        finally:
            bad.close()

    def test_no_screen_ping_or_resync_before_auth(self):
        import socket
        raw = socket.create_connection(("127.0.0.1", self.server.port),
                                       timeout=2)
        try:
            self.assertFalse(self.server.push_screen(
                {"sequence": 99}, b"jpeg"))
            self.assertFalse(self.server.push_audio(
                {"sequence": 99}, b"pcm"))
            raw.sendall(encode_frame("ping", 1, 0, {"sent_ns": 1}))
            raw.sendall(encode_frame("resync_request", 2, 0, {
                "schema": "phoenix.agent/1", "type": "resync_request",
                "session_id": "", "sequence": 2, "task_id": "",
                "generation": 0, "payload": {"reason": "attacker"}}))
            raw.settimeout(0.25)
            with self.assertRaises(socket.timeout):
                raw.recv(4096)
            state = self.server.state()
            self.assertFalse(state["authenticated"])
            self.assertGreaterEqual(
                state["metrics"]["preauth_screen_dropped"], 1)
            self.assertGreaterEqual(
                state["metrics"]["unauthenticated_frames_dropped"], 2)
        finally:
            raw.close()
        self.client.connect()
        self.assertTrue(self.server.push_screen(
            {"sequence": 100}, b"jpeg"))
        self.assertIsNotNone(self.client.wait_screen(0, timeout=2))

    def test_replacement_requires_resume_and_clears_queues(self):
        self.client.connect()
        attacker = DirectTransportClient(
            port=self.server.port, auth_token="test-token")
        try:
            welcome = attacker.connect(timeout=2)
            self.assertTrue(welcome.get("error"))
        finally:
            attacker.close()
        self.assertLess(self.client.ping(), 100)
        with self.server._control_condition:
            self.server._control_queue.append(
                ("verification_result", b"stale", self.server._conn))
        with self.server._screen_queue.condition:
            self.server._screen_queue.items.append(([b"stale"], True))
        with self.server._action_condition:
            self.server._action_queue.append((self.server._conn, {}))
        replacement = DirectTransportClient(
            port=self.server.port, auth_token="test-token",
            resume_session_id=self.client.session_id)
        try:
            welcome = replacement.connect(timeout=2)
            self.assertTrue(welcome.get("resumed"))
            state = self.server.state()
            self.assertEqual(state["control_queue_depth"], 0)
            self.assertEqual(state["action_queue_depth"], 0)
            self.assertEqual(len(self.server._screen_queue.items), 0)
            self.assertEqual(state["metrics"]["replacements"], 1)
            self.assertLess(replacement.ping(), 100)
        finally:
            replacement.close()

    def test_interrupt_outside_executor_and_waiter_cleanup(self):
        import threading
        started = threading.Event()
        release = threading.Event()
        calls = []

        def executor(action):
            calls.append(action["type"])
            if len(calls) == 1:
                started.set()
                release.wait(timeout=5)
            return {"ok": True}

        session = AgentSession(executor, lambda a, r: {"verified": True},
                               auth_token="test-token")
        server = DirectTransportServer(session, port=0, action_capacity=1)
        server.start()
        client = DirectTransportClient(port=server.port,
                                       auth_token="test-token")
        outcomes = {}
        try:
            client.connect()
            first = threading.Thread(
                target=lambda: outcomes.__setitem__(
                    "first", client.submit_action(
                        {"type": "click", "x": 1, "y": 1},
                        action_id="first", timeout=5)))
            first.start()
            self.assertTrue(started.wait(timeout=2))
            second = threading.Thread(
                target=lambda: outcomes.__setitem__(
                    "second", client.submit_action(
                        {"type": "click", "x": 2, "y": 2},
                        action_id="second", timeout=5)))
            second.start()
            time.sleep(0.1)
            overflow = client.submit_action(
                {"type": "click", "x": 3, "y": 3},
                action_id="overflow", timeout=2)
            self.assertEqual(
                overflow["result"]["payload"]["code"], "backpressure")
            began = time.perf_counter()
            client.interrupt("change direction", supersede=True,
                             new_task_id="next")
            self.assertLess((time.perf_counter() - began) * 1000, 500)
            release.set()
            first.join(timeout=5)
            second.join(timeout=5)
            self.assertEqual(
                outcomes["first"]["result"]["payload"]["code"],
                "interrupted")
            self.assertEqual(
                outcomes["second"]["result"]["payload"]["code"],
                "stale_generation")
            self.assertEqual(calls, ["click"])
            self.assertEqual(client._waiters, {})
            self.assertEqual(client._results, {})
            self.assertEqual(client._acks, {})
        finally:
            release.set()
            client.close()
            server.stop()

    def test_waiter_timeout_cleanup_and_send_timeout(self):
        import socket
        import threading
        release = threading.Event()
        session = AgentSession(
            lambda action: release.wait(timeout=5) or {"ok": True},
            lambda a, r: {"verified": True}, auth_token="test-token")
        server = DirectTransportServer(session, port=0,
                                       send_timeout_s=0.5)
        server.start()
        client = DirectTransportClient(port=server.port,
                                       auth_token="test-token",
                                       send_timeout_s=0.5)
        try:
            client.connect()
            with self.assertRaises(TransportError):
                client.submit_action(
                    {"type": "click", "x": 1, "y": 1},
                    action_id="slow", timeout=0.2)
            self.assertEqual(client._waiters, {})
            self.assertEqual(client._results, {})
            self.assertEqual(client._acks, {})
            release.set()
            time.sleep(0.15)
            self.assertEqual(client._results, {})
            left, right = socket.socketpair()
            try:
                _apply_send_timeout(left, 0.5)
                value = left.getsockopt(
                    socket.SOL_SOCKET, socket.SO_SNDTIMEO, 16)
                self.assertNotEqual(value, b"\x00" * len(value))
            finally:
                left.close()
                right.close()
        finally:
            release.set()
            client.close()
            server.stop()


class StreamSpeedTest(unittest.TestCase):
    def test_stride_downscale_exact_factor(self):
        width, height, rgba = resize_rgba(1920, 1080,
                                          solid(1920, 1080), 960)
        self.assertEqual((width, height), (960, 540))
        self.assertEqual(len(rgba), 960 * 540 * 4)

    def test_damage_tiles_small_change_only(self):
        engine = VisualStreamEngine()
        # Tiles require a valid composite base frame first. Without
        # one they are refused and a full frame resync is required.
        refused = engine.ingest_damage_tiles(
            0, 0, 1920, 1080, solid(1920, 1080),
            [{"x": 100, "y": 100, "width": 80, "height": 40}])
        self.assertEqual(refused, [])
        self.assertTrue(engine.needs_resync)
        engine.ingest(0, 0, 1920, 1080, solid(1920, 1080),
                      context_width=1920, force=True, composite_base=True)
        frame = bytearray(solid(1920, 1080))
        tiles = engine.ingest_damage_tiles(
            0, 0, 1920, 1080, bytes(frame),
            [{"x": 100, "y": 100, "width": 80, "height": 40}])
        self.assertEqual(len(tiles), 1)
        self.assertEqual(tiles[0].phase, "tile")
        self.assertEqual(tiles[0].crop["width"], 480)
        self.assertLess(len(tiles[0].data), 200000)

    def test_damage_tiles_large_coverage_defers_to_context(self):
        engine = VisualStreamEngine()
        tiles = engine.ingest_damage_tiles(
            0, 0, 1920, 1080, solid(1920, 1080),
            [{"x": 0, "y": 0, "width": 1920, "height": 1080}])
        self.assertEqual(tiles, [])
        self.assertGreater(engine.last_damage_coverage, 0.6)


class SettleTest(unittest.TestCase):
    def test_loading_waited_out_then_verified(self):
        calls = {"count": 0}

        def check():
            calls["count"] += 1
            if calls["count"] < 5:
                return {"labels": ["Loading workspace"],
                        "signature": ("loading", calls["count"])}
            return {"labels": ["Image open"], "signature": ("open",)}

        result = wait_for_settle(check, expect_label="Image open",
                                 timeout_s=2.0, poll_s=0.01,
                                 settle_s=0.03)
        self.assertTrue(result["verified"])
        self.assertTrue(result["settled"])
        self.assertGreater(result["polls"], 5)

    def test_settled_without_label_is_genuine_miss(self):
        result = wait_for_settle(
            lambda: {"labels": ["Editor"], "signature": ("editor",)},
            expect_label="Saved", timeout_s=2.0, poll_s=0.01,
            settle_s=0.02)
        self.assertFalse(result["verified"])
        self.assertTrue(result["settled"])


if __name__ == "__main__":
    unittest.main()

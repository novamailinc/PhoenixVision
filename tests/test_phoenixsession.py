"""Persistent Phoenix session: held connection, lanes, wake, reconnect."""
import os
import sys
import time
import unittest

ENGINE = os.path.join(os.path.dirname(__file__), "..", "engine")
sys.path.insert(0, os.path.abspath(ENGINE))

from phoenixagent import AgentSession  # noqa: E402
from phoenixsession import (  # noqa: E402
    PersistentPhoenixSession, is_stop, wake_command)
from phoenixtransport import DirectTransportServer  # noqa: E402


def wait_for(predicate, timeout=8.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


class WakeGateTest(unittest.TestCase):
    def test_wake_and_stop_are_safety_only(self):
        self.assertEqual(wake_command("Phoenix open the browser please"),
                         "open the browser please")
        self.assertEqual(wake_command("hey phoenix, move the mouse"),
                         "move the mouse")
        self.assertEqual(wake_command("Hello Phoenix"), "")
        self.assertEqual(
            wake_command("Hello Phoenix click the proof button"),
            "click the proof button")
        self.assertEqual(
            wake_command("please, my baby Phoenix, move right"),
            "move right")
        self.assertEqual(wake_command("are you there Phoenix?"), "")
        self.assertIsNone(wake_command("open the browser"))
        self.assertIsNone(wake_command("phoenixville open"))
        self.assertTrue(is_stop("phoenix stop"))
        self.assertFalse(is_stop("phoenix open the browser"))


class PersistentSessionTest(unittest.TestCase):
    def setUp(self):
        self.actions = []
        self.decisions = []

        def executor(action):
            self.actions.append(dict(action))
            return {"ok": True}

        def verifier(action, result):
            return {"verified": True,
                    "cursor": {"x": action.get("x", 0),
                               "y": action.get("y", 0)},
                    "expected": {"x": action.get("x", 0),
                                 "y": action.get("y", 0)}}

        self.agent = AgentSession(executor, verifier, auth_token="test-token")
        self.server = DirectTransportServer(self.agent, port=0)
        self.server.start()

        def provider(event):
            self.decisions.append(event)
            return [{"type": "move", "x": 250, "y": 202}]

        self.session = PersistentPhoenixSession(
            provider, port=self.server.port, auth_token="test-token",
            heartbeat_seconds=0.2, reconnect_base_seconds=0.05,
            reconnect_cap_seconds=0.2)
        self.thread = self.session.start_background()
        self.assertTrue(wait_for(lambda: self.session.state()["connected"]))

    def tearDown(self):
        self.session.stop()
        self.server.stop()
        self.thread.join(timeout=5)

    def push_all(self, sequence, text):
        now_ns = time.monotonic_ns()
        self.assertTrue(self.server.push_screen(
            {"sequence": sequence, "captured_monotonic_ns": now_ns,
             "frame_kind": "context"}, b"\xff\xd8frame"))
        self.assertTrue(self.server.push_audio(
            {"sequence": sequence, "captured_monotonic_ns": now_ns,
             "sample_rate": 16000, "channels": 1},
            b"\x00\x10" * 160))
        message = self.agent.transcript_message(text, partial=False)
        self.assertFalse(message.get("dropped"))
        self.assertTrue(self.server.push_message(message))

    def test_wake_command_executes_and_verifies_without_chat_turn(self):
        self.push_all(1, "open the browser")
        self.assertTrue(wait_for(
            lambda: self.session.state()["metrics"]["ignored_before_wake"]
            == 1))
        self.assertEqual(self.actions, [])
        self.push_all(2, "Phoenix open the browser please")
        self.assertTrue(wait_for(
            lambda: self.session.state()["metrics"]["actions_verified"]
            == 1))
        self.assertTrue(wait_for(
            lambda: self.session.state()["metrics"]["verifications"] == 1))
        state = self.session.state()
        self.assertFalse(state["chat_turn_dependency"])
        self.assertEqual(state["metrics"]["wake_commands"], 1)
        self.assertEqual(state["metrics"]["decisions"], 1)
        self.assertEqual(self.decisions[0]["command"],
                         "open the browser please")
        self.assertGreaterEqual(state["metrics"]["frames"], 1)
        self.assertGreaterEqual(state["metrics"]["audio_chunks"], 1)
        self.assertEqual(self.actions,
                         [{"type": "move", "x": 250, "y": 202}])
        self.assertTrue(wait_for(
            lambda: self.session.state()["metrics"]["heartbeats"] >= 1))

    def test_stop_disarms_and_reconnect_resumes(self):
        self.push_all(1, "Phoenix move the mouse")
        self.assertTrue(wait_for(
            lambda: self.session.state()["metrics"]["actions_verified"]
            == 1))
        self.push_all(2, "phoenix stop")
        self.assertTrue(wait_for(
            lambda: self.session.state()["metrics"]["stop_commands"] == 1))
        port = self.server.port
        self.server.stop()
        self.assertTrue(wait_for(
            lambda: not self.session.state()["connected"]))
        self.agent = AgentSession(
            lambda action: self.actions.append(dict(action)) or {"ok": True},
            lambda action, result: {"verified": True},
            auth_token="test-token")
        self.server = DirectTransportServer(self.agent, port=port)
        self.server.start()
        self.assertTrue(wait_for(lambda: self.session.state()["connected"]))
        self.assertTrue(wait_for(
            lambda: self.session.state()["metrics"]["reconnects"] >= 1))
        self.push_all(3, "Phoenix move the mouse again")
        self.assertTrue(wait_for(
            lambda: self.session.state()["metrics"]["actions_verified"]
            >= 2))


if __name__ == "__main__":
    unittest.main()

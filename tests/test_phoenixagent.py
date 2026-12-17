import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "engine"))

from phoenixagent import AgentSession, ProtocolError, SCHEMA, is_stop_command


def hello(token="secret", resume="", last_acked=-1):
    return {"schema": SCHEMA, "type": "hello", "sequence": 0,
            "payload": {"protocol_version": 1, "agent_name": "Muse",
                        "auth_token": token, "resume_session_id": resume,
                        "last_acked_sequence": last_acked}}


class AgentProtocolTests(unittest.TestCase):
    def setUp(self):
        self.executed = []
        def executor(action):
            if action["type"] == "click" and action["x"] < 0:
                raise RuntimeError("target off screen")
            self.executed.append(action)
            return {"ok": True}
        self.session = AgentSession(
            executor=executor,
            verifier=lambda a, r: {"verified": True},
            auth_token="secret")
        welcome = self.session.handle_message(hello())[0]
        self.sid = welcome["session_id"]
        self.seq = 0

    def msg(self, kind, payload=None, task="t1", generation=0):
        self.seq += 1
        return {"schema": SCHEMA, "type": kind, "session_id": self.sid,
                "sequence": self.seq, "task_id": task,
                "generation": generation, "payload": payload or {}}

    def test_auth_and_schema_refused(self):
        fresh = AgentSession(executor=lambda a: {}, auth_token="secret")
        with self.assertRaises(ProtocolError):
            fresh.handle_message(hello(token="wrong"))
        bad = hello(); bad["schema"] = "other/9"
        with self.assertRaises(ProtocolError):
            fresh.handle_message(bad)

    def test_action_ack_and_verification(self):
        replies = self.session.handle_message(self.msg(
            "submit_action",
            {"action_id": "a1", "action": {"type": "click", "x": 10, "y": 20}}))
        kinds = [r["type"] for r in replies]
        self.assertEqual(kinds, ["action_ack", "verification_result"])
        self.assertTrue(replies[1]["payload"]["verification"]["verified"])
        self.assertEqual(self.executed[0]["type"], "click")
        seqs = [r["sequence"] for r in replies]
        self.assertEqual(seqs, sorted(seqs))

    def test_execution_error_returned(self):
        replies = self.session.handle_message(self.msg(
            "submit_action",
            {"action_id": "a2", "action": {"type": "click", "x": -5, "y": 0}}))
        self.assertEqual(replies[-1]["type"], "execution_error")
        self.assertEqual(replies[-1]["payload"]["code"], "execution_failed")

    def test_bad_action_rejected_not_executed(self):
        replies = self.session.handle_message(self.msg(
            "submit_action", {"action": {"type": "teleport"}}))
        self.assertEqual(replies[-1]["payload"]["code"], "bad_action")
        self.assertEqual(self.executed, [])

    def test_interrupt_supersede_and_stale_generation(self):
        self.session.handle_message(self.msg("supersede_task",
                                             {"new_task_id": "t2"}))
        self.assertEqual(self.session.generation, 1)
        replies = self.session.handle_message(self.msg(
            "submit_action",
            {"action": {"type": "click", "x": 1, "y": 1}}, generation=0))
        self.assertEqual(replies[-1]["payload"]["code"], "stale_generation")
        replies = self.session.handle_message(self.msg(
            "submit_action",
            {"action": {"type": "type_text", "text": "hi"}},
            task="t2", generation=1))
        self.assertEqual(replies[-1]["type"], "verification_result")

    def test_heartbeat_and_reconnect_replay(self):
        self.session.handle_message(self.msg("heartbeat"))
        self.assertTrue(self.session.heartbeat_alive())
        self.session.handle_message(self.msg(
            "submit_action", {"action": {"type": "click", "x": 3, "y": 3}}))
        welcome = self.session.handle_message(
            hello(resume=self.sid, last_acked=1))[0]
        self.assertTrue(welcome["payload"]["resumed"])
        self.assertEqual(self.session.reconnects, 1)
        outbound = self.session.drain_outbound()
        self.assertTrue(any(m["type"] == "verification_result" for m in outbound))

    def test_backpressure_drops_observations_never_acks(self):
        small = AgentSession(executor=lambda a: {"ok": True},
                             auth_token="secret", outbound_capacity=16)
        small.handle_message(hello())
        for i in range(60):
            small.publish_screen({"frame": i})
        self.assertGreater(small.dropped_observations, 0)
        self.assertLessEqual(len(small._outbound), 16)
        replies = small.handle_message(
            {"schema": SCHEMA, "type": "submit_action",
             "session_id": small.session_id, "sequence": 1,
             "task_id": "t", "generation": 0,
             "payload": {"action": {"type": "wait", "seconds": 0}}})
        self.assertIn("action_ack", [r["type"] for r in replies])

    def test_stop_safety_only(self):
        self.assertTrue(is_stop_command("stop"))
        self.assertTrue(is_stop_command("emergency stop"))
        self.assertFalse(is_stop_command("open the browser and click stop"))
        self.assertFalse(is_stop_command("delete the file"))


if __name__ == "__main__":
    unittest.main()

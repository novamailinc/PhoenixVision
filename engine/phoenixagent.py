#!/usr/bin/env python3
"""Phoenix Vision external agent integration protocol.

Muse is the intelligence. Muse owns reasoning, planning, decision and
task interpretation. Phoenix Vision is the body: it streams screen and
audio observations to Muse, executes the mouse, keyboard and clipboard
actions Muse submits through its own native operating tools, and
returns acknowledgements, execution errors and verification results.

There is no keyword intelligence in this layer. The only words matched
locally are instant stop safety commands, and those are safety, never
understanding. Everything else is an observation for Muse to decide on.

Wire format is one JSON object per message with a fixed envelope:
schema, type, session_id, sequence, task_id, generation, sent_epoch,
sent_monotonic and payload. Sequences rise per direction. Observations
may be dropped under backpressure when stale. Acknowledgements, errors
and verification results are never dropped.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from collections import deque
from typing import Any, Callable, Dict, List, Optional

SCHEMA = "phoenix.agent/1"
PROTOCOL_VERSION = 1

MESSAGE_TYPES = (
    "hello", "welcome", "heartbeat", "heartbeat_ack",
    "screen_observation", "audio_observation", "transcript_observation",
    "submit_action", "action_ack", "execution_error",
    "verification_result", "interrupt", "supersede_task",
    "task_complete", "session_close", "protocol_error",
)

ACTION_TYPES = (
    "move", "click", "double_click", "drag", "scroll",
    "type_text", "press_key", "hotkey", "clipboard_set",
    "clipboard_get", "paste", "wait", "screenshot", "crop", "focus_window",
)

# Instant stop safety commands only. This is a reflex, not intelligence.
STOP_PHRASES = ("stop", "cancel", "pause", "emergency stop", "stop phoenix")


def is_stop_command(text: str) -> bool:
    cleaned = " ".join(str(text).strip().lower().strip(".!").split())
    return cleaned in STOP_PHRASES or cleaned.endswith(" emergency stop")


class ProtocolError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def validate_action(action: Any) -> Dict[str, Any]:
    if not isinstance(action, dict):
        raise ProtocolError("bad_action", "action must be an object")
    kind = str(action.get("type", ""))
    if kind not in ACTION_TYPES:
        raise ProtocolError("bad_action", "unknown action type: " + kind)
    if kind in ("move", "click", "double_click", "scroll", "crop"):
        for axis in ("x", "y"):
            if not isinstance(action.get(axis), (int, float)):
                raise ProtocolError("bad_action", kind + " needs numeric " + axis)
    if kind == "drag":
        for axis in ("start_x", "start_y", "end_x", "end_y"):
            if not isinstance(action.get(axis), (int, float)):
                raise ProtocolError("bad_action", "drag needs numeric " + axis)
    if kind in ("type_text", "clipboard_set") and not isinstance(action.get("text"), str):
        raise ProtocolError("bad_action", kind + " needs text")
    if kind in ("press_key", "hotkey") and not str(action.get("keys", "")).strip():
        raise ProtocolError("bad_action", kind + " needs keys")
    if kind == "focus_window" and not str(action.get("title", "")).strip():
        raise ProtocolError("bad_action", "focus_window needs title")
    return dict(action)


class AgentSession:
    """One Muse session against the Phoenix body.

    The executor callback runs one validated action on the real desktop
    and returns a result dict, or raises. The verifier callback checks
    the expected outcome and returns a verification dict. Both are the
    native operating tools of Phoenix, never the user keyboard or mouse.
    """

    def __init__(
        self,
        executor: Callable[[Dict[str, Any]], Dict[str, Any]],
        verifier: Optional[Callable[[Dict[str, Any], Dict[str, Any]], Dict[str, Any]]] = None,
        auth_token: str = "",
        outbound_capacity: int = 256,
        heartbeat_timeout_s: float = 15.0,
    ) -> None:
        self.executor = executor
        self.verifier = verifier
        self.auth_token = auth_token
        self.outbound_capacity = max(16, outbound_capacity)
        self.heartbeat_timeout_s = heartbeat_timeout_s
        self.session_id = ""
        self.agent_name = ""
        self.authenticated = False
        self.closed = False
        self.generation = 0
        self.current_task = ""
        self.out_sequence = 0
        self.in_sequence = -1
        self.last_acked_by_agent = -1
        self.last_heartbeat = 0.0
        self.connected_at = 0.0
        self.reconnects = 0
        self.dropped_observations = 0
        self.actions_executed = 0
        self.actions_failed = 0
        self.interrupts = 0
        self._outbound: deque = deque()
        self._history: deque = deque(maxlen=1024)
        self._lock = threading.RLock()

    # envelope ------------------------------------------------------
    def _envelope(self, kind: str, payload: Dict[str, Any],
                  task_id: str = "", generation: Optional[int] = None) -> Dict[str, Any]:
        self.out_sequence += 1
        msg = {
            "schema": SCHEMA,
            "type": kind,
            "session_id": self.session_id,
            "sequence": self.out_sequence,
            "task_id": task_id or self.current_task,
            "generation": self.generation if generation is None else generation,
            "sent_epoch": time.time(),
            "sent_monotonic": time.monotonic(),
            "payload": payload,
        }
        self._history.append(msg)
        return msg

    def _enqueue(self, msg: Dict[str, Any], droppable: bool = False) -> Dict[str, Any]:
        with self._lock:
            if len(self._outbound) >= self.outbound_capacity:
                if droppable:
                    self.dropped_observations += 1
                    return msg
                # Make room by dropping the oldest stale observation.
                for old in list(self._outbound):
                    if old["type"] in ("screen_observation", "audio_observation",
                                       "transcript_observation"):
                        self._outbound.remove(old)
                        self.dropped_observations += 1
                        break
                else:
                    raise ProtocolError("backpressure",
                                        "outbound queue full of undroppable messages")
            self._outbound.append(msg)
            return msg

    def drain_outbound(self, limit: int = 64) -> List[Dict[str, Any]]:
        with self._lock:
            out = []
            while self._outbound and len(out) < limit:
                out.append(self._outbound.popleft())
            return out

    # session lifecycle ---------------------------------------------
    def handle_hello(self, msg: Dict[str, Any]) -> Dict[str, Any]:
        payload = msg.get("payload") or {}
        if msg.get("schema") != SCHEMA:
            raise ProtocolError("bad_schema", "schema must be " + SCHEMA)
        if int(payload.get("protocol_version", 0)) != PROTOCOL_VERSION:
            raise ProtocolError("bad_version", "protocol_version must be 1")
        token = str(payload.get("auth_token", ""))
        if self.auth_token and not hmac.compare_digest(token, self.auth_token):
            raise ProtocolError("auth_failed", "auth token refused")
        resume_id = str(payload.get("resume_session_id", ""))
        with self._lock:
            if resume_id and resume_id == self.session_id and self.authenticated:
                self.reconnects += 1
                last_acked = int(payload.get("last_acked_sequence", -1))
                self.last_acked_by_agent = max(self.last_acked_by_agent, last_acked)
                replay = [m for m in self._history
                          if m["sequence"] > self.last_acked_by_agent
                          and m["type"] not in ("screen_observation",
                                                "audio_observation")]
                for m in replay:
                    if m not in self._outbound:
                        self._outbound.append(m)
                resumed = True
            else:
                self.session_id = "pv_" + secrets.token_hex(8)
                self.generation = 0
                self.current_task = ""
                self.out_sequence = 0
                self.in_sequence = -1
                self._outbound.clear()
                self._history.clear()
                resumed = False
            self.agent_name = str(payload.get("agent_name", "Muse"))[:80]
            self.authenticated = True
            self.closed = False
            self.connected_at = time.time()
            self.last_heartbeat = time.monotonic()
        welcome = self._envelope("welcome", {
            "protocol_version": PROTOCOL_VERSION,
            "resumed": resumed,
            "agent_name": self.agent_name,
            "capabilities": {
                "actions": list(ACTION_TYPES),
                "observations": ["screen", "audio", "transcript"],
                "intelligence": "external agent owns reasoning and planning",
                "local_keyword_intelligence": False,
                "stop_safety_commands_only": True,
            },
            "heartbeat_interval_s": 5,
            "heartbeat_timeout_s": self.heartbeat_timeout_s,
        })
        return self._enqueue(welcome)

    def _require_session(self, msg: Dict[str, Any]) -> None:
        if not self.authenticated or self.closed:
            raise ProtocolError("no_session", "hello required first")
        if msg.get("schema") != SCHEMA:
            raise ProtocolError("bad_schema", "schema must be " + SCHEMA)
        if str(msg.get("session_id", "")) != self.session_id:
            raise ProtocolError("bad_session", "session_id does not match")
        seq = msg.get("sequence")
        if isinstance(seq, int):
            if seq <= self.in_sequence:
                raise ProtocolError("bad_sequence", "sequence must rise")
            self.in_sequence = seq

    # observations from the body to Muse ---------------------------
    def publish_screen(self, observation: Dict[str, Any]) -> Dict[str, Any]:
        msg = self._envelope("screen_observation", dict(observation))
        return self._enqueue(msg, droppable=True)

    def publish_audio(self, observation: Dict[str, Any]) -> Dict[str, Any]:
        msg = self._envelope("audio_observation", dict(observation))
        return self._enqueue(msg, droppable=True)

    def publish_transcript(self, text: str, partial: bool,
                           stable_text: str = "") -> Dict[str, Any]:
        if is_stop_command(text) and not partial:
            self.interrupt("voice stop safety command")
        msg = self._envelope("transcript_observation", {
            "text": text, "partial": partial, "stable_text": stable_text,
            "stop_safety_command": is_stop_command(text),
            "note": "observation for the agent, no local intent decision",
        })
        return self._enqueue(msg, droppable=True)

    # actions from Muse to the body --------------------------------
    def handle_message(self, msg: Dict[str, Any]) -> List[Dict[str, Any]]:
        kind = str(msg.get("type", ""))
        if kind == "hello":
            return [self.handle_hello(msg)]
        self._require_session(msg)
        payload = msg.get("payload") or {}
        if kind == "heartbeat":
            self.last_heartbeat = time.monotonic()
            ack = self._envelope("heartbeat_ack", {
                "echo_sequence": msg.get("sequence"),
                "generation": self.generation,
                "current_task": self.current_task,
                "outbound_depth": len(self._outbound),
                "dropped_observations": self.dropped_observations,
            })
            return [self._enqueue(ack)]
        if kind == "submit_action":
            return self._submit_action(msg, payload)
        if kind in ("interrupt", "supersede_task"):
            reason = str(payload.get("reason", kind))
            new_task = str(payload.get("new_task_id", ""))
            result = self.interrupt(reason, new_task=new_task)
            ack = self._envelope("action_ack", {
                "acknowledged": kind, "result": result,
            }, task_id=new_task or self.current_task)
            return [self._enqueue(ack)]
        if kind == "task_complete":
            done = self.current_task
            self.current_task = ""
            ack = self._envelope("action_ack",
                                 {"acknowledged": "task_complete", "task_id": done})
            return [self._enqueue(ack)]
        if kind == "session_close":
            self.closed = True
            self.authenticated = False
            ack = self._envelope("action_ack", {"acknowledged": "session_close"})
            return [self._enqueue(ack)]
        raise ProtocolError("bad_type", "unknown message type: " + kind)

    def _submit_action(self, msg: Dict[str, Any],
                       payload: Dict[str, Any]) -> List[Dict[str, Any]]:
        task_id = str(msg.get("task_id") or payload.get("task_id") or "")
        generation = msg.get("generation")
        action_id = str(payload.get("action_id") or secrets.token_hex(6))
        if isinstance(generation, int) and generation < self.generation:
            err = self._envelope("execution_error", {
                "action_id": action_id, "code": "stale_generation",
                "message": "action belongs to a superseded generation",
                "generation": generation, "current_generation": self.generation,
            }, task_id=task_id)
            self.actions_failed += 1
            return [self._enqueue(err)]
        if task_id:
            self.current_task = task_id
        try:
            action = validate_action(payload.get("action"))
        except ProtocolError as exc:
            err = self._envelope("execution_error", {
                "action_id": action_id, "code": exc.code, "message": exc.message,
            }, task_id=task_id)
            self.actions_failed += 1
            return [self._enqueue(err)]
        ack = self._enqueue(self._envelope("action_ack", {
            "action_id": action_id, "accepted": True,
            "action_type": action["type"],
        }, task_id=task_id))
        started = time.perf_counter()
        try:
            result = self.executor(action) or {}
        except Exception as exc:  # execution error goes back to Muse
            self.actions_failed += 1
            err = self._envelope("execution_error", {
                "action_id": action_id, "code": "execution_failed",
                "message": str(exc)[:400],
                "action_type": action["type"],
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
            }, task_id=task_id)
            return [ack, self._enqueue(err)]
        self.actions_executed += 1
        elapsed = round((time.perf_counter() - started) * 1000, 3)
        out = [ack]
        verification: Dict[str, Any] = {"verified": None,
                                        "note": "no verifier configured"}
        if self.verifier is not None:
            try:
                verification = self.verifier(action, result) or verification
            except Exception as exc:
                verification = {"verified": False,
                                "note": "verifier error: " + str(exc)[:200]}
        out.append(self._enqueue(self._envelope("verification_result", {
            "action_id": action_id, "action_type": action["type"],
            "result": result, "verification": verification,
            "elapsed_ms": elapsed,
        }, task_id=task_id)))
        return out

    def interrupt(self, reason: str, new_task: str = "") -> Dict[str, Any]:
        with self._lock:
            self.generation += 1
            self.interrupts += 1
            dropped = 0
            kept = deque()
            for m in self._outbound:
                if m["type"] in ("screen_observation", "audio_observation",
                                 "transcript_observation"):
                    dropped += 1
                    self.dropped_observations += 1
                else:
                    kept.append(m)
            self._outbound = kept
            old_task = self.current_task
            self.current_task = new_task
            return {"interrupted_task": old_task, "new_task": new_task,
                    "generation": self.generation, "reason": reason,
                    "stale_observations_dropped": dropped}

    def heartbeat_alive(self) -> bool:
        if not self.authenticated:
            return False
        return (time.monotonic() - self.last_heartbeat) <= self.heartbeat_timeout_s

    def state(self) -> Dict[str, Any]:
        return {
            "schema": SCHEMA,
            "session_id": self.session_id,
            "agent_name": self.agent_name,
            "authenticated": self.authenticated,
            "closed": self.closed,
            "generation": self.generation,
            "current_task": self.current_task,
            "out_sequence": self.out_sequence,
            "in_sequence": self.in_sequence,
            "outbound_depth": len(self._outbound),
            "outbound_capacity": self.outbound_capacity,
            "dropped_observations": self.dropped_observations,
            "actions_executed": self.actions_executed,
            "actions_failed": self.actions_failed,
            "interrupts": self.interrupts,
            "reconnects": self.reconnects,
            "heartbeat_alive": self.heartbeat_alive(),
            "intelligence": "external agent",
            "local_keyword_intelligence": False,
        }


def token_fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()[:12] if token else ""


LOADING_TERMS = ("loading", "please wait", "working", "spinner",
                 "progress", "starting", "opening")


def wait_for_settle(check: Callable[[], Dict[str, Any]],
                    expect_label: str = "",
                    timeout_s: float = 3.0,
                    poll_s: float = 0.02,
                    settle_s: float = 0.06) -> Dict[str, Any]:
    """Verify after loading settles, never during it.

    The check callback returns visible labels and a signature of
    visible state. While a loading label is present, or the
    signature keeps changing, verification waits. It passes only
    when the expected label is present in a settled state, or when
    no label was expected and state settled. Every poll is counted
    and the waited time is reported, so a slow application is
    measured, not misjudged as a failed action. This fixes the
    loading timing flaw where instant verification failed actions
    that had actually succeeded.
    """
    started = time.perf_counter()
    deadline = started + max(0.05, timeout_s)
    polls = 0
    last_signature = None
    stable_since: Optional[float] = None
    labels: List[str] = []
    while True:
        state = check() or {}
        polls += 1
        labels = [str(item) for item in state.get("labels", [])]
        signature = state.get("signature", tuple(labels))
        loading = any(term in label.lower()
                      for label in labels for term in LOADING_TERMS)
        expected_present = (not expect_label) or any(
            expect_label.lower() in label.lower() for label in labels)
        now = time.perf_counter()
        if signature == last_signature and not loading:
            if stable_since is None:
                stable_since = now
        else:
            stable_since = None
            last_signature = signature
        settled = (stable_since is not None
                   and now - stable_since >= settle_s)
        waited_ms = round((now - started) * 1000, 3)
        if settled and expected_present:
            return {"verified": True, "settled": True, "polls": polls,
                    "waited_ms": waited_ms, "labels": labels[:20],
                    "expect_label": expect_label}
        if settled and expect_label and not expected_present \
                and waited_ms > 250:
            # Settled without the expected label for a real while:
            # that is a genuine miss, correction may proceed.
            return {"verified": False, "settled": True, "polls": polls,
                    "waited_ms": waited_ms, "labels": labels[:20],
                    "expect_label": expect_label,
                    "note": "settled without expected label"}
        if now >= deadline:
            return {"verified": bool(expected_present and not loading),
                    "settled": False, "polls": polls,
                    "waited_ms": waited_ms, "labels": labels[:20],
                    "expect_label": expect_label,
                    "note": "settle timeout, loading still present"
                    if loading else "settle timeout"}
        time.sleep(poll_s)

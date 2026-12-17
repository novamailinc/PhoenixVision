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
import math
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


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _finite_number(value: Any, low: float, high: float) -> bool:
    return (isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(float(value))
            and low <= float(value) <= high)


def validate_action(action: Any) -> Dict[str, Any]:
    if not isinstance(action, dict):
        raise ProtocolError("bad_action", "action must be an object")
    kind = action.get("type", "")
    if not isinstance(kind, str) or kind not in ACTION_TYPES:
        raise ProtocolError("bad_action", "unknown action type")
    coordinate = 100000.0
    if kind in ("move", "click", "double_click", "scroll", "crop"):
        for axis in ("x", "y"):
            if not _finite_number(action.get(axis), coordinate * -1, coordinate):
                raise ProtocolError("bad_action", kind + " needs bounded numeric " + axis)
    if kind == "drag":
        for axis in ("start_x", "start_y", "end_x", "end_y"):
            if not _finite_number(action.get(axis), coordinate * -1, coordinate):
                raise ProtocolError("bad_action", "drag needs bounded numeric " + axis)
    for field in ("delta_x", "delta_y", "delta", "amount"):
        if field in action and not _finite_number(action.get(field), -10000.0, 10000.0):
            raise ProtocolError("bad_action", kind + " needs bounded numeric " + field)
    if kind == "crop":
        for field in ("width", "height"):
            if field in action and not _finite_number(action.get(field), 1.0, 20000.0):
                raise ProtocolError("bad_action", "crop needs bounded numeric " + field)
    if kind == "wait":
        seconds = action.get("seconds", 0)
        if not _finite_number(seconds, 0.0, 60.0):
            raise ProtocolError("bad_action", "wait needs bounded numeric seconds")
    if "count" in action and (not _is_int(action.get("count"))
                              or not 1 <= int(action["count"]) <= 3):
        raise ProtocolError("bad_action", kind + " needs count from one to three")
    if "button" in action and action.get("button") not in ("left", "right", "middle"):
        raise ProtocolError("bad_action", kind + " needs a known button")
    if kind in ("type_text", "clipboard_set", "paste"):
        text = action.get("text")
        if kind != "paste" and not isinstance(text, str):
            raise ProtocolError("bad_action", kind + " needs text")
        if text is not None and (not isinstance(text, str) or len(text) > 100000):
            raise ProtocolError("bad_action", kind + " text is invalid")
    if kind in ("press_key", "hotkey"):
        keys = action.get("keys")
        if isinstance(keys, list):
            valid = 1 <= len(keys) <= 6 and all(
                isinstance(key, str) and 0 < len(key.strip()) <= 32 for key in keys)
        else:
            valid = isinstance(keys, str) and 0 < len(keys.strip()) <= 128
        if not valid:
            raise ProtocolError("bad_action", kind + " needs bounded keys")
    if kind == "focus_window":
        title = action.get("title")
        if not isinstance(title, str) or not title.strip() or len(title) > 512:
            raise ProtocolError("bad_action", "focus_window needs title")
    if "expect_label" in action and (
            not isinstance(action.get("expect_label"), str)
            or len(str(action.get("expect_label"))) > 512):
        raise ProtocolError("bad_action", "expect_label is invalid")
    if "verify_timeout_s" in action and not _finite_number(
            action.get("verify_timeout_s"), 0.05, 30.0):
        raise ProtocolError("bad_action", "verify_timeout_s is invalid")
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
        if not _is_int(outbound_capacity):
            raise ValueError("outbound capacity must be an integer")
        self.outbound_capacity = min(4096, max(16, outbound_capacity))
        if not _finite_number(heartbeat_timeout_s, 0.05, 3600.0):
            raise ValueError("heartbeat timeout must be bounded and numeric")
        self.heartbeat_timeout_s = float(heartbeat_timeout_s)
        self.session_id = ""
        self.agent_name = ""
        self.authenticated = False
        self.connected = False
        self.disarmed = True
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
        with self._lock:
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
        if not _is_int(limit) or limit < 0:
            raise ProtocolError("bad_limit", "limit must be a bounded integer")
        limit = min(limit, self.outbound_capacity)
        with self._lock:
            out = []
            while self._outbound and len(out) < limit:
                out.append(self._outbound.popleft())
            return out

    def _expired_locked(self) -> bool:
        return bool(self.authenticated and self.last_heartbeat
                    and time.monotonic() - self.last_heartbeat
                    > self.heartbeat_timeout_s)

    def disconnect(self) -> None:
        """Mark the owning connection gone without erasing resume state."""
        with self._lock:
            self.connected = False
            self.disarmed = True

    # session lifecycle ---------------------------------------------
    def handle_hello(self, msg: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(msg, dict):
            raise ProtocolError("bad_message", "message must be an object")
        payload = msg.get("payload")
        if not isinstance(payload, dict):
            raise ProtocolError("bad_message", "payload must be an object")
        if msg.get("schema") != SCHEMA:
            raise ProtocolError("bad_schema", "schema must be " + SCHEMA)
        if msg.get("type") != "hello":
            raise ProtocolError("bad_type", "hello type required")
        sequence = msg.get("sequence")
        generation = msg.get("generation", 0)
        if not _is_int(sequence) or sequence < 0:
            raise ProtocolError("bad_sequence", "sequence must be a nonnegative integer")
        if not _is_int(generation) or generation < 0:
            raise ProtocolError("bad_generation", "generation must be a nonnegative integer")
        if not _is_int(payload.get("protocol_version")) \
                or payload.get("protocol_version") != PROTOCOL_VERSION:
            raise ProtocolError("bad_version", "protocol_version must be 1")
        token = payload.get("auth_token", "")
        if not isinstance(token, str):
            raise ProtocolError("auth_failed", "auth token refused")
        if self.auth_token and not hmac.compare_digest(token, self.auth_token):
            raise ProtocolError("auth_failed", "auth token refused")
        resume_id = payload.get("resume_session_id", "")
        agent_name = payload.get("agent_name", "Muse")
        last_acked = payload.get("last_acked_sequence", -1)
        if not isinstance(resume_id, str) or len(resume_id) > 128:
            raise ProtocolError("bad_session", "resume session is invalid")
        if not isinstance(agent_name, str) or len(agent_name) > 80:
            raise ProtocolError("bad_message", "agent name is invalid")
        if not _is_int(last_acked) or last_acked < -1:
            raise ProtocolError("bad_sequence", "last acked sequence is invalid")
        with self._lock:
            expired = self._expired_locked()
            owns_session = bool(resume_id and resume_id == self.session_id
                                and self.authenticated and not self.closed)
            if resume_id and not owns_session:
                raise ProtocolError("bad_session", "resume session does not match")
            if self.authenticated and self.connected and not self.closed \
                    and not expired and not owns_session:
                raise ProtocolError("session_owned",
                                    "active session belongs to its owner")
            if owns_session:
                if generation not in (0, self.generation):
                    raise ProtocolError("bad_generation",
                                        "generation does not match session")
                self.reconnects += 1
                self.last_acked_by_agent = max(self.last_acked_by_agent,
                                               last_acked)
                queued = {id(item) for item in self._outbound}
                replay = [item for item in self._history
                          if item["sequence"] > self.last_acked_by_agent
                          and item["type"] not in ("welcome",
                                                   "heartbeat_ack",
                                                   "screen_observation",
                                                   "audio_observation",
                                                   "transcript_observation")]
                for item in replay:
                    if id(item) in queued:
                        continue
                    if len(self._outbound) >= self.outbound_capacity:
                        break
                    self._outbound.append(item)
                resumed = True
            else:
                if generation != 0:
                    raise ProtocolError("bad_generation",
                                        "new session generation must be zero")
                self.session_id = "pv_" + secrets.token_hex(8)
                self.generation = 0
                self.current_task = ""
                self.out_sequence = 0
                self.last_acked_by_agent = -1
                self._outbound.clear()
                self._history.clear()
                resumed = False
            self.in_sequence = sequence
            self.agent_name = agent_name
            self.authenticated = True
            self.connected = True
            self.disarmed = False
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
        if not isinstance(msg, dict):
            raise ProtocolError("bad_message", "message must be an object")
        with self._lock:
            if not self.authenticated or self.closed:
                raise ProtocolError("no_session", "hello required first")
            if self._expired_locked():
                self.connected = False
                self.disarmed = True
                raise ProtocolError("session_expired",
                                    "heartbeat expired and hello is required")
            if msg.get("schema") != SCHEMA:
                raise ProtocolError("bad_schema", "schema must be " + SCHEMA)
            if not isinstance(msg.get("session_id"), str) \
                    or msg.get("session_id") != self.session_id:
                raise ProtocolError("bad_session", "session_id does not match")
            if not isinstance(msg.get("payload", {}), dict):
                raise ProtocolError("bad_message", "payload must be an object")
            task_id = msg.get("task_id", "")
            if not isinstance(task_id, str) or len(task_id) > 256:
                raise ProtocolError("bad_message", "task id is invalid")
            sequence = msg.get("sequence")
            if not _is_int(sequence) or sequence <= self.in_sequence:
                raise ProtocolError("bad_sequence", "sequence must rise")
            generation = msg.get("generation")
            if not _is_int(generation) or generation < 0:
                raise ProtocolError("bad_generation",
                                    "generation must be a nonnegative integer")
            kind = msg.get("type")
            if kind in ("interrupt", "supersede_task"):
                if generation not in (self.generation, self.generation + 1):
                    raise ProtocolError("bad_generation",
                                        "generation does not match session")
            elif kind == "submit_action" and generation < self.generation:
                pass
            elif generation != self.generation:
                raise ProtocolError("bad_generation",
                                    "generation does not match session")
            self.in_sequence = sequence
            self.last_heartbeat = time.monotonic()

    # observations from the body to Muse ---------------------------
    def _observation_allowed(self) -> bool:
        with self._lock:
            if self._expired_locked():
                self.connected = False
                self.disarmed = True
                return False
            return bool(self.authenticated and self.connected
                        and not self.closed)

    def publish_screen(self, observation: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(observation, dict):
            raise ProtocolError("bad_message", "observation must be an object")
        if not self._observation_allowed():
            with self._lock:
                self.dropped_observations += 1
            return {"type": "screen_observation", "dropped": True,
                    "reason": "authentication required before screen"}
        msg = self._envelope("screen_observation", dict(observation))
        return self._enqueue(msg, droppable=True)

    def publish_audio(self, observation: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(observation, dict):
            raise ProtocolError("bad_message", "observation must be an object")
        if not self._observation_allowed():
            with self._lock:
                self.dropped_observations += 1
            return {"type": "audio_observation", "dropped": True,
                    "reason": "authentication required before audio"}
        msg = self._envelope("audio_observation", dict(observation))
        return self._enqueue(msg, droppable=True)

    def transcript_message(self, text: str, partial: bool,
                           stable_text: str = "",
                           extra: Optional[Dict[str, Any]] = None
                           ) -> Dict[str, Any]:
        """Build one transcript envelope without queueing it.

        The direct transport producer pushes this envelope itself.
        Queueing it here too would deliver the same words twice when
        the next inbound heartbeat drains session outbound.
        """
        if not isinstance(text, str) or not isinstance(partial, bool) \
                or not isinstance(stable_text, str):
            raise ProtocolError("bad_message", "transcript fields are invalid")
        if is_stop_command(text) and not partial:
            self.interrupt("voice stop safety command", disarm=True)
        if not self._observation_allowed():
            with self._lock:
                self.dropped_observations += 1
            return {"type": "transcript_observation", "dropped": True,
                    "reason": "authentication required before transcript"}
        payload = {
            "text": text, "partial": partial, "stable_text": stable_text,
            "stop_safety_command": is_stop_command(text),
            "note": "observation for the agent, no local intent decision",
        }
        if extra:
            payload.update(extra)
        return self._envelope("transcript_observation", payload)

    def publish_transcript(self, text: str, partial: bool,
                           stable_text: str = "") -> Dict[str, Any]:
        msg = self.transcript_message(text, partial, stable_text)
        if msg.get("dropped"):
            return msg
        return self._enqueue(msg, droppable=True)

    # actions from Muse to the body --------------------------------
    def handle_message(self, msg: Dict[str, Any]) -> List[Dict[str, Any]]:
        if not isinstance(msg, dict):
            raise ProtocolError("bad_message", "message must be an object")
        kind = msg.get("type", "")
        if kind == "hello":
            return [self.handle_hello(msg)]
        self._require_session(msg)
        payload = msg.get("payload") or {}
        if kind == "heartbeat":
            ack = self._envelope("heartbeat_ack", {
                "echo_sequence": msg.get("sequence"),
                "generation": self.generation,
                "current_task": self.current_task,
                "outbound_depth": len(self._outbound),
                "dropped_observations": self.dropped_observations,
            })
            return [self._enqueue(ack)]
        if kind == "submit_action":
            prepared = self._prepare_action(msg, payload)
            if prepared.get("replies") is not None:
                return prepared["replies"]
            return [prepared["ack"]] + self.execute_prepared_action(prepared)
        if kind in ("interrupt", "supersede_task"):
            reason = payload.get("reason", kind)
            new_task = payload.get("new_task_id", "")
            disarm = payload.get("disarm", False)
            if not isinstance(reason, str) or len(reason) > 512 \
                    or not isinstance(new_task, str) or len(new_task) > 256 \
                    or not isinstance(disarm, bool):
                raise ProtocolError("bad_message", "interrupt fields are invalid")
            result = self.interrupt(reason, new_task=new_task, disarm=disarm)
            ack = self._envelope("action_ack", {
                "acknowledged": kind, "result": result,
            }, task_id=new_task or self.current_task)
            return [self._enqueue(ack)]
        if kind == "task_complete":
            with self._lock:
                done = self.current_task
                self.current_task = ""
            ack = self._envelope("action_ack",
                                 {"acknowledged": "task_complete", "task_id": done})
            return [self._enqueue(ack)]
        if kind == "session_close":
            with self._lock:
                self.closed = True
                self.authenticated = False
                self.connected = False
                self.disarmed = True
            ack = self._envelope("action_ack", {"acknowledged": "session_close"})
            return [self._enqueue(ack)]
        raise ProtocolError("bad_type", "unknown message type")

    def prepare_action(self, msg: Dict[str, Any]) -> Dict[str, Any]:
        """Validate and reserve one action without executing it.

        Transport uses this split so its read loop can receive an
        interrupt while an earlier action is still executing. The
        sequence is consumed in wire order here, and execution later
        rechecks generation and disarm state before touching the body.
        """
        if not isinstance(msg, dict) or msg.get("type") != "submit_action":
            raise ProtocolError("bad_type", "submit_action type required")
        self._require_session(msg)
        return self._prepare_action(msg, msg.get("payload") or {})

    def _prepare_action(self, msg: Dict[str, Any],
                        payload: Dict[str, Any]) -> Dict[str, Any]:
        task_id = msg.get("task_id") or payload.get("task_id") or ""
        generation = msg.get("generation")
        action_id = payload.get("action_id") or secrets.token_hex(6)
        if not isinstance(task_id, str) or len(task_id) > 256 \
                or not isinstance(action_id, str) or len(action_id) > 128:
            raise ProtocolError("bad_message", "action identity is invalid")
        if generation < self.generation:
            err = self._envelope("execution_error", {
                "action_id": action_id, "code": "stale_generation",
                "message": "action belongs to a superseded generation",
                "generation": generation, "current_generation": self.generation,
            }, task_id=task_id)
            with self._lock:
                self.actions_failed += 1
            return {"replies": [self._enqueue(err)], "ack": None}
        if self.disarmed:
            err = self._envelope("execution_error", {
                "action_id": action_id, "code": "disarmed",
                "message": "session is disarmed and hello is required",
            }, task_id=task_id)
            with self._lock:
                self.actions_failed += 1
            return {"replies": [self._enqueue(err)], "ack": None}
        try:
            action = validate_action(payload.get("action"))
        except ProtocolError as exc:
            err = self._envelope("execution_error", {
                "action_id": action_id, "code": exc.code, "message": exc.message,
            }, task_id=task_id)
            with self._lock:
                self.actions_failed += 1
            return {"replies": [self._enqueue(err)], "ack": None}
        with self._lock:
            if task_id:
                self.current_task = task_id
        ack = self._enqueue(self._envelope("action_ack", {
            "action_id": action_id, "accepted": True,
            "action_type": action["type"],
        }, task_id=task_id))
        return {"replies": None, "ack": ack, "action": action,
                "action_id": action_id, "task_id": task_id,
                "generation": generation}

    def execute_prepared_action(
            self, prepared: Dict[str, Any]) -> List[Dict[str, Any]]:
        if prepared.get("replies") is not None:
            return []
        action = prepared["action"]
        action_id = prepared["action_id"]
        task_id = prepared["task_id"]
        generation = prepared["generation"]
        with self._lock:
            blocked = ""
            if generation != self.generation:
                blocked = "stale_generation"
            elif self.disarmed or not self.authenticated or self.closed:
                blocked = "disarmed"
            elif self._expired_locked():
                self.connected = False
                self.disarmed = True
                blocked = "session_expired"
        if blocked:
            err = self._envelope("execution_error", {
                "action_id": action_id, "code": blocked,
                "message": "action was superseded before execution",
                "generation": generation,
                "current_generation": self.generation,
            }, task_id=task_id)
            with self._lock:
                self.actions_failed += 1
            return [self._enqueue(err)]
        started = time.perf_counter()
        try:
            result = self.executor(action) or {}
            if not isinstance(result, dict):
                result = {"ok": bool(result)}
        except Exception as exc:
            with self._lock:
                self.actions_failed += 1
            err = self._envelope("execution_error", {
                "action_id": action_id, "code": "execution_failed",
                "message": str(exc)[:400],
                "action_type": action["type"],
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
            }, task_id=task_id)
            return [self._enqueue(err)]
        elapsed = round((time.perf_counter() - started) * 1000, 3)
        with self._lock:
            interrupted = generation != self.generation or self.disarmed
            if interrupted:
                self.actions_failed += 1
            else:
                self.actions_executed += 1
        if interrupted:
            err = self._envelope("execution_error", {
                "action_id": action_id, "code": "interrupted",
                "message": "interrupt arrived during execution",
                "action_type": action["type"], "elapsed_ms": elapsed,
                "generation": generation,
                "current_generation": self.generation,
            }, task_id=task_id)
            return [self._enqueue(err)]
        verification: Dict[str, Any] = {"verified": None,
                                        "note": "no verifier configured"}
        if self.verifier is not None:
            try:
                checked = self.verifier(action, result)
                if isinstance(checked, dict) and checked:
                    verification = checked
            except Exception as exc:
                verification = {"verified": False,
                                "note": "verifier error: " + str(exc)[:200]}
        return [self._enqueue(self._envelope("verification_result", {
            "action_id": action_id, "action_type": action["type"],
            "result": result, "verification": verification,
            "elapsed_ms": elapsed,
        }, task_id=task_id))]

    def interrupt(self, reason: str, new_task: str = "",
                  disarm: bool = False) -> Dict[str, Any]:
        if not isinstance(reason, str) or not isinstance(new_task, str) \
                or not isinstance(disarm, bool):
            raise ProtocolError("bad_message", "interrupt fields are invalid")
        with self._lock:
            self.generation += 1
            self.interrupts += 1
            if disarm:
                self.disarmed = True
            dropped = 0
            kept = deque()
            for item in self._outbound:
                if item["type"] in ("screen_observation", "audio_observation",
                                    "transcript_observation"):
                    dropped += 1
                    self.dropped_observations += 1
                else:
                    kept.append(item)
            self._outbound = kept
            old_task = self.current_task
            self.current_task = new_task
            return {"interrupted_task": old_task, "new_task": new_task,
                    "generation": self.generation, "reason": reason,
                    "disarmed": self.disarmed,
                    "stale_observations_dropped": dropped}

    def heartbeat_alive(self) -> bool:
        with self._lock:
            if not self.authenticated or self.closed:
                return False
            if self._expired_locked():
                self.connected = False
                self.disarmed = True
                return False
            return True

    def state(self) -> Dict[str, Any]:
        alive = self.heartbeat_alive()
        with self._lock:
            return {
                "schema": SCHEMA,
                "session_id": self.session_id,
                "agent_name": self.agent_name,
                "authenticated": self.authenticated,
                "connected": self.connected,
                "disarmed": self.disarmed,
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
                "heartbeat_alive": alive,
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
    if not _finite_number(timeout_s, 0.05, 60.0) \
            or not _finite_number(poll_s, 0.001, 5.0) \
            or not _finite_number(settle_s, 0.0, 10.0) \
            or not isinstance(expect_label, str):
        raise ValueError("settle timing fields are invalid")
    started = time.perf_counter()
    deadline = started + float(timeout_s)
    polls = 0
    last_signature = None
    stable_since: Optional[float] = None
    labels: List[str] = []
    while True:
        state = check() or {}
        if not isinstance(state, dict):
            state = {}
        polls += 1
        raw_labels = state.get("labels", [])
        if not isinstance(raw_labels, (list, tuple)):
            raw_labels = []
        labels = [str(item)[:512] for item in list(raw_labels)[:200]]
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

"""Phoenix Vision published interaction controller.

Lightweight persistent controller for direct desktop interaction.
Live perception, mouse and keyboard actions, scheduling, interruption,
verification and restart recovery live here in one small layer.
Terminal interaction is not part of the normal user path.
"""

from __future__ import annotations

import heapq
import json
import math
import os
import statistics
import threading
import time
import urllib.request
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

VERSION = "5.0.11"
CURSOR_STATES = ("idle", "listening", "thinking", "working", "paused", "error", "done")
PRIORITIES = {"stop": 0, "correction": 1, "user": 2, "background": 3}
MODES = ("guide", "dry_run", "background", "drive", "full_takeover")
SCOPES = ("view", "voice", "control", "full")
KNOWN_KINDS = {
    "click", "double_click", "click_element", "type", "type_text",
    "insert_text", "key", "press_key", "hotkey", "drag", "move",
    "hover", "scroll", "point", "observe", "launch", "launch_app",
    "focus_window", "browser", "wait", "paste", "clipboard_set",
    "clipboard_get", "mouse_down", "mouse_up", "key_down", "key_up",
    "window", "assert", "verify_target", "pixel", "draw",
    "clear_overlay", "overlay", "zoom", "screenshot", "crop",
    "locate_template", "wait_change",
}
FRAME_REQUIRED_KINDS = {
    "click", "double_click", "click_element", "type", "type_text",
    "insert_text", "key", "press_key", "hotkey", "drag", "move",
    "hover", "scroll", "paste", "clipboard_set", "mouse_down",
    "key_down", "locate_template", "pixel", "overlay", "crop", "zoom",
}
DEFAULT_QUEUE_CAPACITY = 64
UPDATE_MANIFEST_URL = "https://raw.githubusercontent.com/novamailinc/PhoenixVision/main/version.json"
RELAY_URL = "https://cursor.kilomene1960.workers.dev"


def _now() -> float:
    return time.time()


def _monotonic_ms() -> float:
    return time.monotonic() * 1000.0


def _finite(value: Any, low: float, high: float) -> bool:
    return isinstance(value, (int, float)) \
        and not isinstance(value, bool) \
        and math.isfinite(float(value)) \
        and low <= float(value) <= high


def _percentile(values: List[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return round(ordered[index], 3)


@dataclass
class Action:
    name: str
    kind: str
    priority: str = "user"
    payload: Dict[str, Any] = field(default_factory=dict)
    expect: Optional[str] = None
    generation: int = 0
    queued_at: float = field(default_factory=_now)
    sequence: int = 0
    queued_monotonic_ms: float = field(default_factory=_monotonic_ms)
    frame_captured_monotonic_ms: Optional[float] = None
    frame_sequence: int = 0
    idempotency_key: str = ""
    correction_key: str = ""
    correction_attempt: int = 0
    accepted: bool = True
    duplicate: bool = False
    duplicate_record: Dict[str, Any] = field(default_factory=dict)


class Metrics:
    """Responsive timing proof kept in memory and persisted in compact form."""

    def __init__(self) -> None:
        self.action_latency_ms: List[float] = []
        self.frame_age_ms: List[float] = []
        self.interrupt_ms: List[float] = []
        self.counters: Dict[str, int] = {}

    def count(self, name: str, amount: int = 1) -> None:
        self.counters[name] = self.counters.get(name, 0) + amount

    def record(self, bucket: str, value_ms: float) -> None:
        if bucket not in ("action_latency_ms", "frame_age_ms", "interrupt_ms"):
            return
        if not _finite(value_ms, 0.0, 3600000.0):
            return
        target = getattr(self, bucket)
        target.append(round(float(value_ms), 3))
        if len(target) > 500:
            del target[: len(target) - 500]

    def snapshot(self) -> Dict[str, Any]:
        def block(values: List[float]) -> Dict[str, float]:
            return {
                "count": len(values),
                "average_ms": round(statistics.fmean(values), 3) if values else 0.0,
                "p50_ms": _percentile(values, 50),
                "p95_ms": _percentile(values, 95),
                "maximum_ms": round(max(values), 3) if values else 0.0,
            }

        return {
            "action_latency": block(self.action_latency_ms),
            "frame_age": block(self.frame_age_ms),
            "interrupt": block(self.interrupt_ms),
            "counters": dict(self.counters),
        }

    def restore(self, saved: Dict[str, Any]) -> None:
        if isinstance(saved, dict):
            counters = saved.get("counters")
            if isinstance(counters, dict):
                self.counters = {
                    str(k)[:80]: int(v)
                    for k, v in list(counters.items())[:128]
                    if _finite(v, 0.0, 1000000000.0)
                }


class CompanionCursor:
    """Visible companion cursor state shared with tray and console.

    Backed by the virtual cursor manager: the bold black arrow with
    white outline from phoenixcursor, one context per agent thread,
    background window targeting with the user cursor untouched.
    """

    def __init__(self) -> None:
        import phoenixcursor
        self.manager = phoenixcursor.CursorManager()
        self.primary = self.manager.create(agent="phoenix",
                                           context_id="primary")
        self.state = "idle"
        self.x = 0
        self.y = 0
        self.label = "Ready"
        self.changed_at = _now()

    def set(self, state: str, x: Optional[int] = None, y: Optional[int] = None, label: str = "") -> Dict[str, Any]:
        if state not in CURSOR_STATES:
            state = "error"
            label = label or "Unknown cursor state"
        self.state = state
        if _finite(x, -100000.0, 100000.0):
            self.x = int(float(x))
        if _finite(y, -100000.0, 100000.0):
            self.y = int(float(y))
        if label:
            self.label = label
        self.changed_at = _now()
        self.primary.set_state(state, self.label)
        if x is not None and y is not None:
            self.primary.move_to(self.x, self.y)
        return self.snapshot()

    def snapshot(self) -> Dict[str, Any]:
        return {"state": self.state, "x": self.x, "y": self.y,
                "label": self.label, "changed_at": self.changed_at,
                "virtual_cursor": self.manager.snapshot()}


class PersistentController:
    """One lightweight controller that survives restart safely.

    Armed control never survives restart. Settings, metrics, generation,
    last instruction and recovery facts persist. The user arms again after
    restart, so a crash or reboot can never resume control silently.
    """

    def __init__(
        self,
        state_path: Path,
        executor: Optional[Callable[[Action], Dict[str, Any]]] = None,
        observer: Optional[Callable[[], List[str]]] = None,
        frame_age_limit_ms: float = 750.0,
        queue_capacity: int = DEFAULT_QUEUE_CAPACITY,
        frame_age_source: Optional[Callable[[], Any]] = None,
    ) -> None:
        self.state_path = Path(state_path)
        self.executor = executor or (lambda action: {"ok": True, "action": action.name})
        self.observer = observer or (lambda: [])
        if not _finite(frame_age_limit_ms, 1.0, 60000.0):
            raise ValueError("frame age limit is invalid")
        if isinstance(queue_capacity, bool) \
                or not isinstance(queue_capacity, int) \
                or not 1 <= queue_capacity <= 1024:
            raise ValueError("queue capacity is invalid")
        self.frame_age_limit_ms = float(frame_age_limit_ms)
        self.queue_capacity = queue_capacity
        self.frame_age_source = frame_age_source
        self.lock = threading.RLock()
        self.queue: List[Any] = []
        self.sequence = 0
        self.generation = 0
        self.mode = "guide"
        self.armed = False
        self.armed_scope = "view"
        self.full_takeover = False
        self.last_instruction = ""
        self.last_result: Dict[str, Any] = {}
        self.workers: Dict[str, Dict[str, Any]] = {}
        self.metrics = Metrics()
        self.cursor = CompanionCursor()
        self.recovered = False
        self.recovery_note = ""
        self.started_at = _now()
        self.latest_frame_captured_monotonic_ms: Optional[float] = None
        self.latest_frame_sequence = 0
        self._correction_keys: set = set()
        self._correction_order: deque = deque(maxlen=256)
        self._executed_records: Dict[str, Dict[str, Any]] = {}
        self._executed_order: deque = deque()
        self._executing_keys: set = set()
        self._held_reported_sequence = 0
        self._load()

    def _load(self) -> None:
        if not self.state_path.exists():
            return
        try:
            saved = json.loads(self.state_path.read_text(encoding="utf-8"))
        except Exception:
            self.recovery_note = "Saved state could not be read, so Phoenix Vision started clean and disarmed."
            self.recovered = True
            return
        if not isinstance(saved, dict):
            self.recovery_note = "Saved state was invalid, so Phoenix Vision started clean and disarmed."
            self.recovered = True
            return
        generation = saved.get("generation", 0)
        self.generation = generation if isinstance(generation, int) \
            and not isinstance(generation, bool) and generation >= 0 else 0
        sequence = saved.get("sequence", 0)
        self.sequence = sequence if isinstance(sequence, int) \
            and not isinstance(sequence, bool) and sequence >= 0 else 0
        mode = saved.get("mode", "guide")
        self.mode = mode if mode in MODES else "guide"
        instruction = saved.get("last_instruction", "")
        self.last_instruction = instruction[:20000] if isinstance(instruction, str) else ""
        self.last_result = saved.get("last_result") if isinstance(saved.get("last_result"), dict) else {}
        self.metrics.restore(saved.get("metrics", {}))
        for key in saved.get("correction_keys", [])[-256:] \
                if isinstance(saved.get("correction_keys"), list) else []:
            if isinstance(key, str) and key:
                self._remember_correction(key)
        raw_executed = saved.get("executed_records", [])
        if isinstance(raw_executed, list):
            for item in raw_executed[-512:]:
                if not isinstance(item, dict):
                    continue
                key = item.get("idempotency_key")
                if not isinstance(key, str) or not key or len(key) > 256:
                    continue
                record = {
                    "idempotency_key": key,
                    "action": str(item.get("action", ""))[:256],
                    "kind": str(item.get("kind", ""))[:80],
                    "sequence": item.get("sequence")
                    if isinstance(item.get("sequence"), int)
                    and not isinstance(item.get("sequence"), bool) else 0,
                    "status": str(item.get("status", "executed"))[:40],
                    "ok": bool(item.get("ok")) if "ok" in item else None,
                    "recorded_at": item.get("recorded_at")
                    if isinstance(item.get("recorded_at"), (int, float))
                    and not isinstance(item.get("recorded_at"), bool)
                    else 0,
                }
                self._remember_executed(key, record)
        raw_queue = saved.get("queue", [])
        if isinstance(raw_queue, list):
            for item in raw_queue[:self.queue_capacity]:
                if not isinstance(item, dict):
                    continue
                name = item.get("name")
                kind = item.get("kind")
                priority = item.get("priority", "user")
                payload = item.get("payload", {})
                expect = item.get("expect")
                if not isinstance(name, str) or not name \
                        or kind not in KNOWN_KINDS \
                        or priority not in PRIORITIES \
                        or not isinstance(payload, dict) \
                        or (expect is not None and not isinstance(expect, str)):
                    continue
                self.sequence += 1
                action = Action(
                    name=name[:256], kind=kind, priority=priority,
                    payload=dict(payload), expect=expect,
                    generation=self.generation, sequence=self.sequence,
                    idempotency_key=str(item.get("idempotency_key", ""))[:256],
                    correction_key=str(item.get("correction_key", ""))[:256],
                    correction_attempt=1 if item.get("correction_key") else 0,
                )
                heapq.heappush(self.queue, (
                    PRIORITIES[action.priority], action.sequence, action))
        was_armed = bool(saved.get("armed"))
        self.armed = False
        self.full_takeover = False
        self.armed_scope = "view"
        self.recovered = True
        self.recovery_note = (
            "Recovered after restart. Control stayed disarmed until armed again."
            if was_armed
            else "Recovered saved state after restart."
        )
        self.cursor.set("paused", label="Recovered and waiting")

    def _remember_correction(self, key: str) -> bool:
        if key in self._correction_keys:
            return False
        if len(self._correction_order) >= 256:
            oldest = self._correction_order.popleft()
            self._correction_keys.discard(oldest)
        self._correction_order.append(key)
        self._correction_keys.add(key)
        return True

    def _remember_executed(
            self, key: str, record: Dict[str, Any]) -> None:
        if key not in self._executed_records:
            self._executed_order.append(key)
            while len(self._executed_order) > 512:
                oldest = self._executed_order.popleft()
                if oldest != key:
                    self._executed_records.pop(oldest, None)
        self._executed_records[key] = dict(record)

    def executed_record(self, key: str) -> Optional[Dict[str, Any]]:
        with self.lock:
            record = self._executed_records.get(key)
            return dict(record) if record else None

    def save(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        with self.lock:
            queued = [
                {
                    "name": action.name, "kind": action.kind,
                    "priority": action.priority, "payload": action.payload,
                    "expect": action.expect,
                    "idempotency_key": action.idempotency_key,
                    "correction_key": action.correction_key,
                }
                for _priority, _sequence, action in sorted(self.queue)
            ]
            payload = {
                "version": VERSION,
                "generation": self.generation,
                "sequence": self.sequence,
                "mode": self.mode,
                "armed": self.armed,
                "armed_scope": self.armed_scope,
                "full_takeover": self.full_takeover,
                "last_instruction": self.last_instruction,
                "last_result": self.last_result,
                "metrics": self.metrics.snapshot(),
                "cursor": self.cursor.snapshot(),
                "queue": queued,
                "correction_keys": list(self._correction_order),
                "executed_records": [
                    dict(self._executed_records[key])
                    for key in self._executed_order
                    if key in self._executed_records
                ],
                "saved_at": _now(),
            }
        temporary = self.state_path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(payload, indent=2, default=str), encoding="utf-8")
        os.replace(temporary, self.state_path)

    def heartbeat(self, worker: str, detail: str = "") -> Dict[str, Any]:
        if not isinstance(worker, str) or not worker.strip() \
                or len(worker) > 128 or not isinstance(detail, str):
            raise ValueError("heartbeat fields are invalid")
        with self.lock:
            if worker not in self.workers and len(self.workers) >= 64:
                oldest = min(self.workers,
                             key=lambda name: self.workers[name]["seen_at"])
                self.workers.pop(oldest, None)
            self.workers[worker] = {
                "seen_at": _now(), "detail": detail[:256]}
            return self.health()

    def note_frame(self, captured_monotonic_ms: Optional[float] = None,
                   sequence: int = 0) -> Dict[str, Any]:
        """Record measured sight time from the capture path."""
        now = _monotonic_ms()
        if captured_monotonic_ms is None:
            captured = now
        elif not _finite(captured_monotonic_ms, 0.0, now):
            raise ValueError("frame capture time is invalid")
        else:
            captured = float(captured_monotonic_ms)
        if isinstance(sequence, bool) or not isinstance(sequence, int) \
                or sequence < 0:
            raise ValueError("frame sequence is invalid")
        with self.lock:
            if self.latest_frame_captured_monotonic_ms is not None \
                    and captured < self.latest_frame_captured_monotonic_ms:
                return {"ok": True, "stale": True,
                        "frame_age_ms": round(now - captured, 3)}
            self.latest_frame_captured_monotonic_ms = captured
            if sequence:
                self.latest_frame_sequence = sequence
            return {"ok": True, "stale": False,
                    "frame_age_ms": round(now - captured, 3),
                    "frame_sequence": self.latest_frame_sequence}

    def _source_frame_age(self) -> Optional[float]:
        if self.frame_age_source is None:
            return None
        try:
            value = self.frame_age_source()
        except Exception:
            return math.inf
        if isinstance(value, dict):
            captured = value.get("captured_monotonic_ms")
            if _finite(captured, 0.0, _monotonic_ms()):
                return _monotonic_ms() - float(captured)
            value = value.get("frame_age_ms")
        if _finite(value, 0.0, 3600000.0):
            return float(value)
        return math.inf

    def measured_frame_age_ms(
            self, action: Optional[Action] = None,
            supplied_frame_age_ms: float = 0.0) -> Optional[float]:
        """Measured age is the oldest credible sight evidence.

        A supplied age can only raise the measured age, never lower
        it below the capture stamp, source age or queue wait for an
        action stamped at schedule time.
        """
        ages: List[float] = []
        source_age = self._source_frame_age()
        if source_age is not None:
            ages.append(source_age)
        now = _monotonic_ms()
        if action is not None and action.frame_captured_monotonic_ms is not None:
            captured = action.frame_captured_monotonic_ms
            if not _finite(captured, 0.0, now):
                return math.inf
            ages.append(now - float(captured))
            ages.append(max(0.0, now - action.queued_monotonic_ms))
        elif action is None and self.latest_frame_captured_monotonic_ms is not None:
            ages.append(now - self.latest_frame_captured_monotonic_ms)
        if isinstance(supplied_frame_age_ms, bool) \
                or not isinstance(supplied_frame_age_ms, (int, float)) \
                or not math.isfinite(float(supplied_frame_age_ms)) \
                or float(supplied_frame_age_ms) < 0:
            return math.inf
        if supplied_frame_age_ms and ages:
            # A caller supplied age may only make measured sight
            # older. It can never create sight evidence where the
            # capture path recorded none, so a direct published
            # click cannot claim a fresh frame that never existed.
            if not _finite(supplied_frame_age_ms, 0.0, 3600000.0):
                return math.inf
            ages.append(float(supplied_frame_age_ms))
        return max(ages) if ages else None

    def health(self) -> Dict[str, Any]:
        now = _now()
        with self.lock:
            workers = {
                name: {"age_seconds": round(now - info["seen_at"], 3),
                       "detail": info.get("detail", ""),
                       "alive": now - info["seen_at"] < 15}
                for name, info in self.workers.items()
            }
            held = bool(self.queue and self.mode in ("guide", "dry_run"))
            held_action = None
            if held:
                action = min(self.queue)[2]
                held_action = {"name": action.name, "kind": action.kind,
                               "sequence": action.sequence,
                               "held_by_mode": self.mode}
            frame_age = self.measured_frame_age_ms()
            return {
                "ok": True,
                "version": VERSION,
                "uptime_seconds": round(now - self.started_at, 3),
                "armed": self.armed,
                "armed_scope": self.armed_scope,
                "full_takeover": self.full_takeover,
                "mode": self.mode,
                "generation": self.generation,
                "queue_depth": len(self.queue),
                "queue_capacity": self.queue_capacity,
                "held_depth": len(self.queue) if held else 0,
                "executed_records": len(self._executed_records),
                "held_action": held_action,
                "frame_age_ms": round(frame_age, 3)
                if frame_age is not None and math.isfinite(frame_age) else None,
                "frame_sequence": self.latest_frame_sequence,
                "workers": workers,
                "cursor": self.cursor.snapshot(),
                "recovered": self.recovered,
                "recovery_note": self.recovery_note,
            }

    def arm(self, scope: str = "full", full_takeover: bool = False,
            mode: str = "drive") -> Dict[str, Any]:
        if scope not in SCOPES or mode not in MODES \
                or not isinstance(full_takeover, bool):
            raise ValueError("arm scope, mode or takeover flag is invalid")
        if full_takeover and scope != "full":
            raise ValueError("full takeover needs full scope")
        if scope in ("view", "voice"):
            mode = "guide"
            full_takeover = False
        if mode in ("guide", "dry_run"):
            full_takeover = False
        with self.lock:
            self.armed = True
            self.armed_scope = scope
            self.full_takeover = full_takeover
            self.mode = mode
            self.cursor.set("listening", label="Listening")
            self.save()
            return self.health()

    def disarm(self, reason: str = "Stopped by user") -> Dict[str, Any]:
        return self.interrupt(reason, disarm=True)

    def interrupt(self, reason: str = "Interrupted",
                  disarm: bool = False) -> Dict[str, Any]:
        if not isinstance(reason, str) or not isinstance(disarm, bool):
            raise ValueError("interrupt fields are invalid")
        started = time.perf_counter()
        with self.lock:
            self.generation += 1
            dropped = len(self.queue)
            self.queue.clear()
            self._held_reported_sequence = 0
            if disarm:
                self.armed = False
                self.full_takeover = False
                self.armed_scope = "view"
            self.metrics.count("interrupts")
            self.metrics.count("actions_dropped_on_interrupt", dropped)
            self.metrics.record(
                "interrupt_ms", (time.perf_counter() - started) * 1000.0)
            self.cursor.set("paused", label=reason[:256])
            self.save()
            return {"ok": True, "reason": reason, "dropped": dropped,
                    "generation": self.generation, "armed": self.armed}

    def instruction(self, text: str) -> Dict[str, Any]:
        if not isinstance(text, str) or len(text) > 20000:
            raise ValueError("instruction text is invalid")
        with self.lock:
            self.last_instruction = text.strip()
            lowered = self.last_instruction.lower().strip(".!")
            if lowered in {"stop", "cancel", "pause", "phoenix stop",
                           "stop phoenix", "emergency stop"}:
                return self.interrupt("Voice stop received", disarm=True)
            self.cursor.set("thinking", label="Understanding instruction")
            self.save()
            return {"ok": True, "instruction": self.last_instruction,
                    "generation": self.generation}

    def schedule(
        self,
        name: str,
        kind: str,
        priority: str = "user",
        payload: Optional[Dict[str, Any]] = None,
        expect: Optional[str] = None,
        correction_key: str = "",
        frame_captured_monotonic_ms: Optional[float] = None,
    ) -> Action:
        if not isinstance(name, str) or not name.strip() or len(name) > 256:
            raise ValueError("action name is invalid")
        kind_value = kind.lower().strip() if isinstance(kind, str) else ""
        if kind_value not in KNOWN_KINDS:
            raise ValueError("action kind is not supported")
        if priority not in PRIORITIES:
            priority = "user"
        if payload is None:
            payload = {}
        if not isinstance(payload, dict):
            raise ValueError("action payload must be an object")
        if expect is not None and (not isinstance(expect, str)
                                   or len(expect) > 512):
            raise ValueError("expected label is invalid")
        clean_payload = dict(payload)
        clean_payload.pop("correction_attempt", None)
        idempotency_key = clean_payload.get("idempotency_key", "")
        if not isinstance(idempotency_key, str) \
                or len(idempotency_key) > 256:
            raise ValueError("idempotency key is invalid")
        with self.lock:
            if idempotency_key and not correction_key:
                record = self._executed_records.get(idempotency_key)
                if record is not None or \
                        idempotency_key in self._executing_keys:
                    self.metrics.count("duplicate_actions_ignored")
                    duplicate = Action(
                        name=name.strip(), kind=kind_value,
                        priority=priority, payload=clean_payload,
                        expect=expect, generation=self.generation,
                        sequence=int((record or {}).get("sequence", 0)),
                        idempotency_key=idempotency_key,
                        accepted=False, duplicate=True,
                        duplicate_record=dict(record or {
                            "idempotency_key": idempotency_key,
                            "status": "executing",
                        }))
                    self.save()
                    return duplicate
                for _priority, _sequence, queued in self.queue:
                    if queued.idempotency_key == idempotency_key:
                        self.metrics.count("duplicate_actions_ignored")
                        return queued
            self.sequence += 1
            now = _monotonic_ms()
            captured: Optional[float] = None
            candidates = []
            if self.latest_frame_captured_monotonic_ms is not None:
                candidates.append(self.latest_frame_captured_monotonic_ms)
            source_age = self._source_frame_age()
            if source_age is not None and math.isfinite(source_age):
                candidates.append(now - source_age)
            # Payload capture claims are not measurement. Only the
            # capture path note or configured source stamps an action.
            if frame_captured_monotonic_ms is not None:
                captured = float(frame_captured_monotonic_ms) \
                    if _finite(frame_captured_monotonic_ms, 0.0, now) else None
            elif candidates:
                captured = min(candidates)
            action = Action(
                name=name.strip(),
                kind=kind_value,
                priority=priority,
                payload=clean_payload,
                expect=expect,
                generation=self.generation,
                sequence=self.sequence,
                queued_monotonic_ms=now,
                frame_captured_monotonic_ms=captured,
                frame_sequence=self.latest_frame_sequence,
                idempotency_key=idempotency_key,
                correction_key=correction_key,
                correction_attempt=1 if correction_key else 0,
            )
            if len(self.queue) >= self.queue_capacity:
                worst = max(self.queue,
                            key=lambda item: (item[0], item[1] * -1))
                if PRIORITIES[priority] < worst[0]:
                    self.queue.remove(worst)
                    heapq.heapify(self.queue)
                    self.metrics.count("actions_evicted_queue_full")
                else:
                    action.accepted = False
                    self.metrics.count("actions_dropped_queue_full")
                    self.save()
                    return action
            heapq.heappush(self.queue, (
                PRIORITIES[action.priority], action.sequence, action))
            self.metrics.count("actions_scheduled")
            self.save()
            return action

    def run_next(self, frame_age_ms: float = 0.0) -> Dict[str, Any]:
        # Queue checks happen under the lock. Execution and observation
        # happen outside it, so voice stop, barge in and tray emergency
        # stop can interrupt immediately instead of waiting for a long
        # desktop action to finish first.
        with self.lock:
            if not self.queue:
                return {"ok": True, "idle": True, "queue_depth": 0}
            _priority, _sequence, action = min(self.queue)
            if action.generation != self.generation:
                heapq.heappop(self.queue)
                self.metrics.count("stale_generation_actions_dropped")
                self.save()
                return {"ok": True, "dropped_stale": action.name,
                        "queue_depth": len(self.queue)}
            if self.mode in ("guide", "dry_run"):
                if self._held_reported_sequence != action.sequence:
                    self._held_reported_sequence = action.sequence
                    self.metrics.count("guide_mode_actions_held")
                self.cursor.set("paused", label="Guide mode held the action")
                self.save()
                return {"ok": True, "held_by_mode": self.mode,
                        "held": True, "action": action.name,
                        "kind": action.kind,
                        "queue_depth": len(self.queue),
                        "held_depth": len(self.queue)}
            measured_age = self.measured_frame_age_ms(action, frame_age_ms)
            if measured_age is not None and math.isfinite(measured_age):
                self.metrics.record("frame_age_ms", measured_age)
            if not self.armed or self.armed_scope not in ("control", "full"):
                heapq.heappop(self.queue)
                self.metrics.count("disarmed_actions_refused")
                self.save()
                return {"ok": False, "refused": "disarmed",
                        "action": action.name,
                        "queue_depth": len(self.queue)}
            if action.kind in FRAME_REQUIRED_KINDS and (
                    measured_age is None
                    or measured_age > self.frame_age_limit_ms):
                heapq.heappop(self.queue)
                self.metrics.count("stale_frame_actions_refused")
                self.cursor.set(
                    "error", label="Sight was too old for a precise action")
                self.save()
                return {"ok": False, "refused": "stale_frame",
                        "action": action.name,
                        "frame_age_ms": round(measured_age, 3)
                        if measured_age is not None
                        and math.isfinite(measured_age) else None,
                        "queue_depth": len(self.queue)}
            heapq.heappop(self.queue)
            payload = action.payload
            if action.idempotency_key:
                # Claim before execution and persist the claim. A
                # retry, a reconnect replay or a restart after an
                # uncertain outcome must never execute the same
                # command twice. Refusals above do not claim, so a
                # command refused while disarmed or stale can still
                # run once when it is properly armed with fresh sight.
                self._executing_keys.add(action.idempotency_key)
                self._remember_executed(action.idempotency_key, {
                    "idempotency_key": action.idempotency_key,
                    "action": action.name,
                    "kind": action.kind,
                    "sequence": action.sequence,
                    "status": "executing",
                    "ok": None,
                    "recorded_at": _now(),
                })
                self.save()
            self.cursor.set("working", payload.get("x"), payload.get("y"),
                            label=action.name)
        started = time.perf_counter()
        try:
            result = self.executor(action) or {}
            if not isinstance(result, dict):
                result = {"ok": bool(result)}
        except Exception as exc:
            result = {"ok": False, "error": str(exc)[:400]}
        latency = (time.perf_counter() - started) * 1000.0
        labels: List[str] = []
        if action.expect:
            try:
                observed = self.observer()
                if isinstance(observed, (list, tuple)):
                    labels = [str(item)[:512]
                              for item in list(observed)[:200]]
            except Exception:
                labels = []
        with self.lock:
            self.metrics.record("action_latency_ms", latency)
            if action.idempotency_key:
                self._executing_keys.discard(action.idempotency_key)
                self._remember_executed(action.idempotency_key, {
                    "idempotency_key": action.idempotency_key,
                    "action": action.name,
                    "kind": action.kind,
                    "sequence": action.sequence,
                    "status": "executed",
                    "ok": bool(result.get("ok", True)),
                    "recorded_at": _now(),
                })
            if action.generation != self.generation:
                self.metrics.count("actions_interrupted_during_execution")
                self.cursor.set("paused", label="Interrupted during " + action.name)
                self.last_result = {
                    "action": action.name,
                    "kind": action.kind,
                    "ok": False,
                    "interrupted": True,
                    "verified": None,
                    "correction_queued": None,
                    "latency_ms": round(latency, 3),
                    "frame_age_ms": round(measured_age, 3)
                    if measured_age is not None
                    and math.isfinite(measured_age) else None,
                    "result": result,
                }
                self.metrics.count("actions_executed")
                self.save()
                return dict(self.last_result, queue_depth=len(self.queue))
            verified = None
            correction = None
            if action.expect:
                verified = action.expect in labels
                if verified:
                    self.metrics.count("verifications_passed")
                else:
                    self.metrics.count("verifications_failed")
                    if action.correction_key:
                        self.metrics.count("corrections_exhausted")
                    else:
                        key = "correction %d %d" % (
                            action.generation, action.sequence)
                        if self._remember_correction(key):
                            retry_payload = dict(payload)
                            retry_payload["correction_attempt"] = 1
                            queued = self.schedule(
                                action.name, action.kind,
                                priority="correction",
                                payload=retry_payload,
                                expect=action.expect,
                                correction_key=key,
                                frame_captured_monotonic_ms=(
                                    _monotonic_ms() - measured_age
                                    if measured_age is not None
                                    and math.isfinite(measured_age)
                                    else action.frame_captured_monotonic_ms))
                            if queued.accepted:
                                correction = queued.name
                            else:
                                self.metrics.count("corrections_dropped_queue_full")
                        else:
                            self.metrics.count("duplicate_corrections_ignored")
            ok = bool(result.get("ok", True)) and verified is not False
            self.cursor.set("done" if ok else "error", label=action.name)
            self.last_result = {
                "action": action.name,
                "kind": action.kind,
                "ok": ok,
                "verified": verified,
                "correction_queued": correction,
                "latency_ms": round(latency, 3),
                "frame_age_ms": round(measured_age, 3)
                if measured_age is not None
                and math.isfinite(measured_age) else None,
                "result": result,
            }
            self.metrics.count("actions_executed")
            self.save()
            return dict(self.last_result, queue_depth=len(self.queue))

    def drain(self, limit: int = 100,
              frame_age_ms: float = 0.0) -> List[Dict[str, Any]]:
        if isinstance(limit, bool) or not isinstance(limit, int) \
                or not 0 <= limit <= 1000:
            raise ValueError("drain limit is invalid")
        results = []
        for _ in range(limit):
            result = self.run_next(frame_age_ms=frame_age_ms)
            if result.get("idle"):
                break
            results.append(result)
            if result.get("held"):
                break
            if result.get("correction_queued"):
                follow = self.run_next(frame_age_ms=frame_age_ms)
                if not follow.get("idle"):
                    results.append(follow)
                break
        return results

    def tray_payload(self) -> Dict[str, Any]:
        health = self.health()
        state = "armed" if self.armed else "disarmed"
        return {
            "title": "Phoenix Vision",
            "state": state,
            "tooltip": "Phoenix Vision " + state + ". " + self.cursor.label,
            "cursor": self.cursor.snapshot(),
            "menu": ["Open Phoenix Vision", "Give full access", "Emergency stop", "Check for updates", "Quit Phoenix Vision"],
            "health": health,
        }

    def snapshot(self) -> Dict[str, Any]:
        return {
            "health": self.health(),
            "metrics": self.metrics.snapshot(),
            "last_instruction": self.last_instruction,
            "last_result": self.last_result,
            "tray": self.tray_payload(),
        }


def check_for_update(
    current: str = VERSION,
    fetcher: Optional[Callable[[str], Dict[str, Any]]] = None,
    manifest_url: str = UPDATE_MANIFEST_URL,
) -> Dict[str, Any]:
    """Check only. Installing an update always needs user consent."""

    def default_fetch(url: str) -> Dict[str, Any]:
        request = urllib.request.Request(url, headers={"User-Agent": "PhoenixVision/" + VERSION})
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.loads(response.read().decode("utf-8"))

    try:
        manifest = (fetcher or default_fetch)(manifest_url)
    except Exception as exc:
        return {"ok": False, "current": current, "error": str(exc), "update_available": False}
    latest = str(manifest.get("version", "")).strip()

    def version_key(value: str) -> tuple:
        parts = []
        for piece in value.split("."):
            digits = "".join(ch for ch in piece if ch.isdigit())
            parts.append(int(digits) if digits else 0)
        return tuple(parts)

    return {
        "ok": bool(latest),
        "current": current,
        "latest": latest,
        "update_available": bool(
            latest and version_key(latest) > version_key(current)),
        "download_url": manifest.get("download_url", ""),
        "notes": manifest.get("notes", ""),
        "install_requires_consent": True,
    }


def relay_health(
    fetcher: Optional[Callable[[str], Dict[str, Any]]] = None,
    relay_url: str = RELAY_URL,
) -> Dict[str, Any]:
    def default_fetch(url: str) -> Dict[str, Any]:
        request = urllib.request.Request(url + "/health", headers={"User-Agent": "PhoenixVision/" + VERSION})
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.loads(response.read().decode("utf-8"))

    started = time.perf_counter()
    try:
        payload = (fetcher or default_fetch)(relay_url)
    except Exception as exc:
        return {"ok": False, "relay": relay_url, "error": str(exc), "latency_ms": round((time.perf_counter() - started) * 1000.0, 3)}
    return {
        "ok": bool(payload.get("ok", True)),
        "relay": relay_url,
        "latency_ms": round((time.perf_counter() - started) * 1000.0, 3),
        "detail": payload,
    }

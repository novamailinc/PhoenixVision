#!/usr/bin/env python3
"""Concurrent model and execution layer for Phoenix Vision.

Live sight, live hearing, model reasoning, safety checks, desktop actions
and result observation run as separate asynchronous workers. They exchange
bounded timestamped events. Visual input is latest state, never a growing
backlog of stale frames. An action can execute while the model is still
reasoning about newer sight and speech, and a newer instruction or barge
in can cancel queued work without waiting for the current task to finish.

The runtime is transport neutral. The Windows bridge supplies direct
desktop capture, microphone events, mouse and keyboard execution,
Playwright browser actions, companion cursor state and relay events. The
shipped path always uses the real desktop. No terminal interaction is part
of the control path.
"""

from __future__ import annotations

import asyncio
import heapq
import inspect
import itertools
import json
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Deque, Dict, Iterable, List, Optional, Sequence, Tuple


PRIORITY_STOP = 0
PRIORITY_CORRECTION = 10
PRIORITY_USER = 20
PRIORITY_NORMAL = 50
PRIORITY_BACKGROUND = 80

RISKY_TYPES = {
    "clipboard_get",
    "launch_app",
    "delete",
    "send",
    "pay",
    "buy",
    "submit",
    "erase",
    "remove",
    "install",
    "uninstall",
    "format",
    "transfer",
    "post",
    "publish",
}
REVERSIBLE_TYPES = {
    "move",
    "hover",
    "point",
    "scroll",
    "focus_window",
    "browser",
    "wait",
    "wait_change",
    "pixel",
    "verify_target",
    "assert",
    "draw",
    "clear_overlay",
    "overlay",
}
STOP_WORDS = ("stop phoenix", "phoenix stop", "cancel phoenix", "pause phoenix")
DIRECTION_WORDS = ("no wait", "wait no", "instead", "scratch that", "forget that", "change of plan")


def monotonic_ms() -> float:
    return time.monotonic() * 1000.0


@dataclass
class Event:
    kind: str
    payload: Dict[str, Any] = field(default_factory=dict)
    source: str = "runtime"
    priority: int = PRIORITY_NORMAL
    generation: int = 0
    instruction_id: str = ""
    sequence: int = 0
    created_monotonic_ms: float = field(default_factory=monotonic_ms)
    created_epoch: float = field(default_factory=time.time)
    captured_monotonic_ms: Optional[float] = None
    deadline_monotonic_ms: Optional[float] = None

    def age_ms(self, now_ms: Optional[float] = None) -> float:
        base = self.captured_monotonic_ms
        if base is None:
            base = self.created_monotonic_ms
        return max(0.0, (monotonic_ms() if now_ms is None else now_ms) - base)

    def expired(self, now_ms: Optional[float] = None) -> bool:
        return self.deadline_monotonic_ms is not None and (
            monotonic_ms() if now_ms is None else now_ms
        ) > self.deadline_monotonic_ms

    def as_dict(self) -> Dict[str, Any]:
        return {
            "kind": self.kind,
            "payload": dict(self.payload),
            "source": self.source,
            "priority": self.priority,
            "generation": self.generation,
            "instruction_id": self.instruction_id,
            "sequence": self.sequence,
            "created_epoch": self.created_epoch,
            "age_ms": round(self.age_ms(), 3),
        }


class BoundedEventQueue:
    """Bounded asyncio queue with explicit stale event policy.

    Policy latest keeps only newest events and discards obsolete
    intermediate events. Policy priority discards the lowest priority old
    event when full. Policy fifo discards oldest. Every discard is counted
    and a compact timing summary is retained, so transition timing survives
    even when intermediate frames do not.
    """

    def __init__(self, name: str, capacity: int, policy: str = "latest") -> None:
        if capacity < 1:
            raise ValueError("queue capacity must be positive")
        if policy not in ("latest", "priority", "fifo"):
            raise ValueError("unknown queue policy")
        self.name = name
        self.capacity = capacity
        self.policy = policy
        self.items: Deque[Event] = deque()
        self.condition = asyncio.Condition()
        self.offered = 0
        self.accepted = 0
        self.discarded = 0
        self.discarded_stale = 0
        self.expired = 0
        self.max_depth = 0
        self.max_age_ms = 0.0
        self.discard_summaries: Deque[Dict[str, Any]] = deque(maxlen=64)
        self.closed = False

    async def put(self, event: Event) -> bool:
        async with self.condition:
            self.offered += 1
            if self.closed:
                self._record_discard(event, "closed")
                return False
            if event.expired():
                self.expired += 1
                self._record_discard(event, "expired")
                return False
            while len(self.items) >= self.capacity:
                victim = self._choose_victim(event)
                if victim is None:
                    self._record_discard(event, "full")
                    return False
                self.items.remove(victim)
                self._record_discard(victim, "obsolete" if self.policy == "latest" else "backpressure")
            self.items.append(event)
            self.accepted += 1
            self.max_depth = max(self.max_depth, len(self.items))
            self.condition.notify_all()
            return True

    def _choose_victim(self, incoming: Event) -> Optional[Event]:
        if not self.items:
            return None
        if self.policy == "priority":
            victim = max(self.items, key=lambda item: (item.priority, item.created_monotonic_ms))
            if incoming.priority > victim.priority:
                return None
            return victim
        return self.items[0]

    def _record_discard(self, event: Event, reason: str) -> None:
        self.discarded += 1
        if reason in ("obsolete", "expired"):
            self.discarded_stale += 1
        self.discard_summaries.append(
            {
                "kind": event.kind,
                "sequence": event.sequence,
                "generation": event.generation,
                "reason": reason,
                "age_ms": round(event.age_ms(), 3),
                "created_epoch": event.created_epoch,
            }
        )

    async def get(self) -> Event:
        async with self.condition:
            while not self.items and not self.closed:
                await self.condition.wait()
            if not self.items:
                raise asyncio.CancelledError()
            event = self.items.popleft()
            self.max_age_ms = max(self.max_age_ms, event.age_ms())
            return event

    async def drain_latest(self) -> Tuple[Event, int]:
        """Wait for one event, then discard all older queued peers."""
        first = await self.get()
        async with self.condition:
            skipped = 0
            while self.items:
                older = self.items.popleft()
                if older.created_monotonic_ms >= first.created_monotonic_ms:
                    self._record_discard(first, "coalesced")
                    first = older
                else:
                    self._record_discard(older, "coalesced")
                skipped += 1
            return first, skipped

    async def drain_available_latest(self) -> Optional[Event]:
        async with self.condition:
            if not self.items:
                return None
            latest = self.items.pop()
            while self.items:
                self._record_discard(self.items.popleft(), "coalesced")
            self.max_age_ms = max(self.max_age_ms, latest.age_ms())
            return latest

    async def clear(self, reason: str = "cleared", keep_priority_at_most: Optional[int] = None) -> int:
        async with self.condition:
            kept: Deque[Event] = deque()
            removed = 0
            while self.items:
                event = self.items.popleft()
                if keep_priority_at_most is not None and event.priority <= keep_priority_at_most:
                    kept.append(event)
                else:
                    self._record_discard(event, reason)
                    removed += 1
            self.items = kept
            self.condition.notify_all()
            return removed

    async def close(self) -> None:
        async with self.condition:
            self.closed = True
            self.condition.notify_all()

    def qsize(self) -> int:
        return len(self.items)

    def state(self) -> Dict[str, Any]:
        ages = [event.age_ms() for event in self.items]
        return {
            "name": self.name,
            "capacity": self.capacity,
            "policy": self.policy,
            "depth": len(self.items),
            "max_depth": self.max_depth,
            "offered": self.offered,
            "accepted": self.accepted,
            "discarded": self.discarded,
            "discarded_stale": self.discarded_stale,
            "expired": self.expired,
            "oldest_age_ms": round(max(ages), 3) if ages else 0,
            "max_consumed_age_ms": round(self.max_age_ms, 3),
            "recent_discards": list(self.discard_summaries)[-8:],
        }


class LatestVisualState:
    """Latest sight plus compact before transition result timing."""

    def __init__(self, history_capacity: int = 128) -> None:
        self.latest: Optional[Event] = None
        self.before: Optional[Dict[str, Any]] = None
        self.transition: List[Dict[str, Any]] = []
        self.result: Optional[Dict[str, Any]] = None
        self.history: Deque[Dict[str, Any]] = deque(maxlen=history_capacity)
        self.frames_seen = 0
        self.transitions_seen = 0
        self.lock = threading.RLock()

    def update(self, event: Event) -> Dict[str, Any]:
        with self.lock:
            previous = self.latest
            self.latest = event
            self.frames_seen += 1
            summary = self._summary(event)
            phase = str(event.payload.get("phase", "live"))
            if phase == "before":
                self.before = summary
                self.transition = []
                self.result = None
            elif phase == "transition":
                self.transition.append(summary)
                self.transitions_seen += 1
            elif phase == "result":
                self.result = summary
            self.history.append(summary)
            changed = bool(event.payload.get("changed", True))
            if previous is not None and event.payload.get("signature") == previous.payload.get("signature"):
                changed = False
            return {"summary": summary, "changed": changed, "previous_sequence": previous.sequence if previous else 0}

    @staticmethod
    def _summary(event: Event) -> Dict[str, Any]:
        payload = event.payload
        return {
            "sequence": event.sequence,
            "captured_epoch": payload.get("captured_epoch", event.created_epoch),
            "age_ms": round(event.age_ms(), 3),
            "phase": payload.get("phase", "live"),
            "active_window": payload.get("active_window", {}),
            "labels": list(payload.get("labels", []))[:80],
            "changed_regions": list(payload.get("changed_regions", []))[:80],
            "signature": payload.get("signature", ""),
            "cursor": payload.get("cursor", {}),
            "companion_cursor": payload.get("companion_cursor", {}),
        }

    def age_ms(self) -> Optional[float]:
        with self.lock:
            return None if self.latest is None else self.latest.age_ms()

    def labels(self) -> List[str]:
        with self.lock:
            if self.latest is None:
                return []
            return [str(item) for item in self.latest.payload.get("labels", [])]

    def state(self) -> Dict[str, Any]:
        with self.lock:
            return {
                "latest": self._summary(self.latest) if self.latest else None,
                "latest_age_ms": round(self.latest.age_ms(), 3) if self.latest else None,
                "frames_seen": self.frames_seen,
                "transitions_seen": self.transitions_seen,
                "before": self.before,
                "transition_count": len(self.transition),
                "transition_first": self.transition[0] if self.transition else None,
                "transition_last": self.transition[-1] if self.transition else None,
                "result": self.result,
                "history_tail": list(self.history)[-12:],
            }


@dataclass
class ActionProposal:
    action: Dict[str, Any]
    instruction_id: str = ""
    generation: int = 0
    priority: int = PRIORITY_NORMAL
    frame_sequence: int = 0
    frame_captured_monotonic_ms: Optional[float] = None
    expected_labels: List[str] = field(default_factory=list)
    forbidden_labels: List[str] = field(default_factory=list)
    correction: Optional[Dict[str, Any]] = None
    followup: Optional[Dict[str, Any]] = None
    verify_timeout_ms: float = 2500.0
    retry: int = 0
    max_retries: int = 2
    created_monotonic_ms: float = field(default_factory=monotonic_ms)
    id: str = ""

    def frame_age_ms(self) -> Optional[float]:
        if self.frame_captured_monotonic_ms is None:
            return None
        return max(0.0, monotonic_ms() - self.frame_captured_monotonic_ms)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "action": dict(self.action),
            "instruction_id": self.instruction_id,
            "generation": self.generation,
            "priority": self.priority,
            "frame_sequence": self.frame_sequence,
            "frame_age_ms": round(self.frame_age_ms(), 3) if self.frame_age_ms() is not None else None,
            "expected_labels": list(self.expected_labels),
            "forbidden_labels": list(self.forbidden_labels),
            "retry": self.retry,
            "max_retries": self.max_retries,
        }


class SafetyController:
    """Checks every proposed action before the scheduler accepts it."""

    def __init__(
        self,
        mode: str = "drive",
        max_frame_age_ms: float = 750.0,
        blocked_terms: Sequence[str] = (),
    ) -> None:
        self.mode = mode
        self.max_frame_age_ms = float(max_frame_age_ms)
        self.blocked_terms = [str(term).lower() for term in blocked_terms if str(term).strip()]
        self.checked = 0
        self.allowed = 0
        self.rejected = 0
        self.waiting_final = 0
        self.stale_rejected = 0
        self.reasons: Deque[Dict[str, Any]] = deque(maxlen=64)

    def set_mode(self, mode: str) -> None:
        if mode not in ("dry_run", "guide", "background", "drive", "full_takeover"):
            raise ValueError("unknown safety mode")
        self.mode = mode

    def check(
        self,
        proposal: ActionProposal,
        *,
        current_generation: int,
        final_instruction: bool,
        latest_labels: Sequence[str] = (),
    ) -> Dict[str, Any]:
        self.checked += 1
        action_type = str(proposal.action.get("type", "")).lower().strip()
        text = json.dumps(proposal.action, sort_keys=True).lower()
        reason = ""
        decision = "allow"
        if proposal.generation and proposal.generation < current_generation:
            decision, reason = "reject", "superseded generation"
        elif not action_type:
            decision, reason = "reject", "missing action type"
        elif any(term in text for term in self.blocked_terms):
            decision, reason = "reject", "blocked term"
        elif self.mode in ("dry_run", "guide"):
            decision, reason = "reject", self.mode + " never executes"
        else:
            age = proposal.frame_age_ms()
            needs_fresh = action_type in ("click", "click_element", "drag", "type", "key", "mouse_down")
            if needs_fresh and age is not None and age > self.max_frame_age_ms:
                decision, reason = "reject", "frame too old for action"
                self.stale_rejected += 1
            destructive = action_type in RISKY_TYPES - {"launch_app"}
            risky = destructive or (
                str(proposal.action.get("risk", "")).lower() == "high"
                and not bool(proposal.action.get("reversible"))
            )
            reversible = action_type in REVERSIBLE_TYPES or bool(proposal.action.get("reversible"))
            if decision == "allow" and risky and self.mode != "full_takeover" and not final_instruction:
                decision, reason = "wait_final", "risky action waits for final instruction"
            elif decision == "allow" and not final_instruction and self.mode in ("background", "drive") and not reversible:
                decision, reason = "wait_final", "early action is not reversible"
            elif decision == "allow" and proposal.action.get("requires_label"):
                required = str(proposal.action["requires_label"]).lower()
                if required not in [str(label).lower() for label in latest_labels]:
                    decision, reason = "reject", "required control not visible in latest frame"
        if decision == "allow":
            self.allowed += 1
        elif decision == "wait_final":
            self.waiting_final += 1
        else:
            self.rejected += 1
        record = {
            "decision": decision,
            "reason": reason,
            "action_type": action_type,
            "instruction_id": proposal.instruction_id,
            "generation": proposal.generation,
            "frame_age_ms": round(proposal.frame_age_ms(), 3) if proposal.frame_age_ms() is not None else None,
        }
        self.reasons.append(record)
        return record

    def state(self) -> Dict[str, Any]:
        return {
            "mode": self.mode,
            "max_frame_age_ms": self.max_frame_age_ms,
            "checked": self.checked,
            "allowed": self.allowed,
            "rejected": self.rejected,
            "waiting_final": self.waiting_final,
            "stale_rejected": self.stale_rejected,
            "recent": list(self.reasons)[-12:],
        }


class ActionScheduler:
    """Priority scheduler with generation cancellation and bounded depth."""

    def __init__(self, capacity: int = 32) -> None:
        self.capacity = capacity
        self.heap: List[Tuple[int, int, ActionProposal]] = []
        self.counter = itertools.count()
        self.condition = asyncio.Condition()
        self.offered = 0
        self.accepted = 0
        self.discarded = 0
        self.cancelled = 0
        self.max_depth = 0
        self.closed = False

    async def put(self, proposal: ActionProposal) -> bool:
        async with self.condition:
            self.offered += 1
            if self.closed:
                self.discarded += 1
                return False
            if len(self.heap) >= self.capacity:
                worst_index = max(range(len(self.heap)), key=lambda index: self.heap[index][0])
                if proposal.priority >= self.heap[worst_index][0]:
                    self.discarded += 1
                    return False
                self.heap.pop(worst_index)
                heapq.heapify(self.heap)
                self.discarded += 1
            heapq.heappush(self.heap, (proposal.priority, next(self.counter), proposal))
            self.accepted += 1
            self.max_depth = max(self.max_depth, len(self.heap))
            self.condition.notify_all()
            return True

    async def get(self) -> ActionProposal:
        async with self.condition:
            while not self.heap and not self.closed:
                await self.condition.wait()
            if not self.heap:
                raise asyncio.CancelledError()
            return heapq.heappop(self.heap)[2]

    async def cancel_generation(self, generation: int, *, include_current: bool = True) -> int:
        async with self.condition:
            kept = []
            removed = 0
            for item in self.heap:
                proposal = item[2]
                stale = proposal.generation < generation or (include_current and proposal.generation == generation)
                if stale and proposal.priority > PRIORITY_STOP:
                    removed += 1
                else:
                    kept.append(item)
            self.heap = kept
            heapq.heapify(self.heap)
            self.cancelled += removed
            self.condition.notify_all()
            return removed

    async def clear(self) -> int:
        async with self.condition:
            removed = len(self.heap)
            self.heap.clear()
            self.cancelled += removed
            self.condition.notify_all()
            return removed

    async def close(self) -> None:
        async with self.condition:
            self.closed = True
            self.condition.notify_all()

    def qsize(self) -> int:
        return len(self.heap)

    def state(self) -> Dict[str, Any]:
        return {
            "capacity": self.capacity,
            "depth": len(self.heap),
            "max_depth": self.max_depth,
            "offered": self.offered,
            "accepted": self.accepted,
            "discarded": self.discarded,
            "cancelled": self.cancelled,
            "queued": [item[2].as_dict() for item in sorted(self.heap)[:12]],
        }


@dataclass
class Verification:
    proposal: ActionProposal
    started_monotonic_ms: float
    deadline_monotonic_ms: float
    before_sequence: int
    saw_transition: bool = False
    result: str = "pending"
    detail: str = ""
    finished_monotonic_ms: Optional[float] = None


class Observer:
    """Verifies actions from continuous observation and proposes fixes."""

    def __init__(self, visual: LatestVisualState) -> None:
        self.visual = visual
        self.pending: Dict[str, Verification] = {}
        self.completed: Deque[Dict[str, Any]] = deque(maxlen=128)
        self.verified = 0
        self.failed = 0
        self.corrections = 0
        self.transitions_observed = 0

    def watch(self, proposal: ActionProposal) -> Verification:
        latest = self.visual.latest
        verification = Verification(
            proposal=proposal,
            started_monotonic_ms=monotonic_ms(),
            deadline_monotonic_ms=monotonic_ms() + max(50.0, proposal.verify_timeout_ms),
            before_sequence=latest.sequence if latest else 0,
        )
        self.pending[proposal.id] = verification
        return verification

    def observe(self, event: Event) -> List[Dict[str, Any]]:
        outcomes: List[Dict[str, Any]] = []
        labels = [str(label).lower() for label in event.payload.get("labels", [])]
        phase = str(event.payload.get("phase", "live"))
        for key, verification in list(self.pending.items()):
            if event.sequence > verification.before_sequence and (
                phase in ("transition", "result") or event.payload.get("changed", True)
            ):
                if not verification.saw_transition:
                    self.transitions_observed += 1
                verification.saw_transition = True
            expected = [label.lower() for label in verification.proposal.expected_labels]
            forbidden = [label.lower() for label in verification.proposal.forbidden_labels]
            loading = any("loading" in label or "please wait" in label
                          for label in labels)
            if expected and not loading and all(label in labels for label in expected) and not any(label in labels for label in forbidden):
                outcomes.append(self._finish(key, verification, "verified", "expected state visible"))
            elif forbidden and any(label in labels for label in forbidden) and monotonic_ms() >= verification.deadline_monotonic_ms:
                outcomes.append(self._finish(key, verification, "failed", "forbidden state still visible"))
            elif not expected and verification.saw_transition and phase in ("result", "live"):
                outcomes.append(self._finish(key, verification, "verified", "screen transition observed"))
        # Deadlines expire even while frames keep flowing. Checking
        # only on queue timeout meant a busy screen starved expiry
        # and corrections never fired.
        outcomes.extend(self.expire())
        return outcomes

    def expire(self) -> List[Dict[str, Any]]:
        outcomes = []
        now = monotonic_ms()
        for key, verification in list(self.pending.items()):
            if now >= verification.deadline_monotonic_ms:
                detail = "expected state not visible before deadline"
                if verification.saw_transition:
                    detail = "transition observed but expected state not visible"
                outcomes.append(self._finish(key, verification, "failed", detail))
        return outcomes

    def _finish(self, key: str, verification: Verification, result: str, detail: str) -> Dict[str, Any]:
        self.pending.pop(key, None)
        verification.result = result
        verification.detail = detail
        verification.finished_monotonic_ms = monotonic_ms()
        if result == "verified":
            self.verified += 1
        else:
            self.failed += 1
        record = {
            "action_id": verification.proposal.id,
            "instruction_id": verification.proposal.instruction_id,
            "action_type": verification.proposal.action.get("type", ""),
            "result": result,
            "detail": detail,
            "saw_transition": verification.saw_transition,
            "elapsed_ms": round(verification.finished_monotonic_ms - verification.started_monotonic_ms, 3),
            "retry": verification.proposal.retry,
        }
        if result == "failed" and verification.proposal.correction and verification.proposal.retry < verification.proposal.max_retries:
            self.corrections += 1
            record["correction"] = dict(verification.proposal.correction)
        if result == "verified" and verification.proposal.followup:
            record["followup"] = dict(verification.proposal.followup)
        self.completed.append(record)
        return record

    def state(self) -> Dict[str, Any]:
        return {
            "pending": len(self.pending),
            "verified": self.verified,
            "failed": self.failed,
            "corrections": self.corrections,
            "transitions_observed": self.transitions_observed,
            "recent": list(self.completed)[-12:],
        }


ModelCallable = Callable[[Dict[str, Any]], Any]
ExecutorCallable = Callable[[Dict[str, Any]], Any]
SourceCallable = Callable[[], Any]


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


class ConcurrentRuntime:
    """Persistent asynchronous controller.

    Workers never wait on one another except through bounded queues.
    Capture keeps running during model reasoning and action execution.
    The model consumes coalesced latest state. Safety and scheduling are
    separate. The observer keeps watching after an action returns.
    """

    WORKERS = (
        "screen_capture",
        "audio_capture",
        "multimodal_stream",
        "safety_controller",
        "action_controller",
        "observer",
    )

    def __init__(
        self,
        *,
        executor: ExecutorCallable,
        model: Optional[ModelCallable] = None,
        screen_source: Optional[SourceCallable] = None,
        audio_source: Optional[SourceCallable] = None,
        mode: str = "drive",
        max_frame_age_ms: float = 750.0,
        visual_capacity: int = 4,
        audio_capacity: int = 32,
        model_capacity: int = 8,
        safety_capacity: int = 32,
        action_capacity: int = 32,
        observer_capacity: int = 32,
        state_path: Optional[Path] = None,
    ) -> None:
        self.executor = executor
        self.model = model or self._default_model
        self.screen_source = screen_source
        self.audio_source = audio_source
        self.visual = LatestVisualState()
        self.safety = SafetyController(mode=mode, max_frame_age_ms=max_frame_age_ms)
        self.scheduler = ActionScheduler(capacity=action_capacity)
        self.observer = Observer(self.visual)
        self.visual_queue = BoundedEventQueue("visual", visual_capacity, "latest")
        self.audio_queue = BoundedEventQueue("audio", audio_capacity, "latest")
        self.model_queue = BoundedEventQueue("model", model_capacity, "latest")
        self.safety_queue = BoundedEventQueue("safety", safety_capacity, "priority")
        self.observer_queue = BoundedEventQueue("observer", observer_capacity, "latest")
        self.event_log: Deque[Dict[str, Any]] = deque(maxlen=512)
        self.subscribers: List[BoundedEventQueue] = []
        self.tasks: Dict[str, asyncio.Task] = {}
        self.running = False
        self.started_epoch = 0.0
        self.sequence = itertools.count(1)
        self.instruction_counter = itertools.count(1)
        self.action_counter = itertools.count(1)
        self.generation = 0
        self.current_instruction: Dict[str, Any] = {}
        self.final_instruction_ids: set = set()
        self.proposed_signatures: Deque[str] = deque(maxlen=512)
        self.latest_audio: Optional[Event] = None
        self.last_model_wake_ms = 0.0
        self.last_wake_labels: Tuple[str, ...] = ()
        self.model_busy = False
        self.action_busy = False
        self.current_action: Optional[ActionProposal] = None
        self.metrics: Dict[str, Any] = {
            "instructions": 0,
            "partial_instructions": 0,
            "early_actions": 0,
            "actions_proposed": 0,
            "actions_executed": 0,
            "actions_failed": 0,
            "interruptions": 0,
            "barge_ins": 0,
            "next_instruction_while_busy": 0,
            "model_calls": 0,
            "model_errors": 0,
            "capture_errors": 0,
            "audio_errors": 0,
            "action_latency_ms": [],
            "model_latency_ms": [],
            "overlap_events": 0,
            "max_frame_age_at_action_ms": 0.0,
        }
        self.state_path = state_path
        self._persist_counter = 0

    def _next_sequence(self) -> int:
        return next(self.sequence)

    def _log(self, kind: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        record = {"kind": kind, "time_epoch": time.time(), "generation": self.generation, **payload}
        self.event_log.append(record)
        return record

    async def _publish(self, event: Event) -> None:
        record = event.as_dict()
        self.event_log.append(record)
        for queue in list(self.subscribers):
            await queue.put(event)

    def subscribe(self, capacity: int = 64) -> BoundedEventQueue:
        queue = BoundedEventQueue("subscriber", capacity, "latest")
        self.subscribers.append(queue)
        return queue

    async def start(self) -> Dict[str, Any]:
        if self.running:
            return self.state()
        self.running = True
        self.started_epoch = time.time()
        self.tasks = {
            "screen_capture": asyncio.create_task(self._screen_worker(), name="phoenix screen capture"),
            "audio_capture": asyncio.create_task(self._audio_worker(), name="phoenix audio capture"),
            "multimodal_stream": asyncio.create_task(self._model_worker(), name="phoenix multimodal stream"),
            "safety_controller": asyncio.create_task(self._safety_worker(), name="phoenix safety controller"),
            "action_controller": asyncio.create_task(self._action_worker(), name="phoenix action controller"),
            "observer": asyncio.create_task(self._observer_worker(), name="phoenix observer"),
        }
        self._log("runtime_started", {"workers": list(self.WORKERS)})
        self._persist()
        return self.state()

    async def stop(self) -> Dict[str, Any]:
        self.running = False
        for queue in (self.visual_queue, self.audio_queue, self.model_queue, self.safety_queue, self.observer_queue):
            await queue.close()
        await self.scheduler.close()
        for task in self.tasks.values():
            task.cancel()
        if self.tasks:
            await asyncio.gather(*self.tasks.values(), return_exceptions=True)
        self.tasks.clear()
        self._log("runtime_stopped", {})
        self._persist()
        return self.state()

    async def _source_events(self, source: Optional[SourceCallable], kind: str):
        if source is None:
            while self.running:
                await asyncio.sleep(0.25)
            return
        produced = source()
        if inspect.isasyncgen(produced):
            async for item in produced:
                yield item
            return
        if inspect.isawaitable(produced):
            produced = await produced
        if produced is None:
            while self.running:
                await asyncio.sleep(0.25)
            return
        if isinstance(produced, Iterable) and not isinstance(produced, (dict, str, bytes)):
            iterator = iter(produced)
            while True:
                try:
                    item = await asyncio.to_thread(next, iterator)
                except StopIteration:
                    break
                yield item
                await asyncio.sleep(0)
            while self.running:
                await asyncio.sleep(0.25)
            return
        yield produced
        while self.running:
            await asyncio.sleep(0.25)

    async def _screen_worker(self) -> None:
        try:
            async for item in self._source_events(self.screen_source, "frame"):
                if not self.running:
                    break
                await self.feed_frame(item if isinstance(item, dict) else {"value": item})
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.metrics["capture_errors"] += 1
            self._log("capture_error", {"error": str(exc)[:300]})

    async def _audio_worker(self) -> None:
        try:
            async for item in self._source_events(self.audio_source, "audio"):
                if not self.running:
                    break
                await self.feed_audio(item if isinstance(item, dict) else {"value": item})
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.metrics["audio_errors"] += 1
            self._log("audio_error", {"error": str(exc)[:300]})

    async def feed_frame(self, payload: Dict[str, Any]) -> Event:
        captured = payload.get("captured_monotonic_ms")
        event = Event(
            kind="frame",
            payload=dict(payload),
            source="screen_capture",
            generation=self.generation,
            sequence=int(payload.get("sequence") or self._next_sequence()),
            captured_monotonic_ms=float(captured) if captured is not None else monotonic_ms(),
        )
        update = self.visual.update(event)
        event.payload["changed"] = update["changed"]
        if self.model_busy or self.action_busy:
            self.metrics["overlap_events"] += 1
        await self.visual_queue.put(event)
        await self.observer_queue.put(event)
        if self.current_instruction:
            labels = tuple(str(label) for label in event.payload.get("labels", []))
            now = monotonic_ms()
            if labels != self.last_wake_labels or now - self.last_model_wake_ms >= 250:
                self.last_wake_labels = labels
                self.last_model_wake_ms = now
                await self._wake_model("frame")
        return event

    async def feed_audio(self, payload: Dict[str, Any]) -> Event:
        event = Event(
            kind=str(payload.get("event", "audio")),
            payload=dict(payload),
            source="audio_capture",
            generation=self.generation,
            sequence=self._next_sequence(),
            captured_monotonic_ms=float(payload["captured_monotonic_ms"]) if payload.get("captured_monotonic_ms") else monotonic_ms(),
        )
        self.latest_audio = event
        if self.model_busy or self.action_busy:
            self.metrics["overlap_events"] += 1
        await self.audio_queue.put(event)
        text = str(payload.get("text", "")).strip()
        if text:
            await self.submit_instruction(
                text,
                partial=bool(payload.get("partial", event.kind == "partial")),
                actions=payload.get("actions") if isinstance(payload.get("actions"), list) else None,
                priority=int(payload.get("priority", PRIORITY_USER)),
                source="audio",
            )
        elif payload.get("barge_in"):
            await self.barge_in("audio barge in")
        return event

    async def submit_instruction(
        self,
        text: str,
        *,
        partial: bool = False,
        actions: Optional[Sequence[Dict[str, Any]]] = None,
        priority: int = PRIORITY_USER,
        source: str = "user",
        instruction_id: str = "",
    ) -> Dict[str, Any]:
        cleaned = " ".join(str(text).strip().split())
        if not cleaned and not actions:
            raise ValueError("instruction text or actions are required")
        lowered = cleaned.lower()
        if any(phrase in lowered for phrase in STOP_WORDS) or lowered in ("stop", "cancel", "pause"):
            return await self.interrupt("stop instruction")
        if any(phrase in lowered for phrase in DIRECTION_WORDS):
            await self.barge_in("direction change")
        busy = self.model_busy or self.action_busy or self.scheduler.qsize() > 0 or len(self.observer.pending) > 0
        if busy and self.current_instruction:
            self.metrics["next_instruction_while_busy"] += 1
        previous = self.current_instruction
        continuing = bool(
            previous
            and (
                (instruction_id and instruction_id == previous.get("id"))
                or cleaned.startswith(str(previous.get("text", "")))
                or str(previous.get("text", "")).startswith(cleaned)
            )
        )
        if not continuing:
            self.generation += 1
        if not instruction_id:
            instruction_id = str(previous.get("id")) if continuing and previous.get("id") else "instruction %d" % next(self.instruction_counter)
        self.current_instruction = {
            "id": instruction_id,
            "text": cleaned,
            "partial": partial,
            "source": source,
            "generation": self.generation,
            "actions": [dict(action) for action in actions or []],
            "priority": priority,
            "received_epoch": time.time(),
            "received_monotonic_ms": monotonic_ms(),
        }
        if not partial:
            self.final_instruction_ids.add(instruction_id)
        self.metrics["instructions"] += 1
        if partial:
            self.metrics["partial_instructions"] += 1
        self._log("instruction", {"instruction_id": instruction_id, "partial": partial, "chars": len(cleaned)})
        await self._wake_model("instruction")
        self._persist()
        return {"ok": True, "instruction_id": instruction_id, "generation": self.generation, "partial": partial, "accepted_while_busy": busy}

    async def _wake_model(self, reason: str) -> None:
        if not self.current_instruction:
            return
        event = Event(
            kind="model_wake",
            payload={"reason": reason, "instruction": dict(self.current_instruction), "snapshot": self.snapshot()},
            source="multimodal_stream",
            priority=int(self.current_instruction.get("priority", PRIORITY_USER)),
            generation=self.generation,
            instruction_id=str(self.current_instruction.get("id", "")),
            sequence=self._next_sequence(),
        )
        await self.model_queue.put(event)

    def snapshot(self) -> Dict[str, Any]:
        latest = self.visual.latest
        return {
            "instruction": dict(self.current_instruction),
            "visual": self.visual.state(),
            "latest_frame_sequence": latest.sequence if latest else 0,
            "latest_frame_age_ms": round(latest.age_ms(), 3) if latest else None,
            "latest_frame_captured_monotonic_ms": latest.captured_monotonic_ms if latest else None,
            "labels": self.visual.labels(),
            "audio": self.latest_audio.as_dict() if self.latest_audio else None,
            "mode": self.safety.mode,
            "generation": self.generation,
            "action_busy": self.action_busy,
            "queued_actions": self.scheduler.qsize(),
        }

    async def _model_worker(self) -> None:
        while self.running:
            try:
                event, coalesced = await self.model_queue.drain_latest()
            except asyncio.CancelledError:
                raise
            if event.generation < self.generation:
                continue
            await self.visual_queue.drain_available_latest()
            await self.audio_queue.drain_available_latest()
            self.model_busy = True
            started = monotonic_ms()
            self.metrics["model_calls"] += 1
            try:
                snapshot = event.payload.get("snapshot") or self.snapshot()
                snapshot = dict(snapshot)
                snapshot["coalesced_model_wakes"] = coalesced
                snapshot["wake_reason"] = event.payload.get("reason", "")
                produced = await asyncio.to_thread(self.model, snapshot)
                result = await produced if inspect.isawaitable(produced) else produced
                proposals = self._normalize_proposals(result, event)
                unique_proposals = []
                for proposal in proposals:
                    signature = json.dumps(
                        {
                            "instruction": proposal.instruction_id,
                            "generation": proposal.generation,
                            "action": proposal.action,
                            "expected": proposal.expected_labels,
                            "retry": proposal.retry,
                        },
                        sort_keys=True,
                        default=str,
                    )
                    if signature in self.proposed_signatures:
                        continue
                    self.proposed_signatures.append(signature)
                    unique_proposals.append(proposal)
                proposals = unique_proposals
                for proposal in proposals:
                    self.metrics["actions_proposed"] += 1
                    safety_event = Event(
                        kind="action_proposal",
                        payload={"proposal": proposal},
                        source="multimodal_stream",
                        priority=proposal.priority,
                        generation=proposal.generation,
                        instruction_id=proposal.instruction_id,
                        sequence=self._next_sequence(),
                    )
                    await self.safety_queue.put(safety_event)
                self._log("model_result", {"proposals": len(proposals), "coalesced": coalesced})
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.metrics["model_errors"] += 1
                self._log("model_error", {"error": str(exc)[:300]})
            finally:
                self.metrics["model_latency_ms"].append(round(monotonic_ms() - started, 3))
                self.metrics["model_latency_ms"] = self.metrics["model_latency_ms"][-128:]
                self.model_busy = False

    def _normalize_proposals(self, result: Any, event: Event) -> List[ActionProposal]:
        if result is None:
            return []
        if isinstance(result, dict) and isinstance(result.get("actions"), list):
            items = result["actions"]
        elif isinstance(result, dict):
            items = [result]
        elif isinstance(result, Sequence) and not isinstance(result, (str, bytes)):
            items = list(result)
        else:
            return []
        proposals: List[ActionProposal] = []
        instruction = event.payload.get("instruction") or self.current_instruction
        for item in items:
            if isinstance(item, ActionProposal):
                proposal = item
            elif isinstance(item, dict):
                action = item.get("action") if isinstance(item.get("action"), dict) else item
                proposal = ActionProposal(
                    action=dict(action),
                    instruction_id=str(item.get("instruction_id") or instruction.get("id", "")),
                    generation=int(item.get("generation") or event.generation),
                    priority=int(item.get("priority", instruction.get("priority", PRIORITY_NORMAL))),
                    frame_sequence=int(item.get("frame_sequence") or self.visual.latest.sequence if self.visual.latest else 0),
                    frame_captured_monotonic_ms=(
                        float(item["frame_captured_monotonic_ms"])
                        if item.get("frame_captured_monotonic_ms") is not None
                        else (self.visual.latest.captured_monotonic_ms if self.visual.latest else None)
                    ),
                    expected_labels=[str(label) for label in item.get("expected_labels", action.get("expected_labels", []))],
                    forbidden_labels=[str(label) for label in item.get("forbidden_labels", action.get("forbidden_labels", []))],
                    correction=dict(item["correction"]) if isinstance(item.get("correction"), dict) else (
                        dict(action["correction"]) if isinstance(action.get("correction"), dict) else None
                    ),
                    followup=dict(item["followup"]) if isinstance(item.get("followup"), dict) else (
                        dict(action["followup"]) if isinstance(action.get("followup"), dict) else None
                    ),
                    verify_timeout_ms=float(item.get("verify_timeout_ms", action.get("verify_timeout_ms", 2500))),
                    retry=int(item.get("retry", 0)),
                    max_retries=int(item.get("max_retries", 2)),
                )
            else:
                continue
            if not proposal.id:
                proposal.id = "action %d" % next(self.action_counter)
            if not proposal.instruction_id:
                proposal.instruction_id = str(instruction.get("id", ""))
            if not proposal.generation:
                proposal.generation = event.generation
            proposals.append(proposal)
        return proposals

    def _default_model(self, snapshot: Dict[str, Any]) -> List[Dict[str, Any]]:
        instruction = snapshot.get("instruction") or {}
        actions = instruction.get("actions") or []
        if actions:
            return [dict(action) for action in actions]
        text = str(instruction.get("text", "")).lower()
        labels = [str(label) for label in snapshot.get("labels", [])]
        proposals: List[Dict[str, Any]] = []
        if "photoshop" in text and ("open" in text or "launch" in text):
            proposals.append(
                {
                    "action": {"type": "launch_app", "target": "Photoshop", "reversible": True},
                    "expected_labels": ["Photoshop"],
                    "priority": PRIORITY_USER,
                }
            )
        if "browser" in text and "open" in text:
            proposals.append(
                {
                    "action": {"type": "browser", "action": "open", "payload": {}, "reversible": True},
                    "priority": PRIORITY_USER,
                }
            )
        for label in labels:
            lowered = label.lower()
            if lowered and lowered in text and any(word in text for word in ("click", "select", "press", "choose")):
                proposals.append(
                    {
                        "action": {"type": "click_element", "name": label, "requires_label": label},
                        "expected_labels": [],
                        "priority": PRIORITY_USER,
                    }
                )
                break
        return proposals

    async def _safety_worker(self) -> None:
        while self.running:
            event = await self.safety_queue.get()
            proposal = event.payload.get("proposal")
            if not isinstance(proposal, ActionProposal):
                continue
            final = proposal.instruction_id in self.final_instruction_ids
            decision = self.safety.check(
                proposal,
                current_generation=self.generation,
                final_instruction=final,
                latest_labels=self.visual.labels(),
            )
            # Transient rejections must not kill the action forever.
            # A stale frame or a control missing from one frame is
            # resolved by waiting for fresh sight and rechecking
            # against the newest frame, bounded so a control that
            # never appears still fails plainly.
            attempts = 0
            while (
                decision["decision"] == "reject"
                and decision["reason"] in (
                    "frame too old for action",
                    "required control not visible in latest frame",
                )
                and attempts < 80
                and self.running
                and not (proposal.generation and proposal.generation < self.generation)
            ):
                attempts += 1
                await asyncio.sleep(0.025)
                latest = self.visual.latest
                if latest is not None:
                    proposal.frame_sequence = latest.sequence
                    proposal.frame_captured_monotonic_ms = latest.captured_monotonic_ms
                decision = self.safety.check(
                    proposal,
                    current_generation=self.generation,
                    final_instruction=final,
                    latest_labels=self.visual.labels(),
                )
            if attempts:
                self._log("safety_transient_retry", {"action_id": proposal.id, "attempts": attempts, "decision": decision["decision"]})
            self._log("safety_decision", decision)
            if decision["decision"] == "allow":
                if not final:
                    self.metrics["early_actions"] += 1
                await self.scheduler.put(proposal)
            elif decision["decision"] == "wait_final":
                self._log("action_waiting_final", {"action_id": proposal.id, "reason": decision["reason"]})

    async def _action_worker(self) -> None:
        while self.running:
            proposal = await self.scheduler.get()
            if proposal.generation and proposal.generation < self.generation and proposal.priority > PRIORITY_STOP:
                self._log("action_skipped_superseded", {"action_id": proposal.id})
                continue
            age = proposal.frame_age_ms()
            if age is not None:
                self.metrics["max_frame_age_at_action_ms"] = max(self.metrics["max_frame_age_at_action_ms"], age)
                needs_fresh = str(proposal.action.get("type", "")).lower() in (
                    "click", "click_element", "drag", "type", "key", "mouse_down"
                )
                if needs_fresh and age > self.safety.max_frame_age_ms:
                    self.safety.stale_rejected += 1
                    self._log("action_rejected_stale_frame", {"action_id": proposal.id, "frame_age_ms": round(age, 3)})
                    # Requeue through safety against fresh sight
                    # instead of dropping the action forever.
                    requeues = int(getattr(proposal, "stale_requeues", 0)) + 1
                    proposal.stale_requeues = requeues
                    if requeues <= 20:
                        await self.safety_queue.put(Event(kind="action_proposal", payload={"proposal": proposal}, source="action_controller", priority=proposal.priority, generation=proposal.generation, instruction_id=proposal.instruction_id, sequence=self._next_sequence()))
                    continue
            self.action_busy = True
            self.current_action = proposal
            started = monotonic_ms()
            self.observer.watch(proposal)
            try:
                produced = await asyncio.to_thread(self.executor, dict(proposal.action))
                result = await produced if inspect.isawaitable(produced) else produced
                self.metrics["actions_executed"] += 1
                self._log(
                    "action_executed",
                    {
                        "action_id": proposal.id,
                        "action_type": proposal.action.get("type", ""),
                        "latency_ms": round(monotonic_ms() - started, 3),
                        "result_ok": bool(result.get("ok", True)) if isinstance(result, dict) else True,
                    },
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.metrics["actions_failed"] += 1
                self._log("action_failed", {"action_id": proposal.id, "error": str(exc)[:300]})
                await self._queue_correction(proposal, "executor failed")
            finally:
                latency = round(monotonic_ms() - started, 3)
                self.metrics["action_latency_ms"].append(latency)
                self.metrics["action_latency_ms"] = self.metrics["action_latency_ms"][-128:]
                self.action_busy = False
                self.current_action = None
                self._persist()

    async def _observer_worker(self) -> None:
        while self.running:
            try:
                event = await asyncio.wait_for(self.observer_queue.get(), timeout=0.05)
                outcomes = self.observer.observe(event)
            except asyncio.TimeoutError:
                outcomes = self.observer.expire()
            for outcome in outcomes:
                self._log("verification", outcome)
                if outcome.get("result") == "verified" and outcome.get("followup"):
                    followup = outcome["followup"]
                    proposal = ActionProposal(
                        action=dict(followup.get("action", followup)),
                        instruction_id=str(outcome.get("instruction_id", "")),
                        generation=self.generation,
                        priority=PRIORITY_CORRECTION,
                        frame_sequence=self.visual.latest.sequence if self.visual.latest else 0,
                        frame_captured_monotonic_ms=self.visual.latest.captured_monotonic_ms if self.visual.latest else None,
                        expected_labels=[str(label) for label in followup.get("expected_labels", [])],
                        forbidden_labels=[str(label) for label in followup.get("forbidden_labels", [])],
                        correction=followup.get("correction") if isinstance(followup.get("correction"), dict) else None,
                        followup=followup.get("followup") if isinstance(followup.get("followup"), dict) else None,
                        verify_timeout_ms=float(followup.get("verify_timeout_ms", 2500)),
                        retry=int(outcome.get("retry", 0)) + 1,
                        max_retries=2,
                    )
                    proposal.id = "action %d" % next(self.action_counter)
                    await self.safety_queue.put(Event(kind="action_proposal", payload={"proposal": proposal}, source="observer", priority=PRIORITY_CORRECTION, generation=self.generation, instruction_id=proposal.instruction_id, sequence=self._next_sequence()))
                if outcome.get("result") == "failed" and outcome.get("correction"):
                    correction = outcome["correction"]
                    proposal = ActionProposal(
                        action=dict(correction.get("action", correction)),
                        instruction_id=str(outcome.get("instruction_id", "")),
                        generation=self.generation,
                        priority=PRIORITY_CORRECTION,
                        frame_sequence=self.visual.latest.sequence if self.visual.latest else 0,
                        frame_captured_monotonic_ms=self.visual.latest.captured_monotonic_ms if self.visual.latest else None,
                        expected_labels=[str(label) for label in correction.get("expected_labels", [])],
                        forbidden_labels=[str(label) for label in correction.get("forbidden_labels", [])],
                        correction=correction.get("correction") if isinstance(correction.get("correction"), dict) else None,
                        followup=correction.get("followup") if isinstance(correction.get("followup"), dict) else None,
                        verify_timeout_ms=float(correction.get("verify_timeout_ms", 2500)),
                        retry=int(outcome.get("retry", 0)) + 1,
                        max_retries=2,
                    )
                    proposal.id = "action %d" % next(self.action_counter)
                    await self.safety_queue.put(
                        Event(
                            kind="action_proposal",
                            payload={"proposal": proposal},
                            source="observer",
                            priority=PRIORITY_CORRECTION,
                            generation=self.generation,
                            instruction_id=proposal.instruction_id,
                            sequence=self._next_sequence(),
                        )
                    )

    async def _queue_correction(self, proposal: ActionProposal, reason: str) -> None:
        if not proposal.correction or proposal.retry >= proposal.max_retries:
            return
        correction = proposal.correction
        fixed = ActionProposal(
            action=dict(correction.get("action", correction)),
            instruction_id=proposal.instruction_id,
            generation=self.generation,
            priority=PRIORITY_CORRECTION,
            frame_sequence=self.visual.latest.sequence if self.visual.latest else 0,
            frame_captured_monotonic_ms=self.visual.latest.captured_monotonic_ms if self.visual.latest else None,
            expected_labels=[str(label) for label in correction.get("expected_labels", proposal.expected_labels)],
            forbidden_labels=[str(label) for label in correction.get("forbidden_labels", proposal.forbidden_labels)],
            correction=correction.get("correction") if isinstance(correction.get("correction"), dict) else None,
            followup=correction.get("followup") if isinstance(correction.get("followup"), dict) else None,
            verify_timeout_ms=float(correction.get("verify_timeout_ms", proposal.verify_timeout_ms)),
            retry=proposal.retry + 1,
            max_retries=proposal.max_retries,
        )
        fixed.id = "action %d" % next(self.action_counter)
        self._log("correction_queued", {"from_action_id": proposal.id, "reason": reason, "retry": fixed.retry})
        await self.safety_queue.put(
            Event(
                kind="action_proposal",
                payload={"proposal": fixed},
                source="observer",
                priority=PRIORITY_CORRECTION,
                generation=self.generation,
                instruction_id=fixed.instruction_id,
                sequence=self._next_sequence(),
            )
        )

    async def interrupt(self, reason: str = "interrupt") -> Dict[str, Any]:
        self.metrics["interruptions"] += 1
        old_generation = self.generation
        self.generation += 1
        removed_actions = await self.scheduler.cancel_generation(self.generation, include_current=True)
        removed_model = await self.model_queue.clear("interrupted")
        removed_safety = await self.safety_queue.clear("interrupted", keep_priority_at_most=PRIORITY_STOP)
        self.current_instruction = {}
        self._log(
            "interrupted",
            {
                "reason": reason,
                "old_generation": old_generation,
                "removed_actions": removed_actions,
                "removed_model_wakes": removed_model,
                "removed_safety": removed_safety,
            },
        )
        self._persist()
        return {
            "ok": True,
            "interrupted": True,
            "reason": reason,
            "generation": self.generation,
            "removed_actions": removed_actions,
            "removed_model_wakes": removed_model,
            "removed_safety": removed_safety,
        }

    async def barge_in(self, reason: str = "barge in") -> Dict[str, Any]:
        self.metrics["barge_ins"] += 1
        result = await self.interrupt(reason)
        result["barge_in"] = True
        return result

    async def propose_action(self, action: Dict[str, Any], **kwargs: Any) -> Dict[str, Any]:
        proposal = self._normalize_proposals(
            [dict(action, **kwargs)],
            Event(kind="manual", generation=self.generation, instruction_id=str(kwargs.get("instruction_id", ""))),
        )[0]
        if kwargs.get("final"):
            self.final_instruction_ids.add(proposal.instruction_id)
        await self.safety_queue.put(
            Event(
                kind="action_proposal",
                payload={"proposal": proposal},
                source="controller",
                priority=proposal.priority,
                generation=proposal.generation,
                instruction_id=proposal.instruction_id,
                sequence=self._next_sequence(),
            )
        )
        return {"ok": True, "action_id": proposal.id, "queued_for_safety": True}

    def set_mode(self, mode: str) -> Dict[str, Any]:
        self.safety.set_mode(mode)
        self._persist()
        return {"ok": True, "mode": mode}

    def _persist(self) -> None:
        if self.state_path is None:
            return
        self._persist_counter += 1
        if self._persist_counter % 4 != 1:
            return
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "version": "5.0.1",
                "running": self.running,
                "generation": self.generation,
                "mode": self.safety.mode,
                "current_instruction": {
                    key: self.current_instruction.get(key)
                    for key in ("id", "text", "partial", "source", "generation", "priority")
                } if self.current_instruction else {},
                "metrics": {
                    key: value for key, value in self.metrics.items() if not isinstance(value, list)
                },
                "visual": self.visual.state(),
                "saved_epoch": time.time(),
            }
            temporary = self.state_path.with_suffix(".tmp")
            temporary.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            temporary.replace(self.state_path)
        except OSError:
            pass

    def state(self) -> Dict[str, Any]:
        queues = {
            "visual": self.visual_queue.state(),
            "audio": self.audio_queue.state(),
            "model": self.model_queue.state(),
            "safety": self.safety_queue.state(),
            "observer": self.observer_queue.state(),
            "actions": self.scheduler.state(),
        }
        stale_discarded = sum(queue.get("discarded_stale", 0) for queue in queues.values() if isinstance(queue, dict))
        discarded = sum(queue.get("discarded", 0) for queue in queues.values() if isinstance(queue, dict))
        latencies = self.metrics["action_latency_ms"]
        return {
            "ok": True,
            "version": "5.0.1",
            "running": self.running,
            "started_epoch": self.started_epoch,
            "workers": {
                name: {
                    "running": bool(task and not task.done()),
                    "name": task.get_name() if task else name,
                }
                for name, task in ((name, self.tasks.get(name)) for name in self.WORKERS)
            },
            "architecture": {
                "persistent": True,
                "asynchronous": True,
                "event_driven": True,
                "direct_desktop_interaction": True,
                "terminal_interaction": False,
                "model_and_execution_concurrent": True,
                "streams_continue_during_actions": True,
                "latest_visual_state_only": True,
                "bounded_queues": True,
                "timestamped_events": True,
                "frame_age_gate_ms": self.safety.max_frame_age_ms,
                "immediate_interruption": True,
                "next_instruction_while_busy": True,
            },
            "generation": self.generation,
            "current_instruction": dict(self.current_instruction),
            "model_busy": self.model_busy,
            "action_busy": self.action_busy,
            "current_action": self.current_action.as_dict() if self.current_action else None,
            "visual": self.visual.state(),
            "safety": self.safety.state(),
            "observer": self.observer.state(),
            "queues": queues,
            "metrics": {
                **{key: value for key, value in self.metrics.items() if not isinstance(value, list)},
                "stale_frames_discarded": self.visual_queue.discarded_stale,
                "stale_events_discarded": stale_discarded,
                "events_discarded": discarded,
                "max_queue_depth": max(queue.get("max_depth", 0) for queue in queues.values()),
                "max_frame_age_ms": round(max(self.visual_queue.max_age_ms, self.metrics["max_frame_age_at_action_ms"]), 3),
                "average_action_latency_ms": round(sum(latencies) / len(latencies), 3) if latencies else 0,
                "max_action_latency_ms": max(latencies) if latencies else 0,
                "verification": {
                    "verified": self.observer.verified,
                    "failed": self.observer.failed,
                    "corrections": self.observer.corrections,
                    "pending": len(self.observer.pending),
                },
            },
            "recent_events": list(self.event_log)[-24:],
        }


class ConcurrentController:
    """Thread safe lightweight controller for the HTTP bridge.

    The asyncio runtime lives on its own thread. HTTP, relay and console
    callers submit events without blocking capture, reasoning or actions.
    """

    def __init__(self, runtime: ConcurrentRuntime) -> None:
        self.runtime = runtime
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.thread: Optional[threading.Thread] = None
        self.started = threading.Event()
        self.error = ""

    def start(self) -> Dict[str, Any]:
        if self.thread and self.thread.is_alive():
            return self.state()
        self.started.clear()
        self.thread = threading.Thread(target=self._run, name="phoenix concurrent controller", daemon=True)
        self.thread.start()
        if not self.started.wait(timeout=5):
            raise RuntimeError("concurrent controller did not start")
        if self.error:
            raise RuntimeError(self.error)
        return self.state()

    def _run(self) -> None:
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_until_complete(self.runtime.start())
            self.started.set()
            self.loop.run_forever()
        except Exception as exc:
            self.error = str(exc)
            self.started.set()
        finally:
            try:
                pending = asyncio.all_tasks(self.loop)
                for task in pending:
                    task.cancel()
                if pending:
                    self.loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            except Exception:
                pass
            self.loop.close()

    def _call(self, coroutine: Awaitable[Any], timeout: float = 10.0) -> Any:
        if not self.loop or not self.thread or not self.thread.is_alive():
            self.start()
        assert self.loop is not None
        future = asyncio.run_coroutine_threadsafe(coroutine, self.loop)
        return future.result(timeout=timeout)

    def stop(self) -> Dict[str, Any]:
        if not self.loop or not self.thread or not self.thread.is_alive():
            return self.runtime.state()
        result = self._call(self.runtime.stop(), timeout=10)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(timeout=5)
        return result

    def submit_instruction(self, text: str, **kwargs: Any) -> Dict[str, Any]:
        return self._call(self.runtime.submit_instruction(text, **kwargs))

    def feed_frame(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        event = self._call(self.runtime.feed_frame(payload))
        return {"ok": True, "frame": event.as_dict()}

    def feed_audio(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        event = self._call(self.runtime.feed_audio(payload))
        return {"ok": True, "audio": event.as_dict()}

    def propose_action(self, action: Dict[str, Any], **kwargs: Any) -> Dict[str, Any]:
        return self._call(self.runtime.propose_action(action, **kwargs))

    def interrupt(self, reason: str = "interrupt") -> Dict[str, Any]:
        return self._call(self.runtime.interrupt(reason))

    def barge_in(self, reason: str = "barge in") -> Dict[str, Any]:
        return self._call(self.runtime.barge_in(reason))

    def set_mode(self, mode: str) -> Dict[str, Any]:
        return self.runtime.set_mode(mode)

    def state(self) -> Dict[str, Any]:
        state = self.runtime.state()
        state["controller_thread_alive"] = bool(self.thread and self.thread.is_alive())
        state["controller_error"] = self.error
        return state

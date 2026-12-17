"""Phoenix Vision published interaction controller.

Lightweight persistent controller for direct desktop interaction.
Live perception, mouse and keyboard actions, scheduling, interruption,
verification and restart recovery live here in one small layer.
Terminal interaction is not part of the normal user path.
"""

from __future__ import annotations

import heapq
import json
import os
import statistics
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

VERSION = "5.0.0"
CURSOR_STATES = ("idle", "listening", "thinking", "working", "paused", "error", "done")
PRIORITIES = {"stop": 0, "correction": 1, "user": 2, "background": 3}
UPDATE_MANIFEST_URL = "https://raw.githubusercontent.com/novamailinc/PhoenixVision/main/version.json"
RELAY_URL = "https://cursor.kilomene1960.workers.dev"


def _now() -> float:
    return time.time()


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
                self.counters = {str(k): int(v) for k, v in counters.items() if isinstance(v, (int, float))}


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
        if x is not None:
            self.x = int(x)
        if y is not None:
            self.y = int(y)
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
    ) -> None:
        self.state_path = Path(state_path)
        self.executor = executor or (lambda action: {"ok": True, "action": action.name})
        self.observer = observer or (lambda: [])
        self.frame_age_limit_ms = frame_age_limit_ms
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
            return
        self.generation = int(saved.get("generation", 0) or 0)
        self.mode = str(saved.get("mode", "guide"))
        self.last_instruction = str(saved.get("last_instruction", ""))
        self.last_result = saved.get("last_result") if isinstance(saved.get("last_result"), dict) else {}
        self.metrics.restore(saved.get("metrics", {}))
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

    def save(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": VERSION,
            "generation": self.generation,
            "mode": self.mode,
            "armed": self.armed,
            "armed_scope": self.armed_scope,
            "full_takeover": self.full_takeover,
            "last_instruction": self.last_instruction,
            "last_result": self.last_result,
            "metrics": self.metrics.snapshot(),
            "cursor": self.cursor.snapshot(),
            "saved_at": _now(),
        }
        temporary = self.state_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(temporary, self.state_path)

    def heartbeat(self, worker: str, detail: str = "") -> Dict[str, Any]:
        with self.lock:
            self.workers[worker] = {"seen_at": _now(), "detail": detail}
            return self.health()

    def health(self) -> Dict[str, Any]:
        now = _now()
        workers = {
            name: {"age_seconds": round(now - info["seen_at"], 3), "detail": info.get("detail", ""), "alive": now - info["seen_at"] < 15}
            for name, info in self.workers.items()
        }
        return {
            "ok": True,
            "version": VERSION,
            "uptime_seconds": round(now - self.started_at, 3),
            "armed": self.armed,
            "armed_scope": self.armed_scope,
            "mode": self.mode,
            "generation": self.generation,
            "queue_depth": len(self.queue),
            "workers": workers,
            "cursor": self.cursor.snapshot(),
            "recovered": self.recovered,
            "recovery_note": self.recovery_note,
        }

    def arm(self, scope: str = "full", full_takeover: bool = False, mode: str = "drive") -> Dict[str, Any]:
        with self.lock:
            self.armed = True
            self.armed_scope = scope
            self.full_takeover = bool(full_takeover)
            self.mode = mode
            self.cursor.set("listening", label="Listening")
            self.save()
            return self.health()

    def disarm(self, reason: str = "Stopped by user") -> Dict[str, Any]:
        return self.interrupt(reason, disarm=True)

    def interrupt(self, reason: str = "Interrupted", disarm: bool = False) -> Dict[str, Any]:
        started = time.perf_counter()
        with self.lock:
            self.generation += 1
            dropped = len(self.queue)
            self.queue.clear()
            if disarm:
                self.armed = False
                self.full_takeover = False
                self.armed_scope = "view"
            self.metrics.count("interrupts")
            self.metrics.count("actions_dropped_on_interrupt", dropped)
            self.metrics.record("interrupt_ms", (time.perf_counter() - started) * 1000.0)
            self.cursor.set("paused", label=reason)
            self.save()
            return {"ok": True, "reason": reason, "dropped": dropped, "generation": self.generation, "armed": self.armed}

    def instruction(self, text: str) -> Dict[str, Any]:
        with self.lock:
            self.last_instruction = str(text).strip()
            lowered = self.last_instruction.lower()
            if lowered in {"stop", "cancel", "phoenix stop", "stop phoenix"} or lowered.startswith("stop "):
                return self.interrupt("Voice stop received")
            self.cursor.set("thinking", label="Understanding instruction")
            self.save()
            return {"ok": True, "instruction": self.last_instruction, "generation": self.generation}

    def schedule(
        self,
        name: str,
        kind: str,
        priority: str = "user",
        payload: Optional[Dict[str, Any]] = None,
        expect: Optional[str] = None,
    ) -> Action:
        with self.lock:
            self.sequence += 1
            action = Action(
                name=name,
                kind=kind,
                priority=priority if priority in PRIORITIES else "user",
                payload=payload or {},
                expect=expect,
                generation=self.generation,
                sequence=self.sequence,
            )
            heapq.heappush(self.queue, (PRIORITIES[action.priority], action.sequence, action))
            self.metrics.count("actions_scheduled")
            return action

    def run_next(self, frame_age_ms: float = 0.0) -> Dict[str, Any]:
        # Queue checks happen under the lock. Execution and observation
        # happen outside it, so voice stop, barge in and tray emergency
        # stop can interrupt immediately instead of waiting for a long
        # desktop action to finish first.
        with self.lock:
            self.metrics.record("frame_age_ms", frame_age_ms)
            if not self.queue:
                return {"ok": True, "idle": True, "queue_depth": 0}
            _, _, action = heapq.heappop(self.queue)
            if action.generation != self.generation:
                self.metrics.count("stale_generation_actions_dropped")
                return {"ok": True, "dropped_stale": action.name, "queue_depth": len(self.queue)}
            if action.kind in {"click", "type", "key", "drag"} and frame_age_ms > self.frame_age_limit_ms:
                self.metrics.count("stale_frame_actions_refused")
                self.cursor.set("error", label="Sight was too old for a precise action")
                return {"ok": False, "refused": "stale_frame", "action": action.name, "frame_age_ms": frame_age_ms}
            if self.mode in {"dry_run", "guide"} and action.kind not in {"point", "observe"}:
                self.metrics.count("guide_mode_actions_held")
                self.cursor.set("paused", label="Guide mode held the action")
                return {"ok": True, "held_by_mode": self.mode, "action": action.name}
            if not self.armed and action.kind not in {"point", "observe"}:
                self.metrics.count("disarmed_actions_refused")
                return {"ok": False, "refused": "disarmed", "action": action.name}
            payload = action.payload
            self.cursor.set("working", payload.get("x"), payload.get("y"), label=action.name)
        started = time.perf_counter()
        try:
            result = self.executor(action) or {}
        except Exception as exc:
            result = {"ok": False, "error": str(exc)}
        latency = (time.perf_counter() - started) * 1000.0
        labels: List[str] = []
        if action.expect:
            try:
                labels = [str(item) for item in self.observer()]
            except Exception:
                labels = []
        with self.lock:
            self.metrics.record("action_latency_ms", latency)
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
                    attempt = int(payload.get("correction_attempt", 0) or 0)
                    if attempt < 2:
                        retry_payload = dict(payload)
                        retry_payload["correction_attempt"] = attempt + 1
                        correction = self.schedule(action.name, action.kind, priority="correction", payload=retry_payload, expect=action.expect).name
                    else:
                        self.metrics.count("corrections_exhausted")
            ok = bool(result.get("ok", True)) and verified is not False
            self.cursor.set("done" if ok else "error", label=action.name)
            self.last_result = {
                "action": action.name,
                "kind": action.kind,
                "ok": ok,
                "verified": verified,
                "correction_queued": correction,
                "latency_ms": round(latency, 3),
                "result": result,
            }
            self.metrics.count("actions_executed")
            self.save()
            return dict(self.last_result, queue_depth=len(self.queue))


    def drain(self, limit: int = 100, frame_age_ms: float = 0.0) -> List[Dict[str, Any]]:
        results = []
        for _ in range(limit):
            result = self.run_next(frame_age_ms=frame_age_ms)
            if result.get("idle"):
                break
            results.append(result)
            if result.get("correction_queued"):
                # One correction attempt is enough in a single drain. A second
                # failure stays visible instead of looping forever.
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

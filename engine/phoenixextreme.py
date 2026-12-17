#!/usr/bin/env python3
"""Local planning and record keeping helpers for Phoenix Vision.

This module does not execute desktop actions, speak, listen, render
an overlay, run sessions in parallel, or decide what a spoken
instruction means. Those jobs belong to the live Phoenix runtime.
Reports from this module name only the local work done here.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import statistics
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional

MAX_LATENCY_SAMPLES = 1000
MAX_JOURNAL_ENTRIES = 500
MAX_SKILLS = 128
MAX_SKILL_ACTIONS = 500
MAX_MEMORY_ITEMS = 500
MAX_SESSIONS = 32
MAX_TRAIL_POINTS = 128
MAX_TEXT_LENGTH = 4000
MAX_NAME_LENGTH = 160
MAX_BRANCHES = 5


def _finite(value: Any, name: str, minimum: Optional[float] = None,
            maximum: Optional[float] = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(name + " must be a finite number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(name + " must be a finite number")
    if minimum is not None and number < minimum:
        raise ValueError(name + " is below the supported range")
    if maximum is not None and number > maximum:
        raise ValueError(name + " is above the supported range")
    return number


def _bounded_limit(value: Any, name: str, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(name + " must be a whole number")
    if value < 1 or value > maximum:
        raise ValueError(name + " is outside the supported range")
    return value


def _text(value: Any, name: str, maximum: int = MAX_TEXT_LENGTH,
          allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise ValueError(name + " must be text")
    clean = value.strip()
    if not clean and not allow_empty:
        raise ValueError(name + " must not be empty")
    return clean[:maximum]


def _mapping(value: Any, name: str) -> Dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(name + " must be a mapping")
    return copy.deepcopy(value)


@dataclass(frozen=True)
class LatencySample:
    capture_ms: float
    encode_ms: float
    transport_ms: float
    decision_ms: float
    action_ms: float
    verification_ms: float
    frame_age_ms: float
    bytes_sent: int = 0

    def __post_init__(self) -> None:
        for name in ("capture_ms", "encode_ms", "transport_ms",
                     "decision_ms", "action_ms", "verification_ms",
                     "frame_age_ms"):
            object.__setattr__(self, name,
                               _finite(getattr(self, name), name, 0.0))
        if (isinstance(self.bytes_sent, bool) or
                not isinstance(self.bytes_sent, int) or
                self.bytes_sent < 0):
            raise ValueError("bytes sent must be a nonnegative whole number")

    @property
    def reaction_ms(self) -> float:
        return (self.capture_ms + self.encode_ms + self.transport_ms +
                self.decision_ms + self.action_ms)


class LatencyBudget:
    """Bounded store of measured latency samples supplied by callers."""

    def __init__(self, max_samples: int = MAX_LATENCY_SAMPLES) -> None:
        self.max_samples = _bounded_limit(max_samples, "max samples", 10000)
        self.samples: deque = deque(maxlen=self.max_samples)
        self.total_seen = 0

    def add(self, sample: LatencySample) -> Dict[str, Any]:
        if not isinstance(sample, LatencySample):
            raise ValueError("sample must be a latency sample")
        self.samples.append(sample)
        self.total_seen += 1
        return self.report()

    def report(self) -> Dict[str, Any]:
        if not self.samples:
            return {"samples": 0, "total_seen": self.total_seen,
                    "max_samples": self.max_samples}
        reactions = sorted(sample.reaction_ms for sample in self.samples)
        ages = sorted(sample.frame_age_ms for sample in self.samples)

        def percentile(values: List[float], ratio: float) -> float:
            index = min(len(values) - 1,
                        max(0, math.ceil(ratio * len(values)) - 1))
            return round(values[index], 3)

        reaction_p50 = percentile(reactions, 0.50)
        age_p90 = percentile(ages, 0.90)
        return {
            "samples": len(self.samples),
            "total_seen": self.total_seen,
            "dropped_samples": self.total_seen - len(self.samples),
            "max_samples": self.max_samples,
            "reaction_p50_ms": reaction_p50,
            "reaction_p90_ms": percentile(reactions, 0.90),
            "reaction_p99_ms": percentile(reactions, 0.99),
            "frame_age_p90_ms": age_p90,
            "mean_bytes": round(statistics.mean(
                sample.bytes_sent for sample in self.samples), 1),
            "target_reaction_p50_ms": 150,
            "target_frame_age_p90_ms": 100,
            "beats_target": reaction_p50 < 150 and age_p90 < 100,
            "basis": "samples supplied to this module",
        }


class HybridRouter:
    """Choose among paths a caller says are actually available."""

    ORDER = ("accessibility", "dom", "cdp", "element", "template",
             "pixel", "vision", "zoom_vision")

    def choose(self, target: Dict[str, Any]) -> Dict[str, Any]:
        clean_target = _mapping(target, "target")
        raw_paths = clean_target.get("available_paths") or []
        if isinstance(raw_paths, (str, bytes)) or not isinstance(
                raw_paths, Iterable):
            raise ValueError("available paths must be a sequence")
        available = []
        for path in raw_paths:
            if path in self.ORDER and path not in available:
                available.append(path)
        if not available:
            return {
                "path": None,
                "confidence": None,
                "verify_visually": True,
                "fallback_paths": [],
                "expected_action_ms": None,
                "reason": "no available action path was supplied",
            }
        ordered = [path for path in self.ORDER if path in available]
        path = ordered[0]
        confidences = clean_target.get("confidences")
        confidence = None
        if isinstance(confidences, dict) and path in confidences:
            confidence = _finite(confidences[path], "confidence", 0.0, 1.0)
        elif "confidence" in clean_target:
            confidence = _finite(clean_target["confidence"],
                                 "confidence", 0.0, 1.0)
        expected = clean_target.get("expected_action_ms")
        if expected is not None:
            expected = _finite(expected, "expected action ms", 0.0)
        return {
            "path": path,
            "confidence": confidence,
            "verify_visually": True,
            "fallback_paths": ordered[1:],
            "expected_action_ms": expected,
            "reason": "fastest supplied path in the fixed preference order",
        }


class SpeculativePlanner:
    """Build bounded branch plans. Nothing here runs a branch."""

    def branches(self, goal: str,
                 context: Dict[str, Any]) -> List[Dict[str, Any]]:
        clean_goal = _text(goal, "goal")
        clean_context = _mapping(context, "context")
        elements = clean_context.get("ranked_elements") or []
        if isinstance(elements, (str, bytes)) or not isinstance(
                elements, Iterable):
            raise ValueError("ranked elements must be a sequence")
        branches = []
        seen = set()
        for element in elements:
            if len(branches) >= MAX_BRANCHES:
                break
            if not isinstance(element, dict):
                continue
            name = element.get("name")
            if not isinstance(name, str) or not name.strip():
                continue
            clean_name = name.strip()[:MAX_NAME_LENGTH]
            if clean_name in seen:
                continue
            seen.add(clean_name)
            score = element.get("score")
            confidence = (None if score is None else
                          _finite(score, "score", 0.0, 1.0))
            branches.append({
                "branch": len(branches) + 1,
                "goal": clean_goal,
                "predicted_target": clean_name,
                "predicted_action": "click_element",
                "executed": False,
                "reversible": None,
                "rollback": "not planned by this module",
                "prefetch": ["frame", "elements", "context"],
                "confidence": confidence,
            })
        if not branches:
            branches.append({
                "branch": 1,
                "goal": clean_goal,
                "predicted_target": None,
                "predicted_action": "observe",
                "executed": False,
                "reversible": None,
                "rollback": "not planned by this module",
                "prefetch": ["frame", "elements"],
                "confidence": None,
            })
        return branches


class UndoJournal:
    """Bounded journal records. Rollback execution lives elsewhere."""

    def __init__(self, max_entries: int = MAX_JOURNAL_ENTRIES) -> None:
        self.max_entries = _bounded_limit(max_entries, "max entries", 10000)
        self.entries: deque = deque(maxlen=self.max_entries)
        self._next_id = 1
        self.total_recorded = 0

    def record(self, action: Dict[str, Any],
               before: Dict[str, Any]) -> Dict[str, Any]:
        entry = {
            "id": self._next_id,
            "time": time.time(),
            "action": _mapping(action, "action"),
            "before": _mapping(before, "before"),
            "rolled_back": False,
        }
        self._next_id += 1
        self.total_recorded += 1
        self.entries.append(entry)
        return copy.deepcopy(entry)

    def rollback_plan(self) -> List[Dict[str, Any]]:
        return [copy.deepcopy(entry) for entry in reversed(self.entries)
                if not entry["rolled_back"]]

    def mark_rolled_back(self, entry_id: int) -> bool:
        if isinstance(entry_id, bool) or not isinstance(entry_id, int):
            raise ValueError("entry id must be a whole number")
        for entry in self.entries:
            if entry["id"] == entry_id:
                entry["rolled_back"] = True
                return True
        return False


class SkillReplay:
    """Bounded storage for taught action lists.

    Returning a stored list is not replay. Execution and verification
    belong to the live runtime.
    """

    def __init__(self, max_skills: int = MAX_SKILLS,
                 max_actions: int = MAX_SKILL_ACTIONS) -> None:
        self.max_skills = _bounded_limit(max_skills, "max skills", 1000)
        self.max_actions = _bounded_limit(max_actions, "max actions", 10000)
        self.skills: Dict[str, Dict[str, Any]] = {}

    def teach(self, name: str, actions: List[Dict[str, Any]],
              replace: bool = False) -> Dict[str, Any]:
        clean_name = _text(name, "skill name", MAX_NAME_LENGTH)
        if not isinstance(replace, bool):
            raise ValueError("replace must be true or false")
        if clean_name in self.skills and not replace:
            raise ValueError("skill already exists")
        if clean_name not in self.skills and len(self.skills) >= self.max_skills:
            raise RuntimeError("skill limit reached")
        if not isinstance(actions, list) or not actions:
            raise ValueError("actions must be a nonempty list")
        if len(actions) > self.max_actions:
            raise ValueError("actions exceed the supported limit")
        clean_actions = [_mapping(action, "action") for action in actions]
        try:
            encoded = json.dumps(clean_actions, sort_keys=True,
                                 allow_nan=False).encode()
        except (TypeError, ValueError) as exc:
            raise ValueError("actions must contain JSON values") from exc
        skill = {
            "name": clean_name,
            "actions": clean_actions,
            "digest": hashlib.sha256(encoded).hexdigest(),
            "stored_only": True,
            "deterministic_replay": False,
            "model_in_loop_on_replay": None,
        }
        self.skills[clean_name] = skill
        return copy.deepcopy(skill)

    def replay(self, name: str) -> Dict[str, Any]:
        clean_name = _text(name, "skill name", MAX_NAME_LENGTH)
        if clean_name not in self.skills:
            raise KeyError(clean_name)
        return {
            "skill": clean_name,
            "actions": copy.deepcopy(self.skills[clean_name]["actions"]),
            "deterministic": False,
            "executed": False,
            "note": "stored actions returned for the live runtime to run",
        }


class VerificationLayer:
    """Compare supplied before and after facts without inventing proof."""

    def verify(self, before: Dict[str, Any], after: Dict[str, Any],
               expectation: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        clean_before = _mapping(before, "before")
        clean_after = _mapping(after, "after")
        clean_expectation = (None if expectation is None else
                             _mapping(expectation, "expectation"))
        comparable = [key for key in ("frame_hash", "active_window")
                      if key in clean_before and key in clean_after]
        changed = None
        if comparable:
            changed = any(clean_before[key] != clean_after[key]
                          for key in comparable)
        expected = None
        if clean_expectation:
            expected = all(key in clean_after and
                           clean_after[key] == value
                           for key, value in clean_expectation.items())
        if expected is not None:
            passed = bool(expected)
            reason = "expectation matched" if passed else "expectation did not match"
        elif changed is None:
            passed = False
            reason = "no comparable before and after facts were supplied"
        else:
            passed = bool(changed)
            reason = "supplied facts changed" if passed else "supplied facts did not change"
        return {
            "changed": changed,
            "expected": expected,
            "passed": passed,
            "independent": False,
            "reason": reason,
            "recovery": None if passed else "observe and decide again",
        }


class VoiceDuplex:
    """Voice event records only.

    Words in a transcript never become commands here. Phoenix decides
    meaning in the live runtime, so every event asks for that decision
    and nothing executes from this class.
    """

    def __init__(self) -> None:
        self.listening = False
        self.speaking = False
        self.partial = ""
        self.final = ""
        self.interrupted = False

    def set_listening(self, listening: bool) -> Dict[str, Any]:
        if not isinstance(listening, bool):
            raise ValueError("listening must be true or false")
        self.listening = listening
        return self.snapshot()

    def set_speaking(self, speaking: bool) -> Dict[str, Any]:
        if not isinstance(speaking, bool):
            raise ValueError("speaking must be true or false")
        self.speaking = speaking
        return self.snapshot()

    def partial_event(self, text: str) -> Dict[str, Any]:
        self.partial = _text(text, "partial transcript", allow_empty=True)
        self.listening = True
        return {
            "partial": self.partial,
            "prepare_action": False,
            "execute_now": False,
            "decision_required": True,
        }

    def final_event(self, text: str,
                    full_takeover: bool = False) -> Dict[str, Any]:
        if not isinstance(full_takeover, bool):
            raise ValueError("full takeover must be true or false")
        self.final = _text(text, "final transcript", allow_empty=True)
        self.partial = ""
        self.listening = False
        return {
            "final": self.final,
            "execute_now": False,
            "decision_required": True,
            "approval_needed": True,
            "takeover_verified": False,
            "spoken_reply": False,
        }

    def barge_in(self, text: str) -> Dict[str, Any]:
        clean_text = _text(text, "transcript", allow_empty=True)
        self.speaking = False
        self.interrupted = True
        self.partial = clean_text
        return {
            "interrupted": True,
            "new_instruction": clean_text,
            "stop_speaking": True,
            "redirect": False,
            "execute_now": False,
            "decision_required": True,
        }

    def snapshot(self) -> Dict[str, Any]:
        return {
            "listening": self.listening,
            "speaking": self.speaking,
            "partial": self.partial,
            "final": self.final,
            "interrupted": self.interrupted,
            "execute_now": False,
            "decision_required": True,
        }


class ProvenanceMemory:
    """Bounded local notes with the source each caller supplied."""

    def __init__(self, max_items: int = MAX_MEMORY_ITEMS) -> None:
        self.max_items = _bounded_limit(max_items, "max items", 10000)
        self.items: deque = deque(maxlen=self.max_items)
        self.total_remembered = 0

    def remember(self, text: str, source: str) -> Dict[str, Any]:
        clean_text = _text(text, "memory text")
        clean_source = _text(source, "memory source", MAX_NAME_LENGTH)
        for item in self.items:
            if item["text"] == clean_text and item["source"] == clean_source:
                result = copy.deepcopy(item)
                result["duplicate"] = True
                return result
        item = {
            "text": clean_text,
            "source": clean_source,
            "time": time.time(),
            "visible_to_user": True,
            "forgettable": True,
            "duplicate": False,
        }
        self.items.append(item)
        self.total_remembered += 1
        return copy.deepcopy(item)

    def forget(self, text: str) -> int:
        clean_text = _text(text, "memory text")
        before = len(self.items)
        kept = [item for item in self.items if item["text"] != clean_text]
        self.items.clear()
        self.items.extend(kept)
        return before - len(self.items)


class ExtremePhoenix:
    """Facade for the local helpers in this module."""

    def __init__(self, max_sessions: int = MAX_SESSIONS) -> None:
        self.max_sessions = _bounded_limit(max_sessions, "max sessions", 128)
        self.latency = LatencyBudget()
        self.router = HybridRouter()
        self.planner = SpeculativePlanner()
        self.journal = UndoJournal()
        self.skills = SkillReplay()
        self.verifier = VerificationLayer()
        self.voice = VoiceDuplex()
        self.memory = ProvenanceMemory()
        self.sessions: Dict[str, Dict[str, Any]] = {}

    def capability_report(self) -> Dict[str, Any]:
        return {
            "scope": "local planning and record keeping only",
            "hybrid_path_choice": True,
            "speculative_branch_plans": True,
            "speculative_parallel_branches": False,
            "undo_journal_records": True,
            "undo_journal_rollback": False,
            "session_registry": True,
            "multi_session_parallel": False,
            "voice_event_records": True,
            "full_duplex_voice": False,
            "spoken_replies": False,
            "verification_checks": True,
            "independent_verification": False,
            "teach_skill_storage": True,
            "teach_skill_replay": False,
            "provenance_memory": True,
            "ghost_preview_plan": True,
            "ghost_preview": False,
            "confidence_heatmap": False,
            "risk_scored_actions": False,
            "never_retake_pointer_without_resume": False,
            "latency_sample_report": True,
            "live_latency_hud": False,
            "adaptive_stream_routing": False,
            "open_benchmark_traces": False,
            "windows_first": False,
            "keyword_commands": False,
            "no_api_key": True,
            "no_tailscale": True,
        }

    def start_session(self, name: str) -> Dict[str, Any]:
        clean_name = _text(name, "session name", MAX_NAME_LENGTH)
        if clean_name in self.sessions:
            raise ValueError("session already exists")
        if len(self.sessions) >= self.max_sessions:
            raise RuntimeError("session limit reached")
        session = {
            "name": clean_name,
            "started": time.time(),
            "state": "registered",
            "background": False,
            "executed_by_this_module": False,
        }
        self.sessions[clean_name] = session
        return copy.deepcopy(session)

    def end_session(self, name: str) -> bool:
        clean_name = _text(name, "session name", MAX_NAME_LENGTH)
        return self.sessions.pop(clean_name, None) is not None

    def list_sessions(self) -> List[Dict[str, Any]]:
        return [copy.deepcopy(session) for session in self.sessions.values()]

    def ghost_preview(self, target: Dict[str, Any]) -> Dict[str, Any]:
        clean_target = _mapping(target, "target")
        route = self.router.choose(clean_target)
        name = clean_target.get("name")
        return {
            "target": (name.strip()[:MAX_NAME_LENGTH]
                       if isinstance(name, str) and name.strip() else None),
            "route": route,
            "ghost_cursor": False,
            "preview_rendered": False,
            "confidence_heatmap": False,
            "click_after_preview_ms": None,
        }


class CompanionCursor:
    """Companion cursor state record with a bounded trail.

    This class records state and mode policy. It does not move a real
    pointer or render an overlay.
    """

    STATES = {
        "idle": {"label": "Idle", "motion": "follow_user_cursor", "ring": "thin", "trail": False},
        "listening": {"label": "Listening", "motion": "voice_rings", "ring": "pulsing", "trail": False},
        "thinking": {"label": "Thinking", "motion": "shimmer", "ring": "rotating", "trail": False},
        "working": {"label": "Working", "motion": "fly_to_target", "ring": "locked", "trail": True},
        "paused": {"label": "Paused", "motion": "hold_position", "ring": "double", "trail": False},
        "error": {"label": "Error", "motion": "shake_once", "ring": "broken", "trail": False},
        "done": {"label": "Done", "motion": "land_and_verify", "ring": "solid", "trail": False},
    }
    MODES = {
        "dry_run": {"acts": False, "pointer_moves": False, "companion": True},
        "background": {"acts": True, "pointer_moves": False, "companion": True},
        "drive": {"acts": True, "pointer_moves": True, "companion": True},
        "guide": {"acts": False, "pointer_moves": False, "companion": True, "draw": True},
        "full_takeover": {"acts": True, "pointer_moves": True, "companion": True, "voice_direct": True},
    }

    def __init__(self, max_trail_points: int = MAX_TRAIL_POINTS) -> None:
        self.max_trail_points = _bounded_limit(
            max_trail_points, "max trail points", 1000)
        self.state = "idle"
        self.mode = "dry_run"
        self.position = {"x": 0.0, "y": 0.0}
        self.target: Optional[Dict[str, Any]] = None
        self.trail: deque = deque(maxlen=self.max_trail_points)

    def set_state(self, state: str,
                  target: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        if state not in self.STATES:
            raise ValueError("unknown companion cursor state")
        clean_target = None
        if target is not None:
            clean_target = _mapping(target, "target")
            for axis in ("x", "y"):
                if axis in clean_target:
                    clean_target[axis] = _finite(
                        clean_target[axis], "target " + axis,
                        -100000.0, 100000.0)
            if "name" in clean_target:
                clean_target["name"] = _text(
                    clean_target["name"], "target name", MAX_NAME_LENGTH)
        self.state = state
        if clean_target is not None:
            self.target = clean_target
            self.trail.append({
                "from": dict(self.position),
                "to": copy.deepcopy(clean_target),
                "state": state,
                "time": time.time(),
            })
            self.position = {
                "x": clean_target.get("x", self.position["x"]),
                "y": clean_target.get("y", self.position["y"]),
            }
        return {
            "state": state,
            "design": copy.deepcopy(self.STATES[state]),
            "mode": self.mode,
            "position": dict(self.position),
            "target": copy.deepcopy(self.target),
            "trail_points": len(self.trail),
            "black_and_white": True,
            "rendered_by_this_module": False,
            "pointer_moved_by_this_module": False,
        }

    def set_mode(self, mode: str) -> Dict[str, Any]:
        if mode not in self.MODES:
            raise ValueError("unknown companion cursor mode")
        self.mode = mode
        return {"mode": mode, "rules": copy.deepcopy(self.MODES[mode]),
                "armed_by_this_module": False}


class SixClocks:
    """Add six supplied timing values and name the slowest one."""

    def record(self, observation_ms: float, transport_ms: float,
               inference_ms: float, dispatch_ms: float,
               app_response_ms: float, feedback_ms: float) -> Dict[str, Any]:
        values = {
            "observation_ms": _finite(observation_ms, "observation ms", 0.0),
            "transport_ms": _finite(transport_ms, "transport ms", 0.0),
            "inference_ms": _finite(inference_ms, "inference ms", 0.0),
            "dispatch_ms": _finite(dispatch_ms, "dispatch ms", 0.0),
            "app_response_ms": _finite(app_response_ms, "app response ms", 0.0),
            "feedback_ms": _finite(feedback_ms, "feedback ms", 0.0),
        }
        values["total_ms"] = round(sum(values.values()), 3)
        values["slowest"] = max(
            (key for key in values if key != "total_ms"),
            key=lambda key: values[key])
        return values

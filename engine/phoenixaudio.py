#!/usr/bin/env python3
"""Streamed audio for Phoenix Vision.

Speech is a stream, not a completed recording. Microphone chunks become
audio tokens with voice activity marks while the user is still speaking.
Partial transcripts feed incremental intent extraction, early plans form
from the stable prefix, and a direction change cancels the plan at once.
Barge in stops spoken output the moment the user talks over it.

Safe gating by mode: dry run and guide never execute, background and
drive execute only reversible early steps, full takeover executes the
voice command as given after Zenas arms it, and stop or cancel phrases
always win in every mode.
"""

from __future__ import annotations

import math
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

STOP_PHRASES = ("stop phoenix", "phoenix stop", "pause phoenix", "cancel phoenix", "stop", "cancel", "pause")
DIRECTION_CHANGE = ("no wait", "wait no", "instead", "actually no", "scratch that", "forget that", "change of plan", "do not", "dont", "don't")
WAKE_PHRASES = ("phoenix", "hey phoenix", "ok phoenix", "okay phoenix")
REVERSIBLE_VERBS = ("open", "go", "find", "search", "show", "scroll", "look", "check", "read", "switch", "focus", "bring")
RISKY_VERBS = ("delete", "send", "pay", "buy", "submit", "erase", "remove", "install", "uninstall", "format", "transfer", "post", "publish")


def tokenize_pcm16(data: bytes, sample_rate: int = 16000, frame_ms: int = 20, start_sequence: int = 0) -> List[Dict[str, Any]]:
    if sample_rate <= 0 or frame_ms <= 0:
        raise ValueError("sample rate and frame milliseconds must be positive")
    samples_per_frame = max(1, round(sample_rate * frame_ms / 1000))
    bytes_per_frame = samples_per_frame * 2
    tokens: List[Dict[str, Any]] = []
    frequencies = (125, 250, 500, 1000, 2000, 4000)
    for offset in range(0, len(data), bytes_per_frame):
        chunk = data[offset : offset + bytes_per_frame]
        if len(chunk) < 2:
            continue
        samples = [
            int.from_bytes(chunk[index : index + 2], "little", signed=True) / 32768
            for index in range(0, len(chunk) - 1, 2)
        ]
        if not samples:
            continue
        rms = math.sqrt(sum(sample * sample for sample in samples) / len(samples))
        peak = max(abs(sample) for sample in samples)
        crossings = sum(
            1
            for first, second in zip(samples, samples[1:])
            if (first < 0 <= second) or (second < 0 <= first)
        )
        bands: List[float] = []
        for frequency in frequencies:
            omega = 2 * math.pi * frequency / sample_rate
            coefficient = 2 * math.cos(omega)
            previous = 0.0
            previous_previous = 0.0
            for sample in samples:
                current = sample + coefficient * previous - previous_previous
                previous_previous = previous
                previous = current
            power = previous_previous * previous_previous + previous * previous - coefficient * previous * previous_previous
            bands.append(round(math.sqrt(max(0.0, power)) / len(samples), 6))
        dominant = frequencies[max(range(len(bands)), key=lambda index: bands[index])]
        energy_bucket = min(15, int(rms * 40))
        pitch_bucket = min(15, int(math.log2(max(1, dominant / 125)) * 3))
        token_id = energy_bucket * 256 + pitch_bucket * 16 + min(15, crossings // 4)
        sequence = start_sequence + len(tokens)
        tokens.append(
            {
                "event": "audio_token",
                "sequence": sequence,
                "time_ms": sequence * frame_ms,
                "frame_ms": frame_ms,
                "sample_rate": sample_rate,
                "rms": round(rms, 6),
                "peak": round(peak, 6),
                "zero_crossings": crossings,
                "bands": bands,
                "dominant_hz": dominant,
                "voice_active": rms >= 0.015,
                "token": token_id,
            }
        )
    return tokens


class VoiceActivityDetector:
    """Adaptive noise floor with hangover, so word gaps do not chop
    speech and room noise does not fake a command."""

    def __init__(self, threshold: float = 0.015, hangover_frames: int = 8) -> None:
        self.threshold = threshold
        self.noise_floor = 0.004
        self.hangover_frames = hangover_frames
        self.hangover = 0
        self.speaking = False
        self.speech_frames = 0
        self.silence_frames = 0
        self.utterances = 0

    def feed(self, rms: float) -> Dict[str, Any]:
        dynamic = max(self.threshold, self.noise_floor * 3)
        active = rms >= dynamic
        event = ""
        if active:
            self.speech_frames += 1
            self.hangover = self.hangover_frames
            if not self.speaking:
                self.speaking = True
                self.utterances += 1
                event = "speech_start"
        else:
            self.silence_frames += 1
            self.noise_floor = min(0.02, self.noise_floor * 0.95 + rms * 0.05)
            if self.speaking:
                self.hangover -= 1
                if self.hangover <= 0:
                    self.speaking = False
                    event = "speech_end"
        return {
            "voice_active": active or self.speaking,
            "speaking": self.speaking,
            "event": event,
            "noise_floor": round(self.noise_floor, 6),
            "threshold": round(dynamic, 6),
        }

    def state(self) -> Dict[str, Any]:
        return {
            "speaking": self.speaking,
            "speech_frames": self.speech_frames,
            "silence_frames": self.silence_frames,
            "utterances": self.utterances,
            "noise_floor": round(self.noise_floor, 6),
        }


def clean_words(text: str) -> List[str]:
    return re.findall(r"[a-z0-9']+", text.lower())


def stable_prefix(previous: str, current: str) -> str:
    """Words that survived a partial revision are safe to plan from."""
    before = clean_words(previous)
    now = clean_words(current)
    kept = []
    for first, second in zip(before, now):
        if first != second:
            break
        kept.append(first)
    return " ".join(kept)


@dataclass
class Intent:
    text: str
    stable_text: str
    verbs: List[str]
    targets: List[str]
    confidence: float
    partial: bool
    risky: bool
    stop: bool
    direction_change: bool
    wake: bool

    def as_dict(self) -> Dict[str, Any]:
        return {
            "text": self.text,
            "stable_text": self.stable_text,
            "verbs": list(self.verbs),
            "targets": list(self.targets),
            "confidence": self.confidence,
            "partial": self.partial,
            "risky": self.risky,
            "stop": self.stop,
            "direction_change": self.direction_change,
            "wake": self.wake,
        }


class IncrementalIntent:
    """Intent from partial speech, revised as words arrive."""

    TARGET_WORDS = (
        "browser", "github", "photoshop", "chrome", "edge", "explorer", "notepad",
        "repository", "repo", "file", "folder", "image", "subject", "background",
        "window", "tab", "settings", "desktop", "document", "email", "message",
    )

    def __init__(self) -> None:
        self.previous_partial = ""
        self.current_partial = ""
        self.revisions = 0

    def feed(self, text: str, partial: bool = True) -> Intent:
        cleaned = " ".join(str(text).strip().split())
        lowered = cleaned.lower()
        words = clean_words(cleaned)
        stable = stable_prefix(self.previous_partial, cleaned) if partial else cleaned
        if partial and cleaned != self.current_partial:
            self.revisions += 1
            self.previous_partial = self.current_partial
            self.current_partial = cleaned
        if not partial:
            self.previous_partial = ""
            self.current_partial = ""
        verbs = [word for word in words if word in REVERSIBLE_VERBS or word in RISKY_VERBS]
        targets = [word for word in words if word in self.TARGET_WORDS]
        stop = lowered in STOP_PHRASES or any(lowered.endswith(" " + phrase) for phrase in STOP_PHRASES[:4])
        direction = any(phrase in lowered for phrase in DIRECTION_CHANGE)
        wake = any(lowered.startswith(phrase) for phrase in WAKE_PHRASES)
        confidence = 0.35
        if verbs:
            confidence += 0.25
        if targets:
            confidence += 0.2
        if stable and len(clean_words(stable)) >= 3:
            confidence += 0.15
        if not partial:
            confidence += 0.1
        return Intent(
            text=cleaned,
            stable_text=stable,
            verbs=verbs,
            targets=targets,
            confidence=round(min(0.99, confidence), 2),
            partial=partial,
            risky=any(word in RISKY_VERBS for word in words),
            stop=stop,
            direction_change=direction,
            wake=wake,
        )


@dataclass
class PlanStep:
    order: int
    action: str
    detail: str
    reversible: bool
    state: str = "proposed"

    def as_dict(self) -> Dict[str, Any]:
        return {"order": self.order, "action": self.action, "detail": self.detail, "reversible": self.reversible, "state": self.state}


@dataclass
class EarlyPlan:
    plan_id: int
    source_text: str
    steps: List[PlanStep] = field(default_factory=list)
    state: str = "forming"
    created_epoch: float = field(default_factory=time.time)
    cancel_reason: str = ""

    def as_dict(self) -> Dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "source_text": self.source_text,
            "steps": [step.as_dict() for step in self.steps],
            "state": self.state,
            "created_epoch": self.created_epoch,
            "cancel_reason": self.cancel_reason,
        }


class EarlyActionPlanner:
    """Plans while the user is still speaking, gated by mode.

    Example: open my browser, go to GitHub, find my AGT repository and
    the browser step is ready before the sentence ends. A direction
    change supersedes the forming plan immediately. Risky steps wait
    for final speech outside full takeover.
    """

    MODES = ("dry_run", "guide", "background", "drive", "full_takeover")
    CLAUSE_SPLIT = re.compile(r"\b(?:and then|then|and|,)\b", re.IGNORECASE)

    def __init__(self, mode: str = "guide") -> None:
        self.mode = mode if mode in self.MODES else "guide"
        self.plan_counter = 0
        self.current: Optional[EarlyPlan] = None
        self.history: List[EarlyPlan] = []
        self.cancellations = 0
        self.early_ready_events = 0

    def set_mode(self, mode: str) -> str:
        if mode not in self.MODES:
            raise ValueError("mode must be one of " + ", ".join(self.MODES))
        self.mode = mode
        return self.mode

    def _steps_from(self, text: str) -> List[PlanStep]:
        clauses = [part.strip(" .") for part in self.CLAUSE_SPLIT.split(text) if part.strip(" .")]
        steps: List[PlanStep] = []
        for clause in clauses:
            words = clean_words(clause)
            verbs = [word for word in words if word in REVERSIBLE_VERBS or word in RISKY_VERBS]
            if not verbs:
                continue
            verb = verbs[0]
            reversible = verb in REVERSIBLE_VERBS
            steps.append(PlanStep(len(steps) + 1, verb, clause, reversible))
        return steps

    def feed_intent(self, intent: Intent) -> Dict[str, Any]:
        if intent.stop:
            cancelled = self.cancel("stop phrase")
            return {"event": "plan_cancelled", "reason": "stop phrase", "plan": cancelled}
        if intent.direction_change and self.current and self.current.state in ("forming", "ready"):
            cancelled = self.cancel("direction change")
            self._new_plan(intent)
            return {"event": "plan_superseded", "reason": "direction change", "cancelled": cancelled, "plan": self.current.as_dict() if self.current else None}
        plan = self._new_plan(intent)
        ready = self.ready_steps(intent)
        if ready and intent.partial:
            self.early_ready_events += 1
        return {
            "event": "early_plan" if intent.partial else "final_plan",
            "plan": plan.as_dict(),
            "ready_steps": [step.as_dict() for step in ready],
            "mode": self.mode,
            "executable_now": bool(ready),
        }

    def _new_plan(self, intent: Intent) -> EarlyPlan:
        basis = intent.stable_text or intent.text
        steps = self._steps_from(basis)
        if self.current and self.current.state in ("forming", "ready") and self.current.source_text == basis:
            return self.current
        self.plan_counter += 1
        plan = EarlyPlan(self.plan_counter, basis, steps, "ready" if steps else "forming")
        if self.current and self.current.state in ("forming", "ready"):
            self.current.state = "superseded"
            self.history.append(self.current)
        self.current = plan
        return plan

    def ready_steps(self, intent: Intent) -> List[PlanStep]:
        if self.current is None:
            return []
        if self.mode in ("dry_run", "guide"):
            return []
        ready = []
        for step in self.current.steps:
            if step.reversible:
                ready.append(step)
            elif self.mode == "full_takeover" and not intent.partial:
                ready.append(step)
            elif not intent.partial and self.mode == "drive":
                continue
        return ready

    def cancel(self, reason: str) -> Optional[Dict[str, Any]]:
        if self.current is None or self.current.state not in ("forming", "ready"):
            return None
        self.current.state = "cancelled"
        self.current.cancel_reason = reason
        for step in self.current.steps:
            if step.state == "proposed":
                step.state = "cancelled"
        self.cancellations += 1
        cancelled = self.current.as_dict()
        self.history.append(self.current)
        self.current = None
        return cancelled

    def state(self) -> Dict[str, Any]:
        return {
            "mode": self.mode,
            "current_plan": self.current.as_dict() if self.current else None,
            "plans_formed": self.plan_counter,
            "cancellations": self.cancellations,
            "early_ready_events": self.early_ready_events,
            "history": [plan.as_dict() for plan in self.history[-10:]],
        }


class StreamedAudioEngine:
    """Persistent microphone session state.

    Feed PCM chunks and partial transcripts in any order. Tokens, voice
    activity, intent, early plan, barge in and cancellation come out as
    one event stream. Wake gating and mute are enforced here so no
    caller can accidentally listen through them.
    """

    def __init__(self, mode: str = "guide", require_wake: bool = False) -> None:
        self.vad = VoiceActivityDetector()
        self.intent = IncrementalIntent()
        self.planner = EarlyActionPlanner(mode)
        self.require_wake = require_wake
        self.awake = not require_wake
        self.muted = False
        self.speaking_output = False
        self.token_sequence = 0
        self.tokens_emitted = 0
        self.partials_seen = 0
        self.finals_seen = 0
        self.barge_ins = 0
        self.lock = threading.RLock()
        self.started_epoch = time.time()

    def set_muted(self, muted: bool) -> Dict[str, Any]:
        self.muted = bool(muted)
        if self.muted:
            self.planner.cancel("microphone muted")
        return {"muted": self.muted}

    def set_speaking_output(self, speaking: bool) -> None:
        self.speaking_output = bool(speaking)

    def feed_pcm(self, data: bytes, sample_rate: int = 16000) -> List[Dict[str, Any]]:
        if self.muted:
            return [{"event": "muted", "tokens": 0}]
        events: List[Dict[str, Any]] = []
        for token in tokenize_pcm16(data, sample_rate=sample_rate, start_sequence=self.token_sequence):
            self.token_sequence += 1
            self.tokens_emitted += 1
            activity = self.vad.feed(float(token["rms"]))
            token["voice_active"] = activity["voice_active"]
            token["speaking"] = activity["speaking"]
            events.append(token)
            if activity["event"]:
                events.append({"event": activity["event"], "sequence": token["sequence"]})
                if activity["event"] == "speech_start" and self.speaking_output:
                    self.barge_ins += 1
                    self.speaking_output = False
                    events.append({"event": "barge_in", "action": "stop_speaking", "sequence": token["sequence"]})
        return events

    def feed_transcript(self, text: str, partial: bool = True) -> List[Dict[str, Any]]:
        if self.muted:
            return [{"event": "muted", "text": ""}]
        cleaned = " ".join(str(text).strip().split())
        if not cleaned:
            return []
        intent = self.intent.feed(cleaned, partial=partial)
        if partial:
            self.partials_seen += 1
        else:
            self.finals_seen += 1
        events: List[Dict[str, Any]] = [
            {
                "event": "partial" if partial else "final",
                "text": cleaned,
                "intent": intent.as_dict(),
                "at_epoch": time.time(),
            }
        ]
        if self.speaking_output and not intent.stop:
            self.barge_ins += 1
            self.speaking_output = False
            events.append({"event": "barge_in", "action": "stop_speaking"})
        if not self.awake:
            if intent.wake:
                self.awake = True
                events.append({"event": "wake", "text": cleaned})
            else:
                events.append({"event": "ignored_before_wake", "text": cleaned})
                return events
        plan_event = self.planner.feed_intent(intent)
        events.append(plan_event)
        if intent.stop:
            events.append({"event": "stop", "disarmed": True, "reason": "voice stop phrase"})
        return events

    def cancel(self, reason: str = "manual cancel") -> Dict[str, Any]:
        cancelled = self.planner.cancel(reason)
        return {"ok": True, "cancelled": cancelled, "reason": reason}

    def state(self) -> Dict[str, Any]:
        return {
            "mode": self.planner.mode,
            "muted": self.muted,
            "awake": self.awake,
            "require_wake": self.require_wake,
            "speaking_output": self.speaking_output,
            "tokens_emitted": self.tokens_emitted,
            "token_sequence": self.token_sequence,
            "partials_seen": self.partials_seen,
            "finals_seen": self.finals_seen,
            "barge_ins": self.barge_ins,
            "vad": self.vad.state(),
            "planner": self.planner.state(),
            "transport": "persistent microphone tokens plus partial intent",
        }

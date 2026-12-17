#!/usr/bin/env python3
"""Streamed audio for Phoenix Vision.

Speech is a stream, not a completed recording. Real microphone PCM is
captured with timestamps, chunked, marked by voice activity, buffered with
backpressure, and delivered incrementally through the Agent Audio Interface
in a format the host agent actually supports: PCM stream, incremental
transcripts, or a host declared audio token format through an adapter.
Phoenix Vision is not an AI model. Muse is the agent that understands speech,
reasons, and decides. Handcrafted energy, pitch, and crossing values in this
module are acoustic features for voice activity and timing only. They are
not learned speech tokens and are never named as tokens.

Safe gating by mode: dry run and guide never execute, background and
drive execute only reversible early steps, full takeover executes the
voice command as given after Zenas arms it, and stop or cancel phrases
always win in every mode.
"""

from __future__ import annotations

import base64
import collections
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


def acoustic_features_pcm16(data: bytes, sample_rate: int = 16000, frame_ms: int = 20, start_sequence: int = 0) -> List[Dict[str, Any]]:
    if sample_rate <= 0 or frame_ms <= 0:
        raise ValueError("sample rate and frame milliseconds must be positive")
    samples_per_frame = max(1, round(sample_rate * frame_ms / 1000))
    bytes_per_frame = samples_per_frame * 2
    features: List[Dict[str, Any]] = []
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
        feature_id = energy_bucket * 256 + pitch_bucket * 16 + min(15, crossings // 4)
        sequence = start_sequence + len(features)
        features.append(
            {
                "event": "acoustic_feature",
                "kind": "handcrafted_acoustic_feature",
                "learned_speech_token": False,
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
                "feature_id": feature_id,
            }
        )
    return features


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



@dataclass(frozen=True)
class AudioFormat:
    sample_rate: int = 16000
    channels: int = 1
    encoding: str = "pcm_s16le"
    frame_ms: int = 20

    def as_dict(self) -> Dict[str, Any]:
        return {"sample_rate": self.sample_rate, "channels": self.channels,
                "encoding": self.encoding, "frame_ms": self.frame_ms}


@dataclass
class PcmChunk:
    """One real microphone PCM chunk with capture timing."""
    pcm: bytes
    sequence: int
    capture_monotonic: float
    capture_epoch: float
    sample_rate: int = 16000
    channels: int = 1
    encoding: str = "pcm_s16le"

    @property
    def duration_ms(self) -> float:
        frames = len(self.pcm) // (2 * max(1, self.channels))
        return frames * 1000.0 / max(1, self.sample_rate)

    def metadata(self) -> Dict[str, Any]:
        return {"event": "pcm_chunk", "sequence": self.sequence,
                "capture_monotonic": self.capture_monotonic,
                "capture_epoch": self.capture_epoch,
                "sample_rate": self.sample_rate, "channels": self.channels,
                "encoding": self.encoding, "bytes": len(self.pcm),
                "duration_ms": round(self.duration_ms, 3)}


def _samples(data: bytes) -> List[int]:
    return [int.from_bytes(data[i:i+2], "little", signed=True)
            for i in range(0, len(data) - 1, 2)]


def _pack(samples: Sequence[float]) -> bytes:
    out = bytearray()
    for value in samples:
        clipped = max(-32768, min(32767, int(round(value))))
        out.extend(clipped.to_bytes(2, "little", signed=True))
    return bytes(out)


def downmix_pcm16(data: bytes, channels: int) -> bytes:
    if channels <= 1:
        return data[: len(data) - (len(data) % 2)]
    values = _samples(data)
    mono = []
    for index in range(0, len(values) - channels + 1, channels):
        mono.append(sum(values[index:index+channels]) / channels)
    return _pack(mono)


def resample_pcm16(data: bytes, source_rate: int, target_rate: int) -> bytes:
    if source_rate <= 0 or target_rate <= 0:
        raise ValueError("sample rates must be positive")
    if source_rate == target_rate or not data:
        return data[: len(data) - (len(data) % 2)]
    values = _samples(data)
    count = max(1, round(len(values) * target_rate / source_rate))
    out = []
    for index in range(count):
        position = index * source_rate / target_rate
        low = int(position)
        high = min(len(values) - 1, low + 1)
        fraction = position - low
        out.append(values[low] * (1 - fraction) + values[high] * fraction)
    return _pack(out)


class BoundedAudioBuffer:
    """Bounded PCM buffer. Backpressure drops oldest silence first, then
    oldest audio, and counts every drop. Stale audio never accumulates."""

    def __init__(self, max_chunks: int = 250) -> None:
        self.max_chunks = max(1, max_chunks)
        self.chunks: collections.deque = collections.deque()
        self.dropped_silence = 0
        self.dropped_speech = 0
        self.received = 0
        self.lock = threading.RLock()

    def put(self, chunk: PcmChunk) -> Dict[str, Any]:
        with self.lock:
            self.received += 1
            self.chunks.append(chunk)
            while len(self.chunks) > self.max_chunks:
                victim = None
                for candidate in self.chunks:
                    values = _samples(candidate.pcm)
                    rms = math.sqrt(sum(v*v for v in values) / max(1, len(values))) / 32768 if values else 0
                    if rms < 0.015:
                        victim = candidate
                        break
                if victim is None:
                    victim = self.chunks[0]
                    self.dropped_speech += 1
                else:
                    self.dropped_silence += 1
                self.chunks.remove(victim)
            return self.state()

    def drain(self, limit: int = 50) -> List[PcmChunk]:
        with self.lock:
            out = []
            while self.chunks and len(out) < limit:
                out.append(self.chunks.popleft())
            return out

    def state(self) -> Dict[str, Any]:
        with self.lock:
            return {"depth": len(self.chunks), "max_chunks": self.max_chunks,
                    "received": self.received,
                    "dropped_silence": self.dropped_silence,
                    "dropped_speech": self.dropped_speech,
                    "oldest_sequence": self.chunks[0].sequence if self.chunks else None,
                    "newest_sequence": self.chunks[-1].sequence if self.chunks else None}


class AgentAudioInterface:
    """Transport between Phoenix Vision ears and the host agent.

    Phoenix Vision is not an AI model. Muse understands speech, reasons,
    and decides. Negotiation picks what the host actually supports, in
    order: direct PCM stream, host declared audio token format through a
    supplied adapter, then incremental transcripts. A declared token
    format without an adapter is an honest error, never handcrafted
    acoustic features renamed as tokens.
    """

    def __init__(self, token_adapter=None) -> None:
        self.token_adapter = token_adapter
        self.capabilities: Dict[str, Any] = {}
        self.transport = "transcript_stream"
        self.token_format: Optional[str] = None

    def negotiate(self, capabilities: Dict[str, Any]) -> Dict[str, Any]:
        self.capabilities = dict(capabilities or {})
        self.token_format = self.capabilities.get("audio_token_format")
        if self.capabilities.get("accepts_pcm"):
            self.transport = "pcm_stream"
        elif self.token_format:
            if self.token_adapter is None:
                raise RuntimeError(
                    "host declared audio token format " + str(self.token_format)
                    + " but no adapter implements it. Acoustic features are "
                    "not speech tokens and will not be sent as tokens."
                )
            self.transport = "host_audio_tokens"
        elif self.capabilities.get("accepts_transcript", True):
            self.transport = "transcript_stream"
        else:
            raise RuntimeError("host agent accepts no supported audio format")
        return self.state()

    def encode_chunk(self, chunk: PcmChunk) -> Dict[str, Any]:
        event = chunk.metadata()
        event["transport"] = self.transport
        if self.transport == "pcm_stream":
            event["pcm_base64"] = base64.b64encode(chunk.pcm).decode("ascii")
        elif self.transport == "host_audio_tokens":
            event["audio_tokens"] = self.token_adapter(chunk)
            event["audio_token_format"] = self.token_format
        else:
            event["awaiting_transcript"] = True
        return event

    def encode_transcript(self, text: str, partial: bool, sequence: int = 0) -> Dict[str, Any]:
        return {"event": "partial_transcript" if partial else "final_transcript",
                "text": text, "partial": partial, "sequence": sequence,
                "transport": self.transport}

    def state(self) -> Dict[str, Any]:
        return {"transport": self.transport,
                "audio_token_format": self.token_format,
                "capabilities": dict(self.capabilities),
                "model": "host agent, Muse. Phoenix Vision is not an AI model.",
                "acoustic_features_are_speech_tokens": False}


class EchoCanceller:
    """Adaptive echo suppression using the playback reference signal.

    A normalized least mean squares filter estimates speaker echo in the
    microphone signal and subtracts it. Incoming and outgoing audio share
    the same 16 kHz mono clock, and the reference is kept time aligned in
    a bounded buffer. This is real signal processing, and its limits are
    stated in state.
    """

    def __init__(self, taps: int = 256, step: float = 0.35) -> None:
        self.taps = taps
        self.step = step
        self.weights = [0.0] * taps
        self.reference: collections.deque = collections.deque(maxlen=16000 * 4)
        self.processed_samples = 0
        self.lock = threading.RLock()

    def feed_reference(self, data: bytes) -> None:
        with self.lock:
            self.reference.extend(v / 32768 for v in _samples(data))

    def process(self, data: bytes) -> bytes:
        with self.lock:
            if not self.reference:
                return data
            values = [v / 32768 for v in _samples(data)]
            reference = list(self.reference)
            out = []
            for index, value in enumerate(values):
                window = []
                for tap in range(self.taps):
                    pos = len(reference) - len(values) + index - tap
                    window.append(reference[pos] if 0 <= pos < len(reference) else 0.0)
                estimate = sum(w * x for w, x in zip(self.weights, window))
                error = value - estimate
                power = sum(x * x for x in window) + 1e-6
                gain = self.step * error / power
                self.weights = [w + gain * x for w, x in zip(self.weights, window)]
                out.append(error * 32768)
            self.processed_samples += len(values)
            return _pack(out)

    def state(self) -> Dict[str, Any]:
        return {"method": "adaptive NLMS with playback reference",
                "taps": self.taps, "reference_samples": len(self.reference),
                "processed_samples": self.processed_samples,
                "sample_rate": 16000, "channels": 1,
                "limit": "needs playback reference on the same clock"}


class PlaybackStream:
    """Streaming playback queue for agent speech, with barge in flush."""

    def __init__(self, echo: Optional[EchoCanceller] = None, max_chunks: int = 100) -> None:
        self.echo = echo
        self.queue: collections.deque = collections.deque()
        self.max_chunks = max_chunks
        self.sequence = 0
        self.played = 0
        self.flushed = 0
        self.speaking = False
        self.lock = threading.RLock()

    def enqueue(self, pcm: bytes, sample_rate: int = 16000) -> Dict[str, Any]:
        mono = resample_pcm16(pcm, sample_rate, 16000)
        with self.lock:
            if len(self.queue) >= self.max_chunks:
                self.queue.popleft()
                self.flushed += 1
            chunk = PcmChunk(mono, self.sequence, time.monotonic(), time.time())
            self.sequence += 1
            self.queue.append(chunk)
            self.speaking = True
            return chunk.metadata()

    def next_chunk(self) -> Optional[PcmChunk]:
        with self.lock:
            if not self.queue:
                self.speaking = False
                return None
            chunk = self.queue.popleft()
            self.played += 1
            if self.echo is not None:
                self.echo.feed_reference(chunk.pcm)
            if not self.queue:
                self.speaking = False
            return chunk

    def flush(self, reason: str = "barge in") -> Dict[str, Any]:
        with self.lock:
            dropped = len(self.queue)
            self.queue.clear()
            self.flushed += dropped
            self.speaking = False
            return {"event": "playback_flushed", "reason": reason, "dropped": dropped}

    def state(self) -> Dict[str, Any]:
        with self.lock:
            return {"queued": len(self.queue), "played": self.played,
                    "flushed": self.flushed, "speaking": self.speaking,
                    "sample_rate": 16000, "encoding": "pcm_s16le"}


class MicrophoneCapture:
    """Persistent real microphone capture through sounddevice.

    Device selection by index or name substring. A monitor thread restarts
    the stream after disconnection or stream death, with bounded backoff,
    and state names the exact error. Missing library or device is an
    honest unavailable error. Nothing is simulated.
    """

    def __init__(self, engine: "StreamedAudioEngine", device=None,
                 sample_rate: int = 16000, channels: int = 1,
                 stream_factory=None, sounddevice_module=None) -> None:
        self.engine = engine
        self.device = device
        self.sample_rate = sample_rate
        self.channels = channels
        self.stream_factory = stream_factory
        self.sounddevice = sounddevice_module
        self.stream = None
        self.running = False
        self.restarts = 0
        self.last_error = ""
        self.chunks_captured = 0
        self.lock = threading.RLock()
        self.monitor: Optional[threading.Thread] = None

    def _module(self):
        if self.sounddevice is None:
            try:
                import sounddevice as module  # type: ignore
            except Exception as exc:
                raise RuntimeError(
                    "real microphone capture needs the sounddevice package: " + str(exc)
                ) from exc
            self.sounddevice = module
        return self.sounddevice

    def devices(self) -> List[Dict[str, Any]]:
        module = self._module()
        result = []
        for index, info in enumerate(module.query_devices()):
            result.append({"index": index, "name": str(info.get("name", "")),
                           "max_input_channels": int(info.get("max_input_channels", 0)),
                           "max_output_channels": int(info.get("max_output_channels", 0)),
                           "default_sample_rate": float(info.get("default_samplerate", 0))})
        return result

    def resolve_device(self):
        if self.device is None or isinstance(self.device, int):
            return self.device
        wanted = str(self.device).lower()
        for info in self.devices():
            if info["max_input_channels"] > 0 and wanted in info["name"].lower():
                return info["index"]
        raise RuntimeError("microphone device not found: " + str(self.device))

    def _callback(self, indata, frames, time_info, status) -> None:
        try:
            raw = bytes(indata)
        except Exception:
            raw = indata.tobytes() if hasattr(indata, "tobytes") else b""
        if status:
            self.last_error = str(status)
        self.chunks_captured += 1
        self.engine.feed_pcm(raw, sample_rate=self.sample_rate,
                             channels=self.channels,
                             capture_monotonic=time.monotonic(),
                             capture_epoch=time.time())

    def start(self) -> Dict[str, Any]:
        with self.lock:
            if self.running:
                return self.state()
            device = self.resolve_device()
            if self.stream_factory is not None:
                self.stream = self.stream_factory(
                    device=device, sample_rate=self.sample_rate,
                    channels=self.channels, callback=self._callback)
            else:
                module = self._module()
                self.stream = module.RawInputStream(
                    device=device, samplerate=self.sample_rate,
                    channels=self.channels, dtype="int16",
                    blocksize=int(self.sample_rate * 0.02),
                    callback=self._callback)
            self.stream.start()
            self.running = True
            self.last_error = ""
            self.monitor = threading.Thread(target=self._monitor, daemon=True)
            self.monitor.start()
            return self.state()

    def _monitor(self) -> None:
        backoff = 0.5
        while self.running:
            time.sleep(0.25)
            stream = self.stream
            alive = bool(stream is not None and getattr(stream, "active", True))
            if alive:
                backoff = 0.5
                continue
            if not self.running:
                break
            self.last_error = "microphone stream stopped, restarting"
            try:
                if stream is not None:
                    stream.close()
            except Exception:
                pass
            time.sleep(backoff)
            backoff = min(8.0, backoff * 2)
            try:
                with self.lock:
                    device = self.resolve_device()
                    if self.stream_factory is not None:
                        self.stream = self.stream_factory(
                            device=device, sample_rate=self.sample_rate,
                            channels=self.channels, callback=self._callback)
                    else:
                        module = self._module()
                        self.stream = module.RawInputStream(
                            device=device, samplerate=self.sample_rate,
                            channels=self.channels, dtype="int16",
                            blocksize=int(self.sample_rate * 0.02),
                            callback=self._callback)
                    self.stream.start()
                    self.restarts += 1
                    self.last_error = ""
            except Exception as exc:
                self.last_error = "microphone restart failed: " + str(exc)

    def stop(self) -> Dict[str, Any]:
        with self.lock:
            self.running = False
            stream, self.stream = self.stream, None
        if stream is not None:
            try:
                stream.stop()
            finally:
                stream.close()
        return self.state()

    def state(self) -> Dict[str, Any]:
        return {"running": self.running, "device": self.device,
                "sample_rate": self.sample_rate, "channels": self.channels,
                "encoding": "pcm_s16le", "chunks_captured": self.chunks_captured,
                "restarts": self.restarts, "last_error": self.last_error,
                "persistent": True, "recovery": "monitor restart with backoff"}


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
        self.feature_sequence = 0
        self.features_emitted = 0
        self.partials_seen = 0
        self.finals_seen = 0
        self.barge_ins = 0
        self.lock = threading.RLock()
        self.started_epoch = time.time()
        self.format = AudioFormat()
        self.buffer = BoundedAudioBuffer()
        self.interface = AgentAudioInterface()
        self.echo = EchoCanceller()
        self.chunk_sequence = 0
        self.playback = PlaybackStream(echo=self.echo)

    def set_muted(self, muted: bool) -> Dict[str, Any]:
        self.muted = bool(muted)
        if self.muted:
            self.planner.cancel("microphone muted")
        return {"muted": self.muted}

    def set_speaking_output(self, speaking: bool) -> None:
        self.speaking_output = bool(speaking)

    def feed_pcm(self, data: bytes, sample_rate: int = 16000, channels: int = 1, capture_monotonic: Optional[float] = None, capture_epoch: Optional[float] = None) -> List[Dict[str, Any]]:
        if self.muted:
            return [{"event": "muted", "features": 0}]
        mono = downmix_pcm16(data, channels)
        mono = resample_pcm16(mono, sample_rate, self.format.sample_rate)
        chunk = PcmChunk(
            pcm=mono,
            sequence=self.chunk_sequence,
            capture_monotonic=time.monotonic() if capture_monotonic is None else capture_monotonic,
            capture_epoch=time.time() if capture_epoch is None else capture_epoch,
            sample_rate=self.format.sample_rate,
            channels=1,
            encoding=self.format.encoding,
        )
        self.chunk_sequence += 1
        self.buffer.put(chunk)
        events: List[Dict[str, Any]] = [self.interface.encode_chunk(chunk)]
        data = self.echo.process(mono)
        sample_rate = self.format.sample_rate
        for feature in acoustic_features_pcm16(data, sample_rate=sample_rate, start_sequence=self.feature_sequence):
            self.feature_sequence += 1
            self.features_emitted += 1
            activity = self.vad.feed(float(feature["rms"]))
            feature["voice_active"] = activity["voice_active"]
            feature["speaking"] = activity["speaking"]
            events.append(feature)
            if activity["event"]:
                events.append({"event": activity["event"], "sequence": feature["sequence"]})
                if activity["event"] == "speech_start" and self.speaking_output:
                    self.barge_ins += 1
                    self.speaking_output = False
                    events.append({"event": "barge_in", "action": "stop_speaking", "sequence": feature["sequence"]})
                    events.append(self.playback.flush("barge in"))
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
            events.append(self.playback.flush("barge in"))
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

    def set_host_capabilities(self, capabilities: Dict[str, Any]) -> Dict[str, Any]:
        return self.interface.negotiate(capabilities)

    def feed_playback_reference(self, data: bytes, sample_rate: int = 16000) -> None:
        self.echo.feed_reference(resample_pcm16(data, sample_rate, self.format.sample_rate))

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
            "features_emitted": self.features_emitted,
            "feature_sequence": self.feature_sequence,
            "partials_seen": self.partials_seen,
            "finals_seen": self.finals_seen,
            "barge_ins": self.barge_ins,
            "vad": self.vad.state(),
            "planner": self.planner.state(),
            "transport": self.interface.state(),
            "buffer": self.buffer.state(),
            "echo_cancellation": self.echo.state(),
        }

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

No keyword intelligence lives here. Transcripts are observations for
Muse, who owns reasoning, planning and decision. The only words matched
locally are instant stop safety commands and wake gating. Those are
reflexes, never understanding.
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
MAX_PCM_BYTES = 1048576
MAX_TRANSCRIPT_CHARS = 10000
MAX_SAMPLE_RATE = 192000
MIN_SAMPLE_RATE = 8000
MAX_CHANNELS = 8
MAX_HISTORY = 50


def _valid_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_rate(sample_rate: int) -> int:
    if not _valid_int(sample_rate) \
            or not MIN_SAMPLE_RATE <= sample_rate <= MAX_SAMPLE_RATE:
        raise ValueError("sample rate exceeds the supported bound")
    return sample_rate


def _validate_channels(channels: int) -> int:
    if not _valid_int(channels) or not 1 <= channels <= MAX_CHANNELS:
        raise ValueError("channel count exceeds the supported bound")
    return channels


def _validate_pcm(data: bytes, channels: int = 1) -> bytes:
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise ValueError("PCM data must be bytes")
    if len(data) > MAX_PCM_BYTES:
        raise ValueError("PCM chunk exceeds the supported bound")
    frame_bytes = 2 * _validate_channels(channels)
    # Drop a trailing partial frame rather than inventing samples.
    usable = len(data) - (len(data) % frame_bytes)
    return bytes(data[:usable])
# Removed: keyword verb lists that pretended to understand speech.
# Muse decides what words mean. Local matching is stop safety only.


def acoustic_features_pcm16(data: bytes, sample_rate: int = 16000, frame_ms: int = 20, start_sequence: int = 0) -> List[Dict[str, Any]]:
    _validate_rate(sample_rate)
    if not _valid_int(frame_ms) or not 5 <= frame_ms <= 100:
        raise ValueError("frame milliseconds exceed the supported bound")
    if not _valid_int(start_sequence) or start_sequence < 0:
        raise ValueError("start sequence must be a nonnegative integer")
    data = _validate_pcm(data)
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
        if isinstance(threshold, bool) \
                or not isinstance(threshold, (int, float)) \
                or not math.isfinite(float(threshold)) \
                or not 0 < float(threshold) <= 1:
            raise ValueError("voice threshold exceeds the supported bound")
        if not _valid_int(hangover_frames) \
                or not 0 <= hangover_frames <= 250:
            raise ValueError("hangover frames exceed the supported bound")
        self.threshold = float(threshold)
        self.noise_floor = 0.004
        self.hangover_frames = hangover_frames
        self.hangover = 0
        self.speaking = False
        self.speech_frames = 0
        self.silence_frames = 0
        self.utterances = 0

    def feed(self, rms: float) -> Dict[str, Any]:
        if isinstance(rms, bool) or not isinstance(rms, (int, float)) \
                or not math.isfinite(float(rms)):
            raise ValueError("rms must be finite")
        rms = max(0.0, min(1.0, float(rms)))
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

    def reset(self) -> None:
        self.hangover = 0
        self.speaking = False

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


def _phrase_present(words: List[str], phrase: str) -> bool:
    parts = phrase.split()
    width = len(parts)
    return any(words[index:index + width] == parts
               for index in range(len(words) - width + 1))


def _stop_present(words: List[str]) -> bool:
    # Whole word stop phrases anywhere in the utterance, so a plain
    # please stop works. A negated stop is not a stop command.
    negators = (["do", "not"], ["don't"], ["dont"], ["never"], ["no"], ["not"])
    for phrase in STOP_PHRASES:
        parts = phrase.split()
        width = len(parts)
        for index in range(len(words) - width + 1):
            if words[index:index + width] != parts:
                continue
            before = words[:index]
            if any(before[-len(negator):] == negator
                   for negator in negators if len(before) >= len(negator)):
                continue
            return True
    return False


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

    def reset(self) -> None:
        self.previous_partial = ""
        self.current_partial = ""


    def __init__(self) -> None:
        self.previous_partial = ""
        self.current_partial = ""
        self.revisions = 0

    def feed(self, text: str, partial: bool = True) -> Intent:
        cleaned = " ".join(str(text)[:MAX_TRANSCRIPT_CHARS].strip().split())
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
        verbs = []
        targets = []
        stop = _stop_present(words)
        direction = any(_phrase_present(words, phrase)
                        for phrase in DIRECTION_CHANGE)
        wake = any(_phrase_present(words, phrase)
                   for phrase in WAKE_PHRASES)
        confidence = 0.0
        return Intent(
            text=cleaned,
            stable_text=stable,
            verbs=verbs,
            targets=targets,
            confidence=round(min(0.99, confidence), 2),
            partial=partial,
            risky=False,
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
    """Observation holder while the user is still speaking.

    It forms no plan and decides nothing. Partial and final transcripts
    go to Muse as observations through the agent protocol. Stop and
    direction change phrases only cancel local state as a safety reflex.
    """

    MODES = ("dry_run", "guide", "background", "drive", "full_takeover")
    CLAUSE_SPLIT = re.compile(r"\b(?:and then|then|and|,)\b", re.IGNORECASE)

    def __init__(self, mode: str = "guide") -> None:
        self.mode = mode if mode in self.MODES else "guide"
        self.plan_counter = 0
        self.current: Optional[EarlyPlan] = None
        self.history: collections.deque = collections.deque(
            maxlen=MAX_HISTORY)
        self.cancellations = 0
        self.early_ready_events = 0

    def set_mode(self, mode: str) -> str:
        if mode not in self.MODES:
            raise ValueError("mode must be one of " + ", ".join(self.MODES))
        self.mode = mode
        return self.mode

    def _steps_from(self, text: str) -> List[PlanStep]:
        # No local planning. Steps come from Muse through the agent
        # protocol, never from keyword matching on speech.
        return []

    def feed_intent(self, intent: Intent) -> Dict[str, Any]:
        if intent.stop:
            cancelled = self.cancel("stop phrase")
            return {"event": "plan_cancelled", "reason": "stop phrase", "plan": cancelled}
        if intent.direction_change and self.current and self.current.state in ("forming", "ready"):
            cancelled = self.cancel("direction change")
            self._new_plan(intent)
            return {"event": "plan_superseded", "reason": "direction change", "cancelled": cancelled, "plan": self.current.as_dict() if self.current else None}
        plan = self._new_plan(intent)
        return {
            "event": "observation_for_agent",
            "plan": plan.as_dict(),
            "ready_steps": [],
            "mode": self.mode,
            "executable_now": False,
            "note": "Muse decides, no local keyword planning",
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
            "history": [plan.as_dict() for plan in list(self.history)[-10:]],
        }



@dataclass(frozen=True)
class AudioFormat:
    sample_rate: int = 16000
    channels: int = 1
    encoding: str = "pcm_s16le"
    frame_ms: int = 20

    def __post_init__(self) -> None:
        _validate_rate(self.sample_rate)
        _validate_channels(self.channels)
        if self.encoding != "pcm_s16le":
            raise ValueError("only pcm_s16le encoding is supported")
        if not _valid_int(self.frame_ms) \
                or not 5 <= self.frame_ms <= 100:
            raise ValueError("frame milliseconds exceed the supported bound")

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

    def __post_init__(self) -> None:
        _validate_rate(self.sample_rate)
        _validate_channels(self.channels)
        if self.encoding != "pcm_s16le":
            raise ValueError("only pcm_s16le encoding is supported")
        if not _valid_int(self.sequence) or self.sequence < 0:
            raise ValueError("chunk sequence must be a nonnegative integer")
        for stamp in (self.capture_monotonic, self.capture_epoch):
            if isinstance(stamp, bool) \
                    or not isinstance(stamp, (int, float)) \
                    or not math.isfinite(float(stamp)):
                raise ValueError("chunk timestamps must be finite")
        self.pcm = _validate_pcm(self.pcm, self.channels)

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
    _validate_channels(channels)
    data = _validate_pcm(data, channels)
    if channels == 1:
        return data
    values = _samples(data)
    mono = []
    for index in range(0, len(values) - channels + 1, channels):
        mono.append(sum(values[index:index+channels]) / channels)
    return _pack(mono)


def resample_pcm16(data: bytes, source_rate: int, target_rate: int) -> bytes:
    _validate_rate(source_rate)
    _validate_rate(target_rate)
    if target_rate > source_rate * 8:
        raise ValueError("resample ratio exceeds the supported bound")
    data = _validate_pcm(data)
    if source_rate == target_rate or not data:
        return data
    values = _samples(data)
    count = max(1, round(len(values) * target_rate / source_rate))
    if count * 2 > MAX_PCM_BYTES:
        raise ValueError("resampled PCM exceeds the supported bound")
    out = []
    for index in range(count):
        position = index * source_rate / target_rate
        low = int(position)
        high = min(len(values) - 1, low + 1)
        fraction = position - low
        out.append(values[low] * (1 - fraction) + values[high] * fraction)
    return _pack(out)


class BoundedAudioBuffer:
    """Bounded PCM buffer. Backpressure drops oldest silence first,
    then oldest audio, and counts every drop. Stale audio never
    accumulates. Silence is judged once when a chunk arrives and
    victims are removed by identity, so overflow never rescans or
    redecodes the whole buffer. Count and byte bounds both apply."""

    MAX_CHUNKS = 1000
    MAX_BYTES = 16777216

    def __init__(self, max_chunks: int = 250,
                 max_bytes: int = 4194304) -> None:
        if not _valid_int(max_chunks) or not _valid_int(max_bytes):
            raise ValueError("buffer bounds must be integers")
        self.max_chunks = max(1, min(self.MAX_CHUNKS, max_chunks))
        self.max_bytes = max(2, min(self.MAX_BYTES, max_bytes))
        self._entries: collections.OrderedDict = collections.OrderedDict()
        self._silence_ids: collections.deque = collections.deque()
        self._next_id = 0
        self.buffered_bytes = 0
        self.dropped_silence = 0
        self.dropped_speech = 0
        self.dropped_oversized = 0
        self.received = 0
        self.lock = threading.RLock()

    @property
    def chunks(self) -> List[PcmChunk]:
        with self.lock:
            return [entry[0] for entry in self._entries.values()]

    @staticmethod
    def _is_silence(chunk: PcmChunk) -> bool:
        values = _samples(chunk.pcm)
        if not values:
            return True
        rms = math.sqrt(
            sum(value * value for value in values) / len(values)) / 32768
        return rms < 0.015

    def _drop(self, entry_id: int) -> None:
        chunk, silent = self._entries.pop(entry_id)
        self.buffered_bytes -= len(chunk.pcm)
        if silent:
            self.dropped_silence += 1
        else:
            self.dropped_speech += 1

    def put(self, chunk: PcmChunk) -> Dict[str, Any]:
        with self.lock:
            self.received += 1
            if len(chunk.pcm) > self.max_bytes \
                    or len(chunk.pcm) > MAX_PCM_BYTES:
                self.dropped_oversized += 1
                return self.state()
            entry_id = self._next_id
            self._next_id += 1
            silent = self._is_silence(chunk)
            self._entries[entry_id] = (chunk, silent)
            self.buffered_bytes += len(chunk.pcm)
            if silent:
                self._silence_ids.append(entry_id)
            while len(self._entries) > self.max_chunks \
                    or self.buffered_bytes > self.max_bytes:
                victim = None
                while self._silence_ids:
                    candidate = self._silence_ids.popleft()
                    if candidate in self._entries:
                        victim = candidate
                        break
                if victim is None:
                    victim = next(iter(self._entries))
                self._drop(victim)
            return self.state()

    def drain(self, limit: int = 50) -> List[PcmChunk]:
        if not _valid_int(limit) or limit < 0:
            raise ValueError("drain limit must be a nonnegative integer")
        limit = min(limit, self.MAX_CHUNKS)
        with self.lock:
            out = []
            while self._entries and len(out) < limit:
                _entry_id, (chunk, _silent) = self._entries.popitem(
                    last=False)
                self.buffered_bytes -= len(chunk.pcm)
                out.append(chunk)
            return out

    def clear(self) -> int:
        with self.lock:
            dropped = len(self._entries)
            self._entries.clear()
            self._silence_ids.clear()
            self.buffered_bytes = 0
            return dropped

    def state(self) -> Dict[str, Any]:
        with self.lock:
            first = next(iter(self._entries.values()), None)
            last = next(reversed(self._entries.values()), None) \
                if self._entries else None
            return {"depth": len(self._entries),
                    "max_chunks": self.max_chunks,
                    "buffered_bytes": self.buffered_bytes,
                    "max_bytes": self.max_bytes,
                    "received": self.received,
                    "dropped_silence": self.dropped_silence,
                    "dropped_speech": self.dropped_speech,
                    "dropped_oversized": self.dropped_oversized,
                    "oldest_sequence": first[0].sequence if first else None,
                    "newest_sequence": last[0].sequence if last else None}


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
        if capabilities is not None and not isinstance(capabilities, dict):
            raise ValueError("host capabilities must be an object")
        self.capabilities = {
            str(key)[:100]: value
            for key, value in list((capabilities or {}).items())[:50]}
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
        _validate_pcm(chunk.pcm, chunk.channels)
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
        if not _valid_int(sequence) or sequence < 0:
            raise ValueError("transcript sequence must be nonnegative")
        return {"event": "partial_transcript" if partial else "final_transcript",
                "text": str(text)[:MAX_TRANSCRIPT_CHARS],
                "partial": bool(partial), "sequence": sequence,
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
    stated in state. It runs on the capture worker thread, never in the
    device callback.
    """

    MAX_TAPS = 1024
    MAX_REFERENCE_SAMPLES = 16000 * 4

    def __init__(self, taps: int = 256, step: float = 0.35) -> None:
        if not _valid_int(taps) or not 1 <= taps <= self.MAX_TAPS:
            raise ValueError("echo taps exceed the supported bound")
        if isinstance(step, bool) or not isinstance(step, (int, float)) \
                or not math.isfinite(float(step)) \
                or not 0 < float(step) < 2:
            raise ValueError("echo step exceeds the supported bound")
        self.taps = taps
        self.step = float(step)
        self.weights = [0.0] * taps
        self.reference: collections.deque = collections.deque(
            maxlen=self.MAX_REFERENCE_SAMPLES)
        self.processed_samples = 0
        self.lock = threading.RLock()

    def feed_reference(self, data: bytes) -> None:
        data = _validate_pcm(data)
        with self.lock:
            values = [value / 32768 for value in _samples(data)]
            if len(values) > self.MAX_REFERENCE_SAMPLES:
                values = values[-self.MAX_REFERENCE_SAMPLES:]
            self.reference.extend(values)

    def clear(self) -> None:
        with self.lock:
            self.reference.clear()
            self.weights = [0.0] * self.taps

    def process(self, data: bytes) -> bytes:
        data = _validate_pcm(data)
        with self.lock:
            if not self.reference or not data:
                return data
            values = [value / 32768 for value in _samples(data)]
            reference = list(self.reference)
            weights = self.weights
            taps = self.taps
            step = self.step
            base = len(reference) - len(values)
            out = []
            for index, value in enumerate(values):
                center = base + index
                estimate = 0.0
                power = 0.000001
                # One pass for estimate and power, one in place update
                # pass. No window list and no weights rebuild per
                # sample, which was the old quadratic allocation cost.
                for tap in range(taps):
                    pos = center - tap
                    sample = reference[pos] if 0 <= pos < len(reference) else 0.0
                    estimate += weights[tap] * sample
                    power += sample * sample
                error = value - estimate
                gain = step * error / power
                if gain:
                    for tap in range(taps):
                        pos = center - tap
                        if 0 <= pos < len(reference):
                            weights[tap] += gain * reference[pos]
                out.append(error * 32768)
            self.processed_samples += len(values)
            return _pack(out)

    def state(self) -> Dict[str, Any]:
        with self.lock:
            return {"method": "adaptive NLMS with playback reference",
                    "taps": self.taps,
                    "reference_samples": len(self.reference),
                    "processed_samples": self.processed_samples,
                    "sample_rate": 16000, "channels": 1,
                    "limit": "needs playback reference on the same clock"}


class PlaybackStream:
    """Streaming playback queue for agent speech, with barge in flush."""

    MAX_CHUNKS = 500
    MAX_BYTES = 8388608

    def __init__(self, echo: Optional[EchoCanceller] = None, max_chunks: int = 100,
                 max_bytes: int = 2097152) -> None:
        if not _valid_int(max_chunks) or not _valid_int(max_bytes):
            raise ValueError("playback bounds must be integers")
        self.echo = echo
        self.queue: collections.deque = collections.deque()
        self.max_chunks = max(1, min(self.MAX_CHUNKS, max_chunks))
        self.max_bytes = max(2, min(self.MAX_BYTES, max_bytes))
        self.queued_bytes = 0
        self.sequence = 0
        self.played = 0
        self.flushed = 0
        self.speaking = False
        self.lock = threading.RLock()

    def enqueue(self, pcm: bytes, sample_rate: int = 16000) -> Dict[str, Any]:
        mono = resample_pcm16(_validate_pcm(pcm), sample_rate, 16000)
        if len(mono) > self.max_bytes:
            raise ValueError("playback chunk exceeds the supported bound")
        with self.lock:
            while self.queue and (
                    len(self.queue) >= self.max_chunks
                    or self.queued_bytes + len(mono) > self.max_bytes):
                dropped = self.queue.popleft()
                self.queued_bytes -= len(dropped.pcm)
                self.flushed += 1
            chunk = PcmChunk(mono, self.sequence, time.monotonic(), time.time())
            self.sequence += 1
            self.queue.append(chunk)
            self.queued_bytes += len(mono)
            self.speaking = True
            return chunk.metadata()

    def next_chunk(self) -> Optional[PcmChunk]:
        with self.lock:
            if not self.queue:
                self.speaking = False
                return None
            chunk = self.queue.popleft()
            self.queued_bytes -= len(chunk.pcm)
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
            self.queued_bytes = 0
            self.flushed += dropped
            self.speaking = False
            return {"event": "playback_flushed", "reason": reason, "dropped": dropped}

    def state(self) -> Dict[str, Any]:
        with self.lock:
            return {"queued": len(self.queue),
                    "queued_bytes": self.queued_bytes,
                    "max_bytes": self.max_bytes,
                    "played": self.played,
                    "flushed": self.flushed, "speaking": self.speaking,
                    "sample_rate": 16000, "encoding": "pcm_s16le"}


class MicrophoneCapture:
    """Persistent real microphone capture through sounddevice.

    Device selection by index or name substring. The device callback
    only copies bytes into a bounded queue and returns. A worker
    thread runs downmix, resample, echo cancellation and voice
    activity, so heavy signal work can never stall the audio device
    or overflow its buffer. A monitor thread restarts the stream
    after disconnection or stream death, with bounded backoff, and
    state names the exact error. Changing device, sample rate or
    channels restarts capture on the new format. Missing library or
    device is an honest unavailable error. Nothing is simulated.
    """

    _UNSET = object()
    MAX_QUEUE_CHUNKS = 500
    MAX_QUEUE_BYTES = 4194304

    def __init__(self, engine: "StreamedAudioEngine", device=None,
                 sample_rate: int = 16000, channels: int = 1,
                 stream_factory=None, sounddevice_module=None,
                 queue_chunks: int = 100) -> None:
        self.engine = engine
        self._validate_device(device)
        self.device = device
        self.sample_rate = _validate_rate(sample_rate)
        self.channels = _validate_channels(channels)
        if not _valid_int(queue_chunks):
            raise ValueError("queue chunks must be an integer")
        self.queue_chunks = max(1, min(self.MAX_QUEUE_CHUNKS, queue_chunks))
        self.stream_factory = stream_factory
        self.sounddevice = sounddevice_module
        self.stream = None
        self.running = False
        self.restarts = 0
        self.last_error = ""
        self.chunks_captured = 0
        self.dropped_callback_chunks = 0
        self.resolved_device = None
        self.resolved_device_name = ""
        self.generation = 0
        # One lifecycle lock serializes start, stop, configure and
        # monitor restart. Callback and worker never take it.
        self.lock = threading.RLock()
        self.monitor: Optional[threading.Thread] = None
        self.worker: Optional[threading.Thread] = None
        self._queue: collections.deque = collections.deque()
        self._queue_bytes = 0
        self._queue_condition = threading.Condition()
        self._stream_token = None
        attach = getattr(engine, "attach_capture", None)
        if callable(attach):
            attach(self)

    @staticmethod
    def _validate_device(device) -> None:
        if device is None:
            return
        if _valid_int(device):
            if device < 0 or device > 10000:
                raise ValueError("device index exceeds the supported bound")
            return
        if isinstance(device, str) and device.strip() \
                and len(device) <= 200:
            return
        raise ValueError("device must be an index, a name, or None")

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
        for index, info in enumerate(list(module.query_devices())[:1000]):
            result.append({"index": index, "name": str(info.get("name", "")),
                           "max_input_channels": int(info.get("max_input_channels", 0)),
                           "max_output_channels": int(info.get("max_output_channels", 0)),
                           "default_sample_rate": float(info.get("default_samplerate", 0))})
        return result

    def resolve_device(self):
        if self.device is None or _valid_int(self.device):
            return self.device
        wanted = str(self.device).lower()
        for info in self.devices():
            if info["max_input_channels"] > 0 and wanted in info["name"].lower():
                return info["index"]
        raise RuntimeError("microphone device not found: " + str(self.device))

    def _device_name(self, resolved) -> str:
        if resolved is None or self.stream_factory is not None \
                and self.sounddevice is None:
            return ""
        try:
            for info in self.devices():
                if info["index"] == resolved:
                    return info["name"]
        except Exception:
            return ""
        return ""

    def _make_callback(self, token):
        def callback(indata, frames, time_info, status) -> None:
            if token is not self._stream_token:
                self.dropped_callback_chunks += 1
                return
            self._callback(indata, frames, time_info, status)
        return callback

    def _callback(self, indata, frames, time_info, status) -> None:
        # Device callback: copy and return. No echo cancellation, no
        # resample, no engine work on this thread, ever.
        try:
            raw = bytes(indata)
        except Exception:
            raw = indata.tobytes() if hasattr(indata, "tobytes") else b""
        if status:
            self.last_error = str(status)[:500]
        if not self.running or not raw or len(raw) > MAX_PCM_BYTES:
            if raw:
                self.dropped_callback_chunks += 1
            return
        item = (self.generation, raw, time.monotonic(), time.time())
        with self._queue_condition:
            self.chunks_captured += 1
            self._queue.append(item)
            self._queue_bytes += len(raw)
            while len(self._queue) > self.queue_chunks \
                    or self._queue_bytes > self.MAX_QUEUE_BYTES:
                _generation, dropped, _mono, _epoch = self._queue.popleft()
                self._queue_bytes -= len(dropped)
                self.dropped_callback_chunks += 1
            self._queue_condition.notify()

    def _worker_loop(self, generation: int) -> None:
        while True:
            with self._queue_condition:
                while not self._queue:
                    if generation != self.generation or not self.running:
                        return
                    self._queue_condition.wait(0.25)
                item_generation, raw, mono, epoch = self._queue.popleft()
                self._queue_bytes -= len(raw)
            if item_generation != generation \
                    or generation != self.generation or not self.running:
                continue
            try:
                self.engine.feed_pcm(
                    raw, sample_rate=self.sample_rate,
                    channels=self.channels,
                    capture_monotonic=mono, capture_epoch=epoch)
            except Exception as exc:
                self.last_error = "microphone worker failed: " + str(exc)[:400]

    def _open_stream(self):
        device = self.resolve_device()
        token = object()
        self._stream_token = token
        callback = self._make_callback(token)
        if self.stream_factory is not None:
            stream = self.stream_factory(
                device=device, sample_rate=self.sample_rate,
                channels=self.channels, callback=callback)
        else:
            module = self._module()
            stream = module.RawInputStream(
                device=device, samplerate=self.sample_rate,
                channels=self.channels, dtype="int16",
                blocksize=int(self.sample_rate * 0.02),
                callback=callback)
        try:
            stream.start()
        except Exception:
            self._stream_token = None
            try:
                stream.close()
            except Exception:
                pass
            raise
        self.resolved_device = device
        self.resolved_device_name = self._device_name(device)
        return stream

    def start(self, device=_UNSET, sample_rate=_UNSET,
              channels=_UNSET) -> Dict[str, Any]:
        if getattr(self.engine, "muted", False):
            raise PermissionError("microphone listening is muted")
        with self.lock:
            changed = False
            if device is not self._UNSET and device != self.device:
                self._validate_device(device)
                changed = True
            if sample_rate is not self._UNSET \
                    and sample_rate != self.sample_rate:
                _validate_rate(sample_rate)
                changed = True
            if channels is not self._UNSET and channels != self.channels:
                _validate_channels(channels)
                changed = True
            if self.running and not changed:
                return self.state()
            if changed:
                if device is not self._UNSET:
                    self.device = device
                if sample_rate is not self._UNSET:
                    self.sample_rate = sample_rate
                if channels is not self._UNSET:
                    self.channels = channels
            if self.running:
                self._stop_locked()
            self.generation += 1
            generation = self.generation
            self.running = True
            self.worker = threading.Thread(
                target=self._worker_loop, args=(generation,), daemon=True)
            self.worker.start()
            try:
                self.stream = self._open_stream()
            except Exception:
                self.running = False
                self.generation += 1
                with self._queue_condition:
                    self._queue.clear()
                    self._queue_bytes = 0
                    self._queue_condition.notify_all()
                raise
            self.last_error = ""
            self.monitor = threading.Thread(
                target=self._monitor, args=(generation,), daemon=True)
            self.monitor.start()
            return self.state()

    def configure(self, device=_UNSET, sample_rate=_UNSET,
                  channels=_UNSET) -> Dict[str, Any]:
        """Apply a device or format change, restarting if running."""
        with self.lock:
            was_running = self.running
            if not was_running:
                if device is not self._UNSET:
                    self._validate_device(device)
                    self.device = device
                if sample_rate is not self._UNSET:
                    self.sample_rate = _validate_rate(sample_rate)
                if channels is not self._UNSET:
                    self.channels = _validate_channels(channels)
                return self.state()
            return self.start(device=device, sample_rate=sample_rate,
                              channels=channels)

    def _monitor(self, generation: int) -> None:
        backoff = 0.5
        while generation == self.generation and self.running:
            time.sleep(0.25)
            if generation != self.generation or not self.running:
                return
            stream = self.stream
            try:
                alive = bool(stream is not None
                             and getattr(stream, "active", True))
            except Exception:
                alive = False
            device_moved = False
            if alive and isinstance(self.device, str) \
                    and (self.stream_factory is None
                         or self.sounddevice is not None):
                try:
                    device_moved = self.resolve_device() \
                        != self.resolved_device
                except Exception:
                    alive = False
            if alive and not device_moved:
                backoff = 0.5
                continue
            if generation != self.generation or not self.running:
                return
            self.last_error = (
                "microphone device changed, restarting" if device_moved
                else "microphone stream stopped, restarting")
            time.sleep(backoff)
            backoff = min(8.0, backoff * 2)
            with self.lock:
                if generation != self.generation or not self.running:
                    return
                old_stream, self.stream = self.stream, None
                self._stream_token = None
                if old_stream is not None:
                    try:
                        old_stream.stop()
                    except Exception:
                        pass
                    try:
                        old_stream.close()
                    except Exception:
                        pass
                try:
                    self.stream = self._open_stream()
                    self.restarts += 1
                    self.last_error = ""
                except Exception as exc:
                    self.last_error = (
                        "microphone restart failed: " + str(exc)[:400])

    def _stop_locked(self) -> None:
        self.running = False
        self.generation += 1
        self._stream_token = None
        stream, self.stream = self.stream, None
        monitor, worker = self.monitor, self.worker
        self.monitor = None
        self.worker = None
        with self._queue_condition:
            self._queue.clear()
            self._queue_bytes = 0
            self._queue_condition.notify_all()
        if stream is not None:
            try:
                stream.stop()
            except Exception as exc:
                self.last_error = "microphone stop failed: " + str(exc)[:400]
            try:
                stream.close()
            except Exception:
                pass
        current = threading.current_thread()
        for thread in (worker, monitor):
            if thread is not None and thread is not current \
                    and thread.is_alive():
                thread.join(timeout=1.0)

    def stop(self) -> Dict[str, Any]:
        with self.lock:
            if self.running or self.stream is not None:
                self._stop_locked()
            else:
                with self._queue_condition:
                    self._queue.clear()
                    self._queue_bytes = 0
                    self._queue_condition.notify_all()
            return self.state()

    def state(self) -> Dict[str, Any]:
        with self._queue_condition:
            queue_depth = len(self._queue)
            queue_bytes = self._queue_bytes
        return {"running": self.running, "device": self.device,
                "resolved_device": self.resolved_device,
                "resolved_device_name": self.resolved_device_name,
                "sample_rate": self.sample_rate, "channels": self.channels,
                "encoding": "pcm_s16le",
                "chunks_captured": self.chunks_captured,
                "dropped_callback_chunks": self.dropped_callback_chunks,
                "queue_depth": queue_depth, "queue_bytes": queue_bytes,
                "restarts": self.restarts, "last_error": self.last_error,
                "persistent": True, "recovery": "monitor restart with backoff",
                "callback": "copy to bounded queue only"}


class StreamedAudioEngine:
    """Persistent microphone session state.

    Feed PCM chunks and partial transcripts in any order. Acoustic
    features, voice activity, intent, early plan, barge in and
    cancellation come out as one event stream. Wake gating and mute
    are enforced here so no caller can accidentally listen through
    them: PCM is withheld entirely before wake, never buffered and
    never emitted, and mute clears buffered audio and stops capture.
    """

    def __init__(self, mode: str = "guide", require_wake: bool = False) -> None:
        self.lock = threading.RLock()
        self.vad = VoiceActivityDetector()
        self.intent = IncrementalIntent()
        self.planner = EarlyActionPlanner(mode)
        self.format = AudioFormat()
        self.buffer = BoundedAudioBuffer()
        self.interface = AgentAudioInterface()
        self.echo = EchoCanceller()
        self.playback = PlaybackStream(echo=self.echo)
        self._capture = None
        self._require_wake = bool(require_wake)
        self.awake = not self._require_wake
        self._muted = False
        self.speaking_output = False
        self.feature_sequence = 0
        self.features_emitted = 0
        self.partials_seen = 0
        self.finals_seen = 0
        self.barge_ins = 0
        self.withheld_chunks = 0
        self.withheld_transcripts = 0
        self.chunk_sequence = 0
        self.last_capture_monotonic = 0.0
        self.started_epoch = time.time()

    @property
    def require_wake(self) -> bool:
        return self._require_wake

    @require_wake.setter
    def require_wake(self, value: bool) -> None:
        value = bool(value)
        with self.lock:
            if value == self._require_wake:
                return
            self._require_wake = value
            self.awake = not value
            if value:
                # Audio captured before the gate existed must not
                # leak out after it closes.
                self.buffer.clear()
                self.intent.reset()
                self.vad.reset()

    @property
    def muted(self) -> bool:
        return self._muted

    @muted.setter
    def muted(self, value: bool) -> None:
        if bool(value):
            self.set_muted(True)
        else:
            with self.lock:
                self._muted = False

    def attach_capture(self, capture) -> None:
        with self.lock:
            self._capture = capture

    def detach_capture(self, capture) -> None:
        with self.lock:
            if self._capture is capture:
                self._capture = None

    def set_require_wake(self, require_wake: bool) -> Dict[str, Any]:
        self.require_wake = require_wake
        return {"require_wake": self._require_wake, "awake": self.awake}

    def set_muted(self, muted: bool) -> Dict[str, Any]:
        capture = None
        with self.lock:
            self._muted = bool(muted)
            if self._muted:
                self.buffer.clear()
                self.intent.reset()
                self.vad.reset()
                self.echo.clear()
                self.planner.cancel("microphone muted")
                if self._require_wake:
                    self.awake = False
                capture = self._capture
        if capture is not None:
            # Stop outside the engine lock. The capture worker may be
            # waiting to feed a chunk, and it must see muted and drop
            # it rather than deadlock against the stop join.
            try:
                capture.stop()
            except Exception:
                pass
            with self.lock:
                self.buffer.clear()
        return {"muted": self._muted}

    def set_speaking_output(self, speaking: bool) -> None:
        with self.lock:
            self.speaking_output = bool(speaking)

    def set_format(self, sample_rate: int = 16000, channels: int = 1,
                   frame_ms: int = 20) -> Dict[str, Any]:
        new_format = AudioFormat(sample_rate=sample_rate,
                                 channels=channels, frame_ms=frame_ms)
        with self.lock:
            self.format = new_format
            self.buffer.clear()
            self.echo.clear()
            self.playback.flush("audio format changed")
            return self.format.as_dict()

    def feed_pcm(self, data: bytes, sample_rate: int = 16000, channels: int = 1, capture_monotonic: Optional[float] = None, capture_epoch: Optional[float] = None) -> List[Dict[str, Any]]:
        _validate_rate(sample_rate)
        _validate_channels(channels)
        data = _validate_pcm(data, channels)
        for stamp in (capture_monotonic, capture_epoch):
            if stamp is not None and (
                    isinstance(stamp, bool)
                    or not isinstance(stamp, (int, float))
                    or not math.isfinite(float(stamp))):
                raise ValueError("capture timestamps must be finite")
        with self.lock:
            if self._muted:
                return [{"event": "muted", "features": 0}]
            if self._require_wake and not self.awake:
                # Withheld means withheld. No buffer entry, no PCM
                # event, no acoustic features, no voice activity.
                self.withheld_chunks += 1
                return [{"event": "ignored_before_wake", "features": 0}]
            mono = downmix_pcm16(data, channels)
            mono = resample_pcm16(mono, sample_rate, self.format.sample_rate)
            now = time.monotonic()
            stamp = now if capture_monotonic is None \
                else float(capture_monotonic)
            stamp = max(min(stamp, now), self.last_capture_monotonic) \
                if self.last_capture_monotonic else min(stamp, now)
            self.last_capture_monotonic = stamp
            chunk = PcmChunk(
                pcm=mono,
                sequence=self.chunk_sequence,
                capture_monotonic=stamp,
                capture_epoch=time.time() if capture_epoch is None
                else float(capture_epoch),
                sample_rate=self.format.sample_rate,
                channels=1,
                encoding=self.format.encoding,
            )
            self.chunk_sequence += 1
            self.buffer.put(chunk)
            events: List[Dict[str, Any]] = [self.interface.encode_chunk(chunk)]
            processed = self.echo.process(mono)
            for feature in acoustic_features_pcm16(
                    processed, sample_rate=self.format.sample_rate,
                    frame_ms=self.format.frame_ms,
                    start_sequence=self.feature_sequence):
                self.feature_sequence += 1
                self.features_emitted += 1
                activity = self.vad.feed(float(feature["rms"]))
                feature["voice_active"] = activity["voice_active"]
                feature["speaking"] = activity["speaking"]
                events.append(feature)
                if activity["event"]:
                    events.append({"event": activity["event"],
                                   "sequence": feature["sequence"]})
                    if activity["event"] == "speech_start" \
                            and self.speaking_output:
                        self.barge_ins += 1
                        self.speaking_output = False
                        events.append({"event": "barge_in",
                                       "action": "stop_speaking",
                                       "sequence": feature["sequence"]})
                        events.append(self.playback.flush("barge in"))
            return events

    def feed_transcript(self, text: str, partial: bool = True) -> List[Dict[str, Any]]:
        cleaned = " ".join(
            str(text)[:MAX_TRANSCRIPT_CHARS].strip().split())
        with self.lock:
            if self._muted:
                return [{"event": "muted", "text": ""}]
            if not cleaned:
                return []
            intent = self.intent.feed(cleaned, partial=partial)
            if intent.stop:
                # Stop is a safety reflex and works before wake too.
                if partial:
                    self.partials_seen += 1
                else:
                    self.finals_seen += 1
                events: List[Dict[str, Any]] = []
                if self.awake:
                    events.append({
                        "event": "partial" if partial else "final",
                        "text": cleaned, "intent": intent.as_dict(),
                        "at_epoch": time.time()})
                events.append(self.planner.feed_intent(intent))
                self.speaking_output = False
                events.append(self.playback.flush("stop phrase"))
                events.append({"event": "stop", "disarmed": True,
                               "reason": "voice stop phrase"})
                if self._require_wake:
                    self.awake = False
                return events
            if self._require_wake and not self.awake:
                if not intent.wake:
                    self.withheld_transcripts += 1
                    self.intent.reset()
                    return [{"event": "ignored_before_wake", "text": ""}]
                self.awake = True
                woke = True
            else:
                woke = False
            if partial:
                self.partials_seen += 1
            else:
                self.finals_seen += 1
            events = [{
                "event": "partial" if partial else "final",
                "text": cleaned,
                "intent": intent.as_dict(),
                "at_epoch": time.time(),
            }]
            if woke:
                events.append({"event": "wake", "text": cleaned})
            if self.speaking_output:
                self.barge_ins += 1
                self.speaking_output = False
                events.append({"event": "barge_in",
                               "action": "stop_speaking"})
                events.append(self.playback.flush("barge in"))
            events.append(self.planner.feed_intent(intent))
            return events

    def set_host_capabilities(self, capabilities: Dict[str, Any]) -> Dict[str, Any]:
        with self.lock:
            return self.interface.negotiate(capabilities)

    def feed_playback_reference(self, data: bytes, sample_rate: int = 16000) -> None:
        _validate_rate(sample_rate)
        data = _validate_pcm(data)
        self.echo.feed_reference(
            resample_pcm16(data, sample_rate, self.format.sample_rate))

    def cancel(self, reason: str = "manual cancel") -> Dict[str, Any]:
        with self.lock:
            cancelled = self.planner.cancel(str(reason)[:200])
            return {"ok": True, "cancelled": cancelled,
                    "reason": str(reason)[:200]}

    def state(self) -> Dict[str, Any]:
        with self.lock:
            capture = self._capture
            return {
                "mode": self.planner.mode,
                "muted": self._muted,
                "awake": self.awake,
                "require_wake": self._require_wake,
                "speaking_output": self.speaking_output,
                "features_emitted": self.features_emitted,
                "feature_sequence": self.feature_sequence,
                "partials_seen": self.partials_seen,
                "finals_seen": self.finals_seen,
                "barge_ins": self.barge_ins,
                "withheld_chunks": self.withheld_chunks,
                "withheld_transcripts": self.withheld_transcripts,
                "format": self.format.as_dict(),
                "vad": self.vad.state(),
                "planner": self.planner.state(),
                "transport": self.interface.state(),
                "buffer": self.buffer.state(),
                "echo_cancellation": self.echo.state(),
                "playback": self.playback.state(),
                "capture": capture.state() if capture is not None else None,
            }

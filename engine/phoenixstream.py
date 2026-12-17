#!/usr/bin/env python3
"""Continuous visual streaming for Phoenix Vision.

The agent consumes a living frame stream, not screenshot turns. This module
owns capture side stream logic that is independent of any one desktop
backend: adaptive resolution and rate, deduplication, change detection,
bounded backpressure, temporal phase tracking around actions, high
resolution crops on demand, encoder selection with hardware preference and
software fallback, reconnect policy, and privacy redaction.

Frames are moments in time. Every packet carries a sequence number, a
capture timestamp on both clocks, its age when read, and a temporal phase
so the runtime can tell a button before a click from the transition the
click caused and from the settled result.
"""

from __future__ import annotations

import hashlib
import io
import shutil
import subprocess
import threading
import time
import zlib
import struct
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

HARDWARE_ENCODERS = ("h264_nvenc", "h264_qsv", "h264_amf", "h264_videotoolbox")


def _png_chunk(kind: bytes, data: bytes) -> bytes:
    return (
        struct.pack(">I", len(data))
        + kind
        + data
        + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    )


def encode_png_rgba(width: int, height: int, rgba: bytes) -> bytes:
    stride = width * 4
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        raw.extend(rgba[y * stride : (y + 1) * stride])
    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", header)
        + _png_chunk(b"IDAT", zlib.compress(bytes(raw), level=6))
        + _png_chunk(b"IEND", b"")
    )


def resize_rgba(width: int, height: int, rgba: bytes, max_width: int,
                pixel_format: str = "RGBA") -> Tuple[int, int, bytes]:
    """Downscale for the context stream at wire speed.

    Integer factor stride sampling through numpy measured about ten
    times faster than a resampling resize on the proof machine, and
    frame age is the product. The context stream carries general
    understanding only. Precision sight always comes from native
    resolution crops and damage tiles, never from this downscale,
    so stride sampling loses nothing the agent acts on. Non integer
    ratios fall back to BOX averaging, which measured far faster
    than BILINEAR for downscale and averages honestly.
    """
    if max_width <= 0 or width <= max_width:
        if pixel_format == "BGRA":
            # Same size still needs channel order fixed for encoders.
            from PIL import Image

            return width, height, Image.frombytes(
                "RGBA", (width, height), rgba, "raw", "BGRA").tobytes()
        return width, height, rgba
    factor = -(-width // max_width)  # ceil
    if factor >= 2 and width / factor >= max_width * 0.7:
        try:
            import numpy as np

            frame = np.frombuffer(rgba, dtype=np.uint8).reshape(
                height, width, 4)
            small = frame[::factor, ::factor]
            if pixel_format == "BGRA":
                small = small[:, :, [2, 1, 0, 3]]
            small = np.ascontiguousarray(small)
            return small.shape[1], small.shape[0], small.tobytes()
        except Exception:
            pass
    try:
        from PIL import Image

        if pixel_format == "BGRA":
            # Channel swap folds into the load, one pass total.
            image = Image.frombytes("RGBA", (width, height), rgba,
                                    "raw", "BGRA")
        else:
            image = Image.frombytes("RGBA", (width, height), rgba)
        new_height = max(1, round(height * max_width / width))
        image = image.resize((max_width, new_height), Image.Resampling.BOX)
        return image.size[0], image.size[1], image.tobytes()
    except Exception:
        new_width = max_width
        new_height = max(1, round(height * new_width / width))
        out = bytearray(new_width * new_height * 4)
        for y in range(new_height):
            source_y = min(height - 1, int(y * height / new_height))
            for x in range(new_width):
                source_x = min(width - 1, int(x * width / new_width))
                source = (source_y * width + source_x) * 4
                target = (y * new_width + x) * 4
                if pixel_format == "BGRA":
                    out[target] = rgba[source + 2]
                    out[target + 1] = rgba[source + 1]
                    out[target + 2] = rgba[source]
                    out[target + 3] = rgba[source + 3]
                else:
                    out[target : target + 4] = rgba[source : source + 4]
        return new_width, new_height, bytes(out)


def redact_rgba(
    origin_x: int,
    origin_y: int,
    width: int,
    height: int,
    rgba: bytes,
    rectangles: Sequence[Dict[str, int]],
) -> Tuple[bytes, int]:
    """Paint privacy zones and blocked windows out before encoding."""
    if not rectangles:
        return rgba, 0
    pixels = bytearray(rgba)
    applied = 0
    for rect in rectangles:
        left = max(origin_x, int(rect.get("left", origin_x))) - origin_x
        top = max(origin_y, int(rect.get("top", origin_y))) - origin_y
        right = min(origin_x + width, int(rect.get("right", origin_x))) - origin_x
        bottom = min(origin_y + height, int(rect.get("bottom", origin_y))) - origin_y
        if right <= left or bottom <= top:
            continue
        applied += 1
        row = bytes([8, 10, 14, 255]) * (right - left)
        for y in range(top, bottom):
            start = (y * width + left) * 4
            pixels[start : start + len(row)] = row
    return bytes(pixels), applied


def frame_signature(width: int, height: int, rgba: bytes, columns: int = 8, rows: int = 5) -> List[str]:
    signature: List[str] = []
    for row in range(rows):
        for column in range(columns):
            samples = bytearray()
            for sample_y in range(5):
                y = min(height - 1, int((row + (sample_y + 0.5) / 5) * height / rows))
                for sample_x in range(5):
                    x = min(width - 1, int((column + (sample_x + 0.5) / 5) * width / columns))
                    offset = (y * width + x) * 4
                    samples.extend(rgba[offset : offset + 3])
            signature.append(hashlib.sha256(bytes(samples)).hexdigest()[:12])
    return signature


def changed_regions(previous: Sequence[str], current: Sequence[str], columns: int = 8) -> List[Dict[str, int]]:
    regions = []
    for index, value in enumerate(current):
        if index >= len(previous) or value != previous[index]:
            regions.append({"column": index % columns, "row": index // columns})
    return regions


class EncoderProbe:
    """Hardware encoder preference with honest software fallback.

    Probing lists ffmpeg encoders once. A hardware encoder that fails at
    encode time is marked broken and the stream falls back to software
    JPEG or PNG without stopping. The packet always names the encoder
    that actually produced it, so proof never claims hardware that did
    not run.
    """

    def __init__(self, ffmpeg_path: Optional[str] = None) -> None:
        self.ffmpeg_path = ffmpeg_path if ffmpeg_path is not None else shutil.which("ffmpeg")
        self._available: Optional[List[str]] = None
        self.broken: List[str] = []
        self.last_encoder = "software"
        self.hardware_frames = 0
        self.software_frames = 0

    def available_hardware(self) -> List[str]:
        if self._available is not None:
            return list(self._available)
        found: List[str] = []
        if self.ffmpeg_path:
            try:
                result = subprocess.run(
                    [self.ffmpeg_path, "-hide_banner", "-encoders"],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                listing = result.stdout or ""
                for name in HARDWARE_ENCODERS:
                    if name in listing and name not in self.broken:
                        found.append(name)
            except Exception:
                found = []
        self._available = found
        return list(found)

    def encode(self, width: int, height: int, rgba: bytes, quality: int = 72, prefer_hardware: bool = True) -> Tuple[bytes, str, str]:
        if prefer_hardware:
            for name in self.available_hardware():
                if name in self.broken:
                    continue
                try:
                    data = self._encode_hardware(name, width, height, rgba)
                    self.last_encoder = name
                    self.hardware_frames += 1
                    return data, "h264", name
                except Exception:
                    self.broken.append(name)
                    self._available = [item for item in (self._available or []) if item != name]
        data, image_format = self._encode_software(width, height, rgba, quality)
        self.last_encoder = "software"
        self.software_frames += 1
        return data, image_format, "software"

    def _encode_hardware(self, name: str, width: int, height: int, rgba: bytes) -> bytes:
        even_width = width - (width % 2)
        even_height = height - (height % 2)
        if even_width <= 0 or even_height <= 0:
            raise ValueError("frame too small for hardware encoding")
        if even_width != width or even_height != height:
            cropped = bytearray()
            for y in range(even_height):
                start = y * width * 4
                cropped.extend(rgba[start : start + even_width * 4])
            rgba = bytes(cropped)
        result = subprocess.run(
            [
                self.ffmpeg_path or "ffmpeg",
                "-hide_banner", "-loglevel", "error",
                "-f", "rawvideo", "-pix_fmt", "rgba",
                "-s", "%dx%d" % (even_width, even_height),
                "-r", "30", "-i", "pipe:0",
                "-frames:v", "1", "-c:v", name,
                "-f", "h264", "pipe:1",
            ],
            input=rgba,
            capture_output=True,
            timeout=10,
        )
        if result.returncode != 0 or not result.stdout:
            raise RuntimeError("hardware encoder %s failed" % name)
        return result.stdout

    def _encode_software(self, width: int, height: int, rgba: bytes, quality: int) -> Tuple[bytes, str]:
        try:
            from PIL import Image

            image = Image.frombytes("RGBA", (width, height), rgba).convert("RGB")
            buffer = io.BytesIO()
            image.save(buffer, format="JPEG", quality=max(35, min(95, quality)), optimize=False)
            return buffer.getvalue(), "jpeg"
        except Exception:
            return encode_png_rgba(width, height, rgba), "png"

    def state(self) -> Dict[str, Any]:
        return {
            "ffmpeg_present": bool(self.ffmpeg_path),
            "hardware_available": self.available_hardware(),
            "hardware_broken": list(self.broken),
            "last_encoder": self.last_encoder,
            "hardware_frames": self.hardware_frames,
            "software_frames": self.software_frames,
            "fallback": "software jpeg then png",
        }


@dataclass
class AdaptiveProfile:
    width: int = 960
    fps: float = 15.0
    quality: int = 68


class AdaptiveController:
    """Ladder control from measured encode cost, bytes and consumer lag.

    A low resolution context stream carries general understanding. Width,
    rate and quality step down when frames age or the consumer falls
    behind, and step back up only after sustained headroom, so the
    stream does not oscillate.
    """

    # Widths favour integer stride factors from common screens so
    # the fast downscale path applies and frame age stays low.
    LADDER = (
        AdaptiveProfile(480, 10.0, 52),
        AdaptiveProfile(640, 15.0, 58),
        AdaptiveProfile(960, 24.0, 62),
        AdaptiveProfile(960, 30.0, 68),
        AdaptiveProfile(1280, 30.0, 72),
        AdaptiveProfile(1920, 30.0, 80),
    )

    def __init__(self, start_index: int = 2) -> None:
        self.index = max(0, min(len(self.LADDER) - 1, start_index))
        self.good_streak = 0
        self.adjustments = 0
        self.last_reason = "balanced start"

    @property
    def profile(self) -> AdaptiveProfile:
        return self.LADDER[self.index]

    def observe(self, encode_ms: float, frame_bytes: int, consumer_lag: int, age_ms: float) -> Dict[str, Any]:
        # Frame age target is under 50 milliseconds. Pressure starts
        # at the target, not hundreds of milliseconds past it.
        pressure = age_ms > 50 or consumer_lag >= 2 or encode_ms > 35
        headroom = age_ms < 35 and consumer_lag == 0 and encode_ms < 20
        if pressure and self.index > 0:
            self.index -= 1
            self.adjustments += 1
            self.good_streak = 0
            self.last_reason = "frame age or consumer lag high, step down"
        elif headroom:
            self.good_streak += 1
            if self.good_streak >= 12 and self.index < len(self.LADDER) - 1:
                self.index += 1
                self.adjustments += 1
                self.good_streak = 0
                self.last_reason = "sustained headroom, step up"
        else:
            self.good_streak = 0
            self.last_reason = "holding profile"
        profile = self.profile
        return {
            "width": profile.width,
            "fps": profile.fps,
            "quality": profile.quality,
            "ladder_index": self.index,
            "adjustments": self.adjustments,
            "reason": self.last_reason,
        }


@dataclass
class FramePacket:
    sequence: int
    captured_monotonic: float
    captured_epoch: float
    width: int
    height: int
    source_width: int
    source_height: int
    image_format: str
    encoder: str
    data: bytes
    sha256: str
    changed: bool
    regions: List[Dict[str, int]]
    phase: str = "live"
    action_id: str = ""
    redactions: int = 0
    encode_ms: float = 0.0
    crop: Optional[Dict[str, int]] = None
    capture_method: str = ""
    capture_ms: float = 0.0
    damage_regions: Optional[List[Dict[str, int]]] = None

    def age_ms(self, now: Optional[float] = None) -> float:
        return round(((now if now is not None else time.monotonic()) - self.captured_monotonic) * 1000, 2)

    def metadata(self) -> Dict[str, Any]:
        return {
            "sequence": self.sequence,
            "captured_at_epoch": self.captured_epoch,
            "captured_monotonic_ns": int(self.captured_monotonic * 1e9),
            "age_ms": self.age_ms(),
            "width": self.width,
            "height": self.height,
            "source_width": self.source_width,
            "source_height": self.source_height,
            "format": self.image_format,
            "encoder": self.encoder,
            "bytes": len(self.data),
            "sha256": self.sha256,
            "changed": self.changed,
            "changed_regions": list(self.regions),
            "phase": self.phase,
            "action_id": self.action_id,
            "privacy_redactions": self.redactions,
            "encode_ms": self.encode_ms,
            "crop": self.crop,
            "capture_method": self.capture_method,
            "capture_ms": self.capture_ms,
            "damage_regions": (list(self.damage_regions)
                               if self.damage_regions is not None else None),
        }


class TemporalTracker:
    """Before, transition and result around an action.

    Marking an action records the last settled sequence as before. Frames
    that change after the mark are transition. When change stops for the
    settle window, the first quiet frame is the result and later frames
    return to live. The runtime can therefore reason about cause and
    effect instead of treating every frame as an isolated screenshot.
    """

    def __init__(self, settle_seconds: float = 0.35) -> None:
        self.settle_seconds = settle_seconds
        self.action_id = ""
        self.marked_sequence = 0
        self.marked_at = 0.0
        self.last_change_at = 0.0
        self.phase = "live"
        self.timeline: List[Dict[str, Any]] = []

    def mark(self, action_id: str, last_sequence: int) -> Dict[str, Any]:
        self.action_id = action_id
        self.marked_sequence = last_sequence
        self.marked_at = time.monotonic()
        self.last_change_at = self.marked_at
        self.phase = "before"
        record = {"action_id": action_id, "phase": "before", "sequence": last_sequence, "at_epoch": time.time()}
        self.timeline.append(record)
        return record

    def classify(self, sequence: int, changed: bool) -> Tuple[str, str]:
        if not self.action_id:
            return "live", ""
        now = time.monotonic()
        if sequence <= self.marked_sequence:
            return "before", self.action_id
        if changed:
            self.last_change_at = now
            if self.phase != "transition":
                self.phase = "transition"
                self.timeline.append({"action_id": self.action_id, "phase": "transition", "sequence": sequence, "at_epoch": time.time()})
            return "transition", self.action_id
        if self.phase == "transition" and now - self.last_change_at >= self.settle_seconds:
            self.phase = "result"
            self.timeline.append({"action_id": self.action_id, "phase": "result", "sequence": sequence, "at_epoch": time.time()})
            action_id = self.action_id
            self.action_id = ""
            return "result", action_id
        if self.phase == "before" and now - self.marked_at >= self.settle_seconds:
            self.phase = "result"
            self.timeline.append({"action_id": self.action_id, "phase": "result", "sequence": sequence, "at_epoch": time.time(), "note": "no visible change"})
            action_id = self.action_id
            self.action_id = ""
            return "result", action_id
        return self.phase, self.action_id

    def state(self) -> Dict[str, Any]:
        return {
            "phase": self.phase,
            "action_id": self.action_id,
            "marked_sequence": self.marked_sequence,
            "timeline": list(self.timeline[-30:]),
        }


class LatestFrameBuffer:
    """Bounded backpressure. Slow consumers get the newest frame and a
    dropped count, never an ever growing queue of stale frames."""

    def __init__(self, capacity: int = 4) -> None:
        self.capacity = max(1, capacity)
        self.packets: List[FramePacket] = []
        self.dropped = 0
        self.consumer_sequence = 0
        self.condition = threading.Condition()

    def put(self, packet: FramePacket) -> None:
        with self.condition:
            self.packets.append(packet)
            while len(self.packets) > self.capacity:
                self.packets.pop(0)
                self.dropped += 1
            self.condition.notify_all()

    def latest(self) -> Optional[FramePacket]:
        with self.condition:
            return self.packets[-1] if self.packets else None

    def next_after(self, sequence: int, timeout: float = 5.0) -> Optional[FramePacket]:
        deadline = time.monotonic() + timeout
        with self.condition:
            while True:
                for packet in self.packets:
                    if packet.sequence > sequence:
                        self.consumer_sequence = packet.sequence
                        return packet
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self.condition.wait(remaining)

    def lag(self) -> int:
        with self.condition:
            if not self.packets:
                return 0
            return max(0, self.packets[-1].sequence - self.consumer_sequence)

    def state(self) -> Dict[str, Any]:
        with self.condition:
            return {
                "capacity": self.capacity,
                "buffered": len(self.packets),
                "dropped_stale": self.dropped,
                "consumer_sequence": self.consumer_sequence,
                "latest_sequence": self.packets[-1].sequence if self.packets else 0,
                "lag": self.lag(),
            }


class ReconnectPolicy:
    """Resume from the last seen sequence with capped backoff and gap
    reporting, so a dropped transport never restarts sight from zero."""

    def __init__(self, base_seconds: float = 0.25, cap_seconds: float = 5.0) -> None:
        self.base_seconds = base_seconds
        self.cap_seconds = cap_seconds
        self.attempts = 0
        self.last_sequence = 0
        self.gaps: List[Dict[str, int]] = []

    def delay(self) -> float:
        self.attempts += 1
        return min(self.cap_seconds, self.base_seconds * (2 ** (self.attempts - 1)))

    def observe(self, sequence: int) -> Dict[str, Any]:
        gap = 0
        if self.last_sequence and sequence > self.last_sequence + 1:
            gap = sequence - self.last_sequence - 1
            self.gaps.append({"after": self.last_sequence, "before": sequence, "missed": gap})
        self.last_sequence = max(self.last_sequence, sequence)
        self.attempts = 0
        return {"sequence": sequence, "missed": gap, "resume_from": self.last_sequence}

    def state(self) -> Dict[str, Any]:
        return {"attempts": self.attempts, "last_sequence": self.last_sequence, "gaps": list(self.gaps[-20:])}


def plan_crop(
    origin_x: int,
    origin_y: int,
    width: int,
    height: int,
    center_x: Optional[int] = None,
    center_y: Optional[int] = None,
    crop_width: int = 480,
    crop_height: int = 320,
    rect: Optional[Dict[str, int]] = None,
) -> Dict[str, int]:
    """High resolution crop on demand, clamped to the real screen."""
    if rect:
        left = max(origin_x, int(rect.get("left", origin_x)))
        top = max(origin_y, int(rect.get("top", origin_y)))
        right = min(origin_x + width, int(rect.get("right", origin_x + width)))
        bottom = min(origin_y + height, int(rect.get("bottom", origin_y + height)))
    else:
        cx = origin_x + width // 2 if center_x is None else int(center_x)
        cy = origin_y + height // 2 if center_y is None else int(center_y)
        crop_width = max(40, min(width, int(crop_width)))
        crop_height = max(40, min(height, int(crop_height)))
        left = max(origin_x, min(origin_x + width - crop_width, cx - crop_width // 2))
        top = max(origin_y, min(origin_y + height - crop_height, cy - crop_height // 2))
        right = left + crop_width
        bottom = top + crop_height
    if right <= left or bottom <= top:
        raise ValueError("crop rectangle is empty")
    return {"left": left, "top": top, "right": right, "bottom": bottom, "width": right - left, "height": bottom - top}


def crop_point_to_screen(crop: Dict[str, int], image_width: int, image_height: int, x: float, y: float) -> Dict[str, int]:
    if image_width <= 0 or image_height <= 0:
        raise ValueError("crop image dimensions must be positive")
    screen_x = round(crop["left"] + x * crop["width"] / image_width)
    screen_y = round(crop["top"] + y * crop["height"] / image_height)
    return {"x": int(screen_x), "y": int(screen_y)}


class VisualStreamEngine:
    """Continuous capture side pipeline fed by any screenshot source."""

    def __init__(self, heartbeat_seconds: float = 1.0, buffer_capacity: int = 4) -> None:
        self.encoder = EncoderProbe()
        self.adaptive = AdaptiveController()
        self.temporal = TemporalTracker()
        self.buffer = LatestFrameBuffer(buffer_capacity)
        self.reconnect = ReconnectPolicy()
        self.heartbeat_seconds = heartbeat_seconds
        self.sequence = 0
        self.last_hash = ""
        self.last_signature: List[str] = []
        self.last_sent_at = 0.0
        self.frames_captured = 0
        self.frames_sent = 0
        self.frames_deduplicated = 0
        self.bytes_sent = 0
        self.bytes_saved = 0
        self.full_frame_bytes = 0
        self.last_packet: Optional[FramePacket] = None
        self.last_damage_coverage = 0.0
        self.lock = threading.RLock()

    def ingest(
        self,
        origin_x: int,
        origin_y: int,
        width: int,
        height: int,
        rgba: bytes,
        rectangles: Sequence[Dict[str, int]] = (),
        context_width: Optional[int] = None,
        quality: Optional[int] = None,
        prefer_hardware: bool = False,
        force: bool = False,
        damage_regions: Optional[Sequence[Dict[str, int]]] = None,
        capture_method: str = "",
        capture_ms: float = 0.0,
        captured_monotonic: Optional[float] = None,
        captured_epoch: Optional[float] = None,
        pixel_format: str = "RGBA",
    ) -> Optional[FramePacket]:
        """Encode one captured frame, or return None when deduplicated.

        The context stream stays low resolution. Precision comes from
        crop packets, never from sending every full frame. When the
        platform supplies XDamage rectangles they are the change
        truth: empty damage deduplicates without encode, and packet
        regions are the exact rectangles instead of a signature grid.
        Capture timestamps come from the capture itself so frame age
        measures real sight age, not ingest time.
        """
        if len(rgba) != width * height * 4:
            raise ValueError("RGBA buffer has the wrong size")
        if captured_monotonic is None:
            captured_monotonic = time.monotonic()
        if captured_epoch is None:
            captured_epoch = time.time()
        redacted, redactions = redact_rgba(origin_x, origin_y, width, height, rgba, rectangles)
        if damage_regions is not None:
            # Damage is change truth. Hashing and signature scanning
            # every full frame was pure lag on the live path.
            signature = self.last_signature
            digest = self.last_hash
            regions = [dict(rect) for rect in damage_regions]
            changed = bool(regions) or force or self.last_packet is None
        else:
            signature = frame_signature(width, height, redacted)
            digest = hashlib.sha256(redacted).hexdigest()
            regions = changed_regions(self.last_signature, signature) if self.last_signature else []
            changed = digest != self.last_hash
        with self.lock:
            self.frames_captured += 1
            quiet_long_enough = captured_monotonic - self.last_sent_at >= self.heartbeat_seconds
            if damage_regions is not None and not damage_regions \
                    and not force and not quiet_long_enough \
                    and self.last_packet is not None:
                self.frames_deduplicated += 1
                self.bytes_saved += len(rgba)
                return None
            if not changed and not force and not quiet_long_enough and self.last_packet is not None:
                self.frames_deduplicated += 1
                self.bytes_saved += len(self.last_packet.data)
                return None
            profile = self.adaptive.profile
            # Context width is a ceiling. Adaptive control steps
            # below it under lag, never above what the user set.
            target_width = min(context_width, profile.width) \
                if context_width else profile.width
            target_quality = quality or profile.quality
            scaled_width, scaled_height, scaled = resize_rgba(
                width, height, redacted, target_width,
                pixel_format=pixel_format)
            encode_started = time.monotonic()
            data, image_format, encoder_name = self.encoder.encode(
                scaled_width, scaled_height, scaled, target_quality, prefer_hardware=prefer_hardware
            )
            encode_ms = round((time.monotonic() - encode_started) * 1000, 2)
            self.sequence += 1
            phase, action_id = self.temporal.classify(self.sequence, changed)
            packet = FramePacket(
                sequence=self.sequence,
                captured_monotonic=captured_monotonic,
                captured_epoch=captured_epoch,
                width=scaled_width,
                height=scaled_height,
                source_width=width,
                source_height=height,
                image_format=image_format,
                encoder=encoder_name,
                data=data,
                sha256=hashlib.sha256(data).hexdigest(),
                changed=changed,
                regions=regions,
                phase=phase,
                action_id=action_id,
                redactions=redactions,
                encode_ms=encode_ms,
                capture_method=capture_method,
                capture_ms=capture_ms,
                damage_regions=([dict(rect) for rect in damage_regions]
                                if damage_regions is not None else None),
            )
            self.last_hash = digest
            self.last_signature = signature
            self.last_sent_at = captured_monotonic
            self.last_packet = packet
            self.frames_sent += 1
            self.bytes_sent += len(data)
            self.full_frame_bytes += len(rgba)
            self.bytes_saved += max(0, len(rgba) - len(data))
            self.buffer.put(packet)
            self.adaptive.observe(encode_ms, len(data), self.buffer.lag(), packet.age_ms())
            return packet

    def crop_packet(
        self,
        origin_x: int,
        origin_y: int,
        width: int,
        height: int,
        rgba: bytes,
        crop: Dict[str, int],
        rectangles: Sequence[Dict[str, int]] = (),
        quality: int = 88,
    ) -> FramePacket:
        """Full resolution crop, never downscaled by the context profile."""
        redacted, redactions = redact_rgba(origin_x, origin_y, width, height, rgba, rectangles)
        left = crop["left"] - origin_x
        top = crop["top"] - origin_y
        rows = []
        for y in range(top, top + crop["height"]):
            start = (y * width + left) * 4
            rows.append(redacted[start : start + crop["width"] * 4])
        crop_rgba = b"".join(rows)
        encode_started = time.monotonic()
        data, image_format, encoder_name = self.encoder.encode(
            crop["width"], crop["height"], crop_rgba, quality, prefer_hardware=False
        )
        encode_ms = round((time.monotonic() - encode_started) * 1000, 2)
        with self.lock:
            self.sequence += 1
            packet = FramePacket(
                sequence=self.sequence,
                captured_monotonic=time.monotonic(),
                captured_epoch=time.time(),
                width=crop["width"],
                height=crop["height"],
                source_width=width,
                source_height=height,
                image_format=image_format,
                encoder=encoder_name,
                data=data,
                sha256=hashlib.sha256(data).hexdigest(),
                changed=True,
                regions=[],
                phase="crop",
                redactions=redactions,
                encode_ms=encode_ms,
                crop=dict(crop),
            )
            self.frames_sent += 1
            self.bytes_sent += len(data)
            self.buffer.put(packet)
            return packet

    def crop_packet_region(
        self,
        crop_rgba: bytes,
        crop: Dict[str, int],
        rectangles: Sequence[Dict[str, int]] = (),
        quality: int = 88,
        capture_method: str = "",
        capture_ms: float = 0.0,
        captured_monotonic: Optional[float] = None,
        captured_epoch: Optional[float] = None,
    ) -> FramePacket:
        """Crop packet from a region captured directly at crop size.

        Adaptive crop capture reads only the crop rectangle from the
        platform, so precision sight never pays full frame cost.
        Privacy rectangles are painted in crop coordinates before
        encoding, same as full frame redaction.
        """
        if len(crop_rgba) != crop["width"] * crop["height"] * 4:
            raise ValueError("crop RGBA buffer has the wrong size")
        redacted, redactions = redact_rgba(
            crop["left"], crop["top"], crop["width"], crop["height"],
            crop_rgba, rectangles)
        encode_started = time.monotonic()
        data, image_format, encoder_name = self.encoder.encode(
            crop["width"], crop["height"], redacted, quality,
            prefer_hardware=False)
        encode_ms = round((time.monotonic() - encode_started) * 1000, 2)
        with self.lock:
            self.sequence += 1
            packet = FramePacket(
                sequence=self.sequence,
                captured_monotonic=(captured_monotonic
                                    if captured_monotonic is not None
                                    else time.monotonic()),
                captured_epoch=(captured_epoch if captured_epoch is not None
                                else time.time()),
                width=crop["width"],
                height=crop["height"],
                source_width=crop["width"],
                source_height=crop["height"],
                image_format=image_format,
                encoder=encoder_name,
                data=data,
                sha256=hashlib.sha256(data).hexdigest(),
                changed=True,
                regions=[],
                phase="crop",
                redactions=redactions,
                encode_ms=encode_ms,
                crop=dict(crop),
                capture_method=capture_method,
                capture_ms=capture_ms,
            )
            self.frames_sent += 1
            self.bytes_sent += len(data)
            self.buffer.put(packet)
            return packet

    def ingest_damage_tiles(
        self,
        origin_x: int,
        origin_y: int,
        width: int,
        height: int,
        rgba: bytes,
        damage_regions: Sequence[Dict[str, int]],
        rectangles: Sequence[Dict[str, int]] = (),
        quality: int = 80,
        tile_width: int = 480,
        tile_height: int = 270,
        capture_method: str = "",
        capture_ms: float = 0.0,
        captured_monotonic: Optional[float] = None,
        captured_epoch: Optional[float] = None,
        pixel_format: str = "RGBA",
    ) -> List[FramePacket]:
        """Encode only damaged tiles at native resolution.

        A small change, a button hover, a typed character, a spinner,
        must not pay full frame resize and encode. Damage rectangles
        snap outward to a tile grid, each damaged tile encodes alone
        in about two milliseconds on the proof machine, and the
        agent composites tiles over the last context frame. When
        damage covers most of the screen the caller should send one
        context frame instead, and this method says so by returning
        an empty list with the coverage recorded in state.
        """
        if len(rgba) != width * height * 4:
            raise ValueError("RGBA buffer has the wrong size")
        if captured_monotonic is None:
            captured_monotonic = time.monotonic()
        if captured_epoch is None:
            captured_epoch = time.time()
        tiles: Dict[Tuple[int, int], Dict[str, int]] = {}
        covered = 0
        for rect in damage_regions:
            left = max(0, int(rect.get("x", rect.get("left", 0))) - origin_x)
            top = max(0, int(rect.get("y", rect.get("top", 0))) - origin_y)
            rect_w = int(rect.get("width", int(rect.get("right", left)) - left))
            rect_h = int(rect.get("height", int(rect.get("bottom", top)) - top))
            right = min(width, left + max(0, rect_w))
            bottom = min(height, top + max(0, rect_h))
            if right <= left or bottom <= top:
                continue
            covered += (right - left) * (bottom - top)
            for ty in range(top // tile_height, (bottom - 1) // tile_height + 1):
                for tx in range(left // tile_width, (right - 1) // tile_width + 1):
                    tile_left = tx * tile_width
                    tile_top = ty * tile_height
                    tiles[(tx, ty)] = {
                        "left": origin_x + tile_left,
                        "top": origin_y + tile_top,
                        "right": origin_x + min(width, tile_left + tile_width),
                        "bottom": origin_y + min(height, tile_top + tile_height),
                        "width": min(width, tile_left + tile_width) - tile_left,
                        "height": min(height, tile_top + tile_height) - tile_top,
                    }
        coverage = covered / float(width * height) if width and height else 0.0
        self.last_damage_coverage = round(coverage, 4)
        if not tiles or coverage > 0.6 or len(tiles) > 12:
            return []
        redacted, redactions = redact_rgba(
            origin_x, origin_y, width, height, rgba, rectangles)
        packets: List[FramePacket] = []
        for tile in tiles.values():
            left = tile["left"] - origin_x
            top = tile["top"] - origin_y
            try:
                import numpy as np

                frame = np.frombuffer(redacted, dtype=np.uint8).reshape(
                    height, width, 4)
                piece = frame[top:top + tile["height"],
                              left:left + tile["width"]]
                if pixel_format == "BGRA":
                    piece = piece[:, :, [2, 1, 0, 3]]
                tile_rgba = np.ascontiguousarray(piece).tobytes()
            except Exception:
                rows = []
                for y in range(top, top + tile["height"]):
                    start = (y * width + left) * 4
                    rows.append(redacted[start:start + tile["width"] * 4])
                tile_rgba = b"".join(rows)
            encode_started = time.monotonic()
            data, image_format, encoder_name = self.encoder.encode(
                tile["width"], tile["height"], tile_rgba, quality,
                prefer_hardware=False)
            encode_ms = round((time.monotonic() - encode_started) * 1000, 2)
            with self.lock:
                self.sequence += 1
                phase, action_id = self.temporal.classify(self.sequence, True)
                packet = FramePacket(
                    sequence=self.sequence,
                    captured_monotonic=captured_monotonic,
                    captured_epoch=captured_epoch,
                    width=tile["width"], height=tile["height"],
                    source_width=width, source_height=height,
                    image_format=image_format, encoder=encoder_name,
                    data=data, sha256=hashlib.sha256(data).hexdigest(),
                    changed=True, regions=[dict(tile)], phase="tile",
                    action_id=action_id, redactions=redactions,
                    encode_ms=encode_ms, crop=dict(tile),
                    capture_method=capture_method, capture_ms=capture_ms,
                    damage_regions=[dict(r) for r in damage_regions],
                )
                self.frames_sent += 1
                self.bytes_sent += len(data)
                self.bytes_saved += max(0, len(rgba) - len(data))
                self.last_packet = packet
                self.buffer.put(packet)
                packets.append(packet)
        return packets

    def mark_action(self, action_id: str) -> Dict[str, Any]:
        return self.temporal.mark(action_id, self.sequence)

    def state(self) -> Dict[str, Any]:
        profile = self.adaptive.profile
        latest = self.last_packet.metadata() if self.last_packet else None
        return {
            "sequence": self.sequence,
            "frames_captured": self.frames_captured,
            "frames_sent": self.frames_sent,
            "frames_deduplicated": self.frames_deduplicated,
            "bytes_sent": self.bytes_sent,
            "bytes_saved": self.bytes_saved,
            "full_frame_bytes": self.full_frame_bytes,
            "context_profile": {"width": profile.width, "fps": profile.fps, "quality": profile.quality},
            "adaptive_reason": self.adaptive.last_reason,
            "encoder": self.encoder.state(),
            "buffer": self.buffer.state(),
            "temporal": self.temporal.state(),
            "reconnect": self.reconnect.state(),
            "latest": latest,
            "transport": "continuous context stream plus crop on demand",
        }

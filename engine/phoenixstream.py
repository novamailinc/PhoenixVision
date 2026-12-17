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
import math
import shutil
import subprocess
import threading
import time
import zlib
import struct
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

HARDWARE_ENCODERS = ("h264_nvenc", "h264_qsv", "h264_amf", "h264_videotoolbox")
MAX_FRAME_WIDTH = 16384
MAX_FRAME_HEIGHT = 16384
MAX_FRAME_PIXELS = 33554432
MAX_ENCODED_BYTES = 67108864
MAX_DECODE_PIXELS = MAX_FRAME_PIXELS
MAX_PENDING_BATCHES = 8
MAX_PENDING_TILES = 64
MAX_PENDING_BYTES = 33554432
MAX_DAMAGE_RECTANGLES = 4096
MAX_REDACTION_RECTANGLES = 1024


def _valid_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_frame(width: int, height: int,
                    rgba: Optional[bytes] = None) -> None:
    if not _valid_int(width) or not _valid_int(height):
        raise ValueError("frame dimensions must be integers")
    if width <= 0 or height <= 0:
        raise ValueError("frame dimensions must be positive")
    if width > MAX_FRAME_WIDTH or height > MAX_FRAME_HEIGHT:
        raise ValueError("frame dimensions exceed the supported bound")
    if width * height > MAX_FRAME_PIXELS:
        raise ValueError("frame pixel count exceeds the supported bound")
    if rgba is not None:
        if not isinstance(rgba, (bytes, bytearray, memoryview)):
            raise ValueError("frame pixels must be bytes")
        if len(rgba) != width * height * 4:
            raise ValueError("RGBA buffer has the wrong size")


def _validate_origin(origin_x: int, origin_y: int) -> None:
    if not _valid_int(origin_x) or not _valid_int(origin_y):
        raise ValueError("frame origin must use integer coordinates")
    if abs(origin_x) > 1000000 or abs(origin_y) > 1000000:
        raise ValueError("frame origin exceeds the supported bound")


def _validate_quality(quality: int) -> int:
    if isinstance(quality, bool) or not isinstance(quality, (int, float)):
        raise ValueError("quality must be a number")
    if not math.isfinite(float(quality)):
        raise ValueError("quality must be finite")
    return max(1, min(100, int(quality)))


def _png_chunk(kind: bytes, data: bytes) -> bytes:
    return (
        struct.pack(">I", len(data))
        + kind
        + data
        + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    )


def encode_png_rgba(width: int, height: int, rgba: bytes) -> bytes:
    _validate_frame(width, height, rgba)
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
    _validate_frame(width, height, rgba)
    if pixel_format not in ("RGBA", "BGRA"):
        raise ValueError("pixel format must be RGBA or BGRA")
    if not _valid_int(max_width) or max_width <= 0 \
            or max_width > MAX_FRAME_WIDTH:
        raise ValueError("maximum width exceeds the supported bound")
    if width <= max_width:
        if pixel_format == "BGRA":
            # Same size still needs channel order fixed for encoders.
            try:
                import numpy as np

                frame = np.frombuffer(rgba, dtype=np.uint8).reshape(
                    height, width, 4)
                return width, height, np.ascontiguousarray(
                    frame[:, :, [2, 1, 0, 3]]).tobytes()
            except Exception:
                swapped = bytearray(rgba)
                swapped[0::4] = rgba[2::4]
                swapped[2::4] = rgba[0::4]
                return width, height, bytes(swapped)
        return width, height, bytes(rgba)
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
    _validate_origin(origin_x, origin_y)
    _validate_frame(width, height, rgba)
    if len(rectangles) > MAX_REDACTION_RECTANGLES:
        raise ValueError("too many redaction rectangles")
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
    _validate_frame(width, height, rgba)
    if not _valid_int(columns) or not _valid_int(rows) \
            or not 1 <= columns <= 64 or not 1 <= rows <= 64:
        raise ValueError("signature grid exceeds the supported bound")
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
    if not _valid_int(columns) or not 1 <= columns <= 64:
        raise ValueError("signature columns exceed the supported bound")
    if len(previous) > 4096 or len(current) > 4096:
        raise ValueError("signature exceeds the supported bound")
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
        _validate_frame(width, height, rgba)
        quality = _validate_quality(quality)
        # Hardware codecs need even dimensions. Cropping an odd edge
        # would make the encoded picture disagree with packet size,
        # so odd frames use software and keep every pixel.
        if prefer_hardware and width % 2 == 0 and height % 2 == 0 \
                and width <= 8192 and height <= 8192:
            for name in self.available_hardware():
                if name in self.broken:
                    continue
                try:
                    data = self._encode_hardware(name, width, height, rgba)
                    if not data or len(data) > MAX_ENCODED_BYTES:
                        raise RuntimeError("hardware encoder output exceeds the bound")
                    self.last_encoder = name
                    self.hardware_frames += 1
                    return data, "h264", name
                except Exception:
                    if name not in self.broken:
                        self.broken.append(name)
                    self._available = [item for item in (self._available or []) if item != name]
        data, image_format = self._encode_software(width, height, rgba, quality)
        if not data or len(data) > MAX_ENCODED_BYTES:
            raise RuntimeError("encoded frame exceeds the supported bound")
        self.last_encoder = "software"
        self.software_frames += 1
        return data, image_format, "software"

    def _encode_hardware(self, name: str, width: int, height: int, rgba: bytes) -> bytes:
        _validate_frame(width, height, rgba)
        if width % 2 or height % 2:
            raise ValueError("hardware encoding requires even dimensions")
        even_width = width
        even_height = height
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
        _validate_frame(width, height, rgba)
        quality = _validate_quality(quality)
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

    BYTE_BUDGET_PER_SECOND = 4000000
    MAX_FRAME_BYTES = 500000

    def __init__(self, start_index: int = 2) -> None:
        if not _valid_int(start_index):
            raise ValueError("ladder start index must be an integer")
        self.index = max(0, min(len(self.LADDER) - 1, start_index))
        self.good_streak = 0
        self.adjustments = 0
        self.last_reason = "balanced start"
        self.frame_bytes_ema = 0.0
        self.projected_bytes_per_second = 0.0

    @property
    def profile(self) -> AdaptiveProfile:
        return self.LADDER[self.index]

    def observe(self, encode_ms: float, frame_bytes: int, consumer_lag: int, age_ms: float) -> Dict[str, Any]:
        values = (encode_ms, frame_bytes, consumer_lag, age_ms)
        if any(isinstance(value, bool)
               or not isinstance(value, (int, float))
               or not math.isfinite(float(value)) or float(value) < 0
               for value in values):
            raise ValueError("adaptive measurements must be finite and nonnegative")
        frame_bytes = min(int(frame_bytes), MAX_ENCODED_BYTES)
        if self.frame_bytes_ema <= 0:
            self.frame_bytes_ema = float(frame_bytes)
        else:
            self.frame_bytes_ema = (
                self.frame_bytes_ema * 0.75 + frame_bytes * 0.25)
        self.projected_bytes_per_second = (
            self.frame_bytes_ema * self.profile.fps)
        byte_pressure = (
            self.projected_bytes_per_second > self.BYTE_BUDGET_PER_SECOND
            or frame_bytes > self.MAX_FRAME_BYTES)
        # Frame age target is under 50 milliseconds. Pressure starts
        # at the target, not hundreds of milliseconds past it. Byte
        # rate is pressure too: fast encode does not make a huge
        # frame cheap to move.
        pressure = age_ms > 50 or consumer_lag >= 2 or encode_ms > 35 \
            or byte_pressure
        headroom = age_ms < 35 and consumer_lag == 0 and encode_ms < 20 \
            and self.projected_bytes_per_second \
            < self.BYTE_BUDGET_PER_SECOND * 0.45 \
            and frame_bytes <= 250000
        if pressure and self.index > 0:
            self.index -= 1
            self.adjustments += 1
            self.good_streak = 0
            self.last_reason = (
                "frame byte rate high, step down" if byte_pressure
                else "frame age or consumer lag high, step down")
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
            "frame_bytes_ema": round(self.frame_bytes_ema, 1),
            "projected_bytes_per_second": round(
                self.projected_bytes_per_second, 1),
            "byte_budget_per_second": self.BYTE_BUDGET_PER_SECOND,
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
    frame_kind: str = "context"
    composite_generation: int = 0
    composite_sequence: int = 0
    base_sequence: int = 0
    tile_index: int = -1
    tile_count: int = 0
    resync: bool = False
    origin_x: int = 0
    origin_y: int = 0

    def age_ms(self, now: Optional[float] = None) -> float:
        current = now if now is not None else time.monotonic()
        return round(max(0.0, current - self.captured_monotonic) * 1000, 2)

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
            "frame_kind": self.frame_kind,
            "composite_generation": self.composite_generation,
            "composite_sequence": self.composite_sequence,
            "base_sequence": self.base_sequence,
            "tile_index": self.tile_index,
            "tile_count": self.tile_count,
            "resync": self.resync,
            "origin_x": self.origin_x,
            "origin_y": self.origin_y,
        }


class TemporalTracker:
    """Before, transition and result around an action.

    Marking an action records the last settled sequence as before. Frames
    that change after the mark are transition. When change stops for the
    settle window, the first quiet frame is the result and later frames
    return to live. The runtime can therefore reason about cause and
    effect instead of treating every frame as an isolated screenshot.
    """

    MAX_TIMELINE = 100

    def __init__(self, settle_seconds: float = 0.35) -> None:
        if isinstance(settle_seconds, bool) \
                or not isinstance(settle_seconds, (int, float)) \
                or not math.isfinite(float(settle_seconds)) \
                or not 0 <= float(settle_seconds) <= 10:
            raise ValueError("settle seconds exceed the supported bound")
        self.settle_seconds = float(settle_seconds)
        self.action_id = ""
        self.marked_sequence = 0
        self.marked_at = 0.0
        self.last_change_at = 0.0
        self.phase = "live"
        self.timeline: List[Dict[str, Any]] = []

    def _record(self, record: Dict[str, Any]) -> None:
        self.timeline.append(record)
        if len(self.timeline) > self.MAX_TIMELINE:
            del self.timeline[:len(self.timeline) - self.MAX_TIMELINE]

    def mark(self, action_id: str, last_sequence: int) -> Dict[str, Any]:
        self.action_id = action_id
        self.marked_sequence = last_sequence
        self.marked_at = time.monotonic()
        self.last_change_at = self.marked_at
        self.phase = "before"
        record = {"action_id": action_id, "phase": "before", "sequence": last_sequence, "at_epoch": time.time()}
        self._record(record)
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
                self._record({"action_id": self.action_id, "phase": "transition", "sequence": sequence, "at_epoch": time.time()})
            return "transition", self.action_id
        if self.phase == "transition" and now - self.last_change_at >= self.settle_seconds:
            self.phase = "result"
            self._record({"action_id": self.action_id, "phase": "result", "sequence": sequence, "at_epoch": time.time()})
            action_id = self.action_id
            self.action_id = ""
            return "result", action_id
        if self.phase == "before" and now - self.marked_at >= self.settle_seconds:
            self.phase = "result"
            self._record({"action_id": self.action_id, "phase": "result", "sequence": sequence, "at_epoch": time.time(), "note": "no visible change"})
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
    """Bounded backpressure. Slow consumers get the newest packet and
    a dropped count, never an ever growing queue of stale frames.
    Count and byte bounds both apply. The newest packet is kept even
    when it alone exceeds the byte bound, so sight never goes blank
    because one frame was large."""

    MAX_CAPACITY = 64
    MAX_BYTES = 268435456

    def __init__(self, capacity: int = 4,
                 max_bytes: int = 33554432) -> None:
        if not _valid_int(capacity) or not _valid_int(max_bytes):
            raise ValueError("buffer bounds must be integers")
        self.capacity = max(1, min(self.MAX_CAPACITY, capacity))
        self.max_bytes = max(1, min(self.MAX_BYTES, max_bytes))
        self.packets: List[FramePacket] = []
        self.buffered_bytes = 0
        self.dropped = 0
        self.consumer_sequence = 0
        self.consumer_seen = False
        self.condition = threading.Condition()

    def put(self, packet: FramePacket) -> bool:
        if len(packet.data) > MAX_ENCODED_BYTES:
            raise ValueError("packet exceeds the encoded size bound")
        with self.condition:
            if self.packets and packet.sequence < self.packets[-1].sequence:
                self.dropped += 1
                return False
            self.packets.append(packet)
            self.buffered_bytes += len(packet.data)
            while len(self.packets) > 1 and (
                    len(self.packets) > self.capacity
                    or self.buffered_bytes > self.max_bytes):
                stale = self.packets.pop(0)
                self.buffered_bytes -= len(stale.data)
                self.dropped += 1
            self.condition.notify_all()
            return True

    def latest(self) -> Optional[FramePacket]:
        with self.condition:
            if not self.packets:
                return None
            packet = self.packets[-1]
            self.consumer_seen = True
            self.consumer_sequence = max(
                self.consumer_sequence, packet.sequence)
            return packet

    def next_after(self, sequence: int,
                   timeout: float = 5.0) -> Optional[FramePacket]:
        if not _valid_int(sequence) or sequence < 0:
            raise ValueError("sequence must be a nonnegative integer")
        if isinstance(timeout, bool) \
                or not isinstance(timeout, (int, float)) \
                or not math.isfinite(float(timeout)) \
                or not 0 <= float(timeout) <= 60:
            raise ValueError("timeout exceeds the supported bound")
        deadline = time.monotonic() + float(timeout)
        with self.condition:
            self.consumer_seen = True
            while True:
                if self.packets and self.packets[-1].sequence > sequence:
                    packet = self.packets[-1]
                    skipped = len({
                        item.sequence for item in self.packets
                        if max(sequence, self.consumer_sequence)
                        < item.sequence < packet.sequence})
                    self.dropped += skipped
                    self.consumer_sequence = max(
                        self.consumer_sequence, packet.sequence)
                    return packet
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self.condition.wait(remaining)

    def lag(self) -> int:
        with self.condition:
            if not self.packets or not self.consumer_seen:
                return 0
            return max(0, self.packets[-1].sequence
                       - self.consumer_sequence)

    def state(self) -> Dict[str, Any]:
        with self.condition:
            lag = 0
            if self.packets and self.consumer_seen:
                lag = max(0, self.packets[-1].sequence
                          - self.consumer_sequence)
            return {
                "capacity": self.capacity,
                "max_bytes": self.max_bytes,
                "buffered": len(self.packets),
                "buffered_bytes": self.buffered_bytes,
                "dropped_stale": self.dropped,
                "consumer_sequence": self.consumer_sequence,
                "consumer_seen": self.consumer_seen,
                "latest_sequence": self.packets[-1].sequence if self.packets else 0,
                "lag": lag,
            }


class ReconnectPolicy:
    """Resume from the last seen sequence with capped backoff and gap
    reporting, so a dropped transport never restarts sight from zero."""

    MAX_GAPS = 50

    def __init__(self, base_seconds: float = 0.25, cap_seconds: float = 5.0) -> None:
        for value in (base_seconds, cap_seconds):
            if isinstance(value, bool) \
                    or not isinstance(value, (int, float)) \
                    or not math.isfinite(float(value)) \
                    or not 0 < float(value) <= 60:
                raise ValueError("reconnect delay exceeds the supported bound")
        self.base_seconds = float(base_seconds)
        self.cap_seconds = max(self.base_seconds, float(cap_seconds))
        self.attempts = 0
        self.last_sequence = 0
        self.gaps: List[Dict[str, int]] = []

    def delay(self) -> float:
        self.attempts += 1
        return min(self.cap_seconds, self.base_seconds * (2 ** min(20, self.attempts - 1)))

    def observe(self, sequence: int) -> Dict[str, Any]:
        if not _valid_int(sequence) or sequence < 0:
            raise ValueError("sequence must be a nonnegative integer")
        gap = 0
        if self.last_sequence and sequence > self.last_sequence + 1:
            gap = sequence - self.last_sequence - 1
            self.gaps.append({"after": self.last_sequence, "before": sequence, "missed": gap})
            if len(self.gaps) > self.MAX_GAPS:
                del self.gaps[:len(self.gaps) - self.MAX_GAPS]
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
    _validate_origin(origin_x, origin_y)
    _validate_frame(width, height)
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
    _validate_frame(image_width, image_height)
    for value in (x, y):
        if isinstance(value, bool) or not isinstance(value, (int, float)) \
                or not math.isfinite(float(value)):
            raise ValueError("crop point must be finite")
    if not 0 <= float(x) <= image_width \
            or not 0 <= float(y) <= image_height:
        raise ValueError("crop point is outside the crop image")
    screen_x = round(crop["left"] + x * crop["width"] / image_width)
    screen_y = round(crop["top"] + y * crop["height"] / image_height)
    return {"x": int(screen_x), "y": int(screen_y)}


class VisualStreamEngine:
    """Continuous capture side pipeline fed by any screenshot source."""

    def __init__(self, heartbeat_seconds: float = 1.0, buffer_capacity: int = 4) -> None:
        if isinstance(heartbeat_seconds, bool) \
                or not isinstance(heartbeat_seconds, (int, float)) \
                or not math.isfinite(float(heartbeat_seconds)) \
                or not 0 <= float(heartbeat_seconds) <= 60:
            raise ValueError("heartbeat seconds exceed the supported bound")
        self.encoder = EncoderProbe()
        self.adaptive = AdaptiveController()
        self.temporal = TemporalTracker()
        self.buffer = LatestFrameBuffer(buffer_capacity)
        self.reconnect = ReconnectPolicy()
        self.heartbeat_seconds = float(heartbeat_seconds)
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
        self.last_captured_monotonic = 0.0
        self.last_damage_coverage = 0.0
        self.lock = threading.RLock()
        # Composite validity. The producer keeps a raw shadow of
        # exactly what a correct consumer composite holds: last full
        # frame plus every tile batch since. A tile batch is only
        # published when applying it to the shadow reproduces the
        # captured frame pixel exact. Any mismatch, meaning damage
        # missed a changed region, a race between damage drain and
        # capture, or a layout change the rectangles did not cover,
        # refuses the tiles and forces a full frame resync instead
        # of publishing a mixture of old and new desktop states.
        self.composite_generation = 0
        self.composite_sequence = 0
        self.composite_base_sequence = 0
        self.needs_resync = True
        self.resync_reason = "no base frame yet"
        self.resync_count = 0
        self.shadow_mismatches = 0
        self.last_shadow_diff_pixels = 0
        self.tile_batches_sent = 0
        self.tile_encode_failures = 0
        self.last_tile_error = ""
        self._shadow: Optional[bytearray] = None
        self._shadow_dims: Optional[Tuple[int, int, int, int, str]] = None
        self._shadow_version = 0

    def request_resync(self, reason: str) -> None:
        with self.lock:
            self.needs_resync = True
            self.resync_reason = str(reason)[:500]

    @staticmethod
    def _normalize_rgba(width: int, height: int, rgba: bytes,
                        pixel_format: str) -> bytes:
        _validate_frame(width, height, rgba)
        if pixel_format not in ("RGBA", "BGRA"):
            raise ValueError("pixel format must be RGBA or BGRA")
        if pixel_format != "BGRA":
            return bytes(rgba)
        try:
            import numpy as np
            frame = np.frombuffer(rgba, dtype=np.uint8).reshape(
                height, width, 4)
            return np.ascontiguousarray(frame[:, :, [2, 1, 0, 3]]).tobytes()
        except Exception:
            swapped = bytearray(rgba)
            swapped[0::4] = rgba[2::4]
            swapped[2::4] = rgba[0::4]
            return bytes(swapped)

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
        composite_base: bool = False,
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
        _validate_origin(origin_x, origin_y)
        _validate_frame(width, height, rgba)
        if pixel_format not in ("RGBA", "BGRA"):
            raise ValueError("pixel format must be RGBA or BGRA")
        if context_width is not None and (
                not _valid_int(context_width)
                or not 16 <= context_width <= MAX_FRAME_WIDTH):
            raise ValueError("context width exceeds the supported bound")
        if quality is not None:
            quality = _validate_quality(quality)
        if damage_regions is not None \
                and len(damage_regions) > MAX_DAMAGE_RECTANGLES:
            raise ValueError("too many damage rectangles")
        if isinstance(capture_ms, bool) \
                or not isinstance(capture_ms, (int, float)) \
                or not math.isfinite(float(capture_ms)) \
                or not 0 <= float(capture_ms) <= 60000:
            raise ValueError("capture milliseconds exceed the supported bound")
        now_monotonic = time.monotonic()
        if captured_monotonic is None:
            captured_monotonic = now_monotonic
        if captured_epoch is None:
            captured_epoch = time.time()
        for stamp in (captured_monotonic, captured_epoch):
            if isinstance(stamp, bool) \
                    or not isinstance(stamp, (int, float)) \
                    or not math.isfinite(float(stamp)) or float(stamp) < 0:
                raise ValueError("capture timestamps must be finite")
        # A capture stamp from the future would report negative age.
        captured_monotonic = min(float(captured_monotonic), now_monotonic)
        captured_epoch = float(captured_epoch)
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
            # Packet capture time never moves backward, even when a
            # backend hands over a stale or reordered stamp.
            captured_monotonic = max(
                captured_monotonic, self.last_captured_monotonic)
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
            target_width = width if composite_base else (
                min(context_width, profile.width)
                if context_width else profile.width)
            target_quality = quality if quality is not None else profile.quality
            if composite_base and target_width != width:
                raise ValueError(
                    "composite base frame must be native resolution")
            scaled_width, scaled_height, scaled = resize_rgba(
                width, height, redacted, target_width,
                pixel_format=pixel_format)
            encode_started = time.monotonic()
            data, image_format, encoder_name = self.encoder.encode(
                scaled_width, scaled_height, scaled, target_quality, prefer_hardware=prefer_hardware
            )
            encode_ms = round((time.monotonic() - encode_started) * 1000, 2)
            if composite_base and (scaled_width != width
                                   or scaled_height != height):
                raise ValueError(
                    "composite base frame must be native resolution")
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
                frame_kind="full" if composite_base else "context",
                resync=bool(composite_base),
                origin_x=origin_x,
                origin_y=origin_y,
            )
            if composite_base:
                self.composite_generation += 1
                self.composite_sequence += 1
                self.composite_base_sequence = self.sequence
                packet.composite_generation = self.composite_generation
                packet.composite_sequence = self.composite_sequence
                packet.base_sequence = self.sequence
                self._shadow = bytearray(redacted)
                self._shadow_dims = (origin_x, origin_y, width, height,
                                     pixel_format)
                self._shadow_version += 1
                self.needs_resync = False
                self.resync_reason = ""
                self.resync_count += 1
            self.last_hash = digest
            self.last_signature = signature
            self.last_sent_at = captured_monotonic
            self.last_captured_monotonic = captured_monotonic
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
        _validate_origin(origin_x, origin_y)
        _validate_frame(width, height, rgba)
        quality = _validate_quality(quality)
        try:
            crop_left = int(crop["left"])
            crop_top = int(crop["top"])
            crop_width = int(crop["width"])
            crop_height = int(crop["height"])
        except Exception as exc:
            raise ValueError("crop rectangle is invalid") from exc
        _validate_frame(crop_width, crop_height)
        if crop_left < origin_x or crop_top < origin_y \
                or crop_left + crop_width > origin_x + width \
                or crop_top + crop_height > origin_y + height:
            raise ValueError("crop rectangle is outside the frame")
        if int(crop.get("right", crop_left + crop_width)) \
                != crop_left + crop_width \
                or int(crop.get("bottom", crop_top + crop_height)) \
                != crop_top + crop_height:
            raise ValueError("crop rectangle edges disagree with its size")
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
                origin_x=origin_x,
                origin_y=origin_y,
            )
            self.last_captured_monotonic = max(
                self.last_captured_monotonic, packet.captured_monotonic)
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
        quality = _validate_quality(quality)
        try:
            _validate_origin(int(crop["left"]), int(crop["top"]))
            _validate_frame(int(crop["width"]), int(crop["height"]),
                            crop_rgba)
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("crop rectangle or buffer is invalid") from exc
        if captured_monotonic is not None and (
                isinstance(captured_monotonic, bool)
                or not isinstance(captured_monotonic, (int, float))
                or not math.isfinite(float(captured_monotonic))):
            raise ValueError("capture timestamp must be finite")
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
            stamp = (float(captured_monotonic)
                     if captured_monotonic is not None
                     else time.monotonic())
            stamp = max(min(stamp, time.monotonic()),
                        self.last_captured_monotonic)
            packet = FramePacket(
                sequence=self.sequence,
                captured_monotonic=stamp,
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
                origin_x=int(crop["left"]),
                origin_y=int(crop["top"]),
            )
            self.last_captured_monotonic = max(
                self.last_captured_monotonic, packet.captured_monotonic)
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
        _validate_origin(origin_x, origin_y)
        _validate_frame(width, height, rgba)
        quality = _validate_quality(quality)
        if pixel_format not in ("RGBA", "BGRA"):
            raise ValueError("pixel format must be RGBA or BGRA")
        if not _valid_int(tile_width) or not _valid_int(tile_height) \
                or not 16 <= tile_width <= 4096 \
                or not 16 <= tile_height <= 4096:
            raise ValueError("tile dimensions exceed the supported bound")
        if len(damage_regions) > MAX_DAMAGE_RECTANGLES:
            raise ValueError("too many damage rectangles")
        if captured_monotonic is None:
            captured_monotonic = time.monotonic()
        if captured_epoch is None:
            captured_epoch = time.time()
        for stamp in (captured_monotonic, captured_epoch):
            if isinstance(stamp, bool) \
                    or not isinstance(stamp, (int, float)) \
                    or not math.isfinite(float(stamp)) or float(stamp) < 0:
                raise ValueError("capture timestamps must be finite")
        captured_monotonic = min(float(captured_monotonic),
                                 time.monotonic())
        captured_epoch = float(captured_epoch)
        tiles: Dict[Tuple[int, int], Dict[str, int]] = {}
        clipped_rects: List[Tuple[int, int, int, int]] = []
        for rect in damage_regions:
            try:
                left_abs = int(rect.get("x", rect.get("left", origin_x)))
                top_abs = int(rect.get("y", rect.get("top", origin_y)))
                if "width" in rect:
                    right_abs = left_abs + int(rect["width"])
                else:
                    right_abs = int(rect.get("right", left_abs))
                if "height" in rect:
                    bottom_abs = top_abs + int(rect["height"])
                else:
                    bottom_abs = int(rect.get("bottom", top_abs))
            except Exception:
                continue
            left = max(0, left_abs - origin_x)
            top = max(0, top_abs - origin_y)
            right = min(width, right_abs - origin_x)
            bottom = min(height, bottom_abs - origin_y)
            if right <= left or bottom <= top:
                continue
            clipped_rects.append((left, top, right, bottom))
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
        # Coverage is the union of damaged rectangles. Summing them
        # double counts overlap and can refuse a small change that
        # several overlapping rectangles report.
        covered = 0
        y_edges = sorted({edge for rect in clipped_rects
                          for edge in (rect[1], rect[3])})
        for top, bottom in zip(y_edges, y_edges[1:]):
            intervals = sorted(
                (rect[0], rect[2]) for rect in clipped_rects
                if rect[1] <= top and rect[3] >= bottom)
            merged_left = None
            merged_right = None
            row_width = 0
            for left, right in intervals:
                if merged_left is None:
                    merged_left, merged_right = left, right
                elif left <= merged_right:
                    merged_right = max(merged_right, right)
                else:
                    row_width += merged_right - merged_left
                    merged_left, merged_right = left, right
            if merged_left is not None:
                row_width += merged_right - merged_left
            covered += row_width * (bottom - top)
            if covered > width * height * 0.6:
                break
        coverage = covered / float(width * height)
        self.last_damage_coverage = round(coverage, 4)
        if not tiles:
            return []
        if coverage > 0.6 or len(tiles) > 12:
            self.request_resync(
                "damage coverage %.3f over %d tiles" % (coverage, len(tiles)))
            return []
        with self.lock:
            shadow_ok = (
                not self.needs_resync and self._shadow is not None
                and self._shadow_dims == (origin_x, origin_y, width, height,
                                          pixel_format))
            shadow_version = self._shadow_version
            generation = self.composite_generation
            base_sequence = self.composite_base_sequence
            shadow = bytes(self._shadow or b"") if shadow_ok else b""
        if not shadow_ok:
            if not self.needs_resync:
                self.request_resync("composite base missing or geometry changed")
            return []
        redacted, redactions = redact_rgba(
            origin_x, origin_y, width, height, rgba, rectangles)
        # Shadow verification, pixel exact on raw pixels before any
        # encode. Inside the tile union the composite will hold this
        # capture by construction. Outside it, shadow and capture
        # must already agree byte for byte. Damage rectangles are a
        # hint, never truth: window moves, exposed regions,
        # disappearance, rapid layout changes and drain capture
        # races all surface here as a mismatch and force resync.
        # Row span comparison avoids copying the full shadow.
        covered_by_row: Dict[int, List[Tuple[int, int]]] = {}
        for tile in tiles.values():
            left = tile["left"] - origin_x
            top = tile["top"] - origin_y
            for y in range(top, top + tile["height"]):
                covered_by_row.setdefault(y, []).append(
                    (left, left + tile["width"]))
        mismatch = False
        for y in range(height):
            spans = covered_by_row.get(y)
            row_start = y * width * 4
            if not spans:
                if shadow[row_start:row_start + width * 4] != \
                        redacted[row_start:row_start + width * 4]:
                    mismatch = True
                    break
                continue
            cursor = 0
            for left, right in sorted(spans):
                if left > cursor:
                    a = row_start + cursor * 4
                    b = row_start + left * 4
                    if shadow[a:b] != redacted[a:b]:
                        mismatch = True
                        break
                cursor = max(cursor, right)
            if mismatch:
                break
            if cursor < width:
                a = row_start + cursor * 4
                b = row_start + width * 4
                if shadow[a:b] != redacted[a:b]:
                    mismatch = True
                    break
        if mismatch:
            diff = 0
            try:
                import numpy as np
                a = np.frombuffer(shadow, dtype=np.uint8).reshape(-1, 4)
                b = np.frombuffer(redacted, dtype=np.uint8).reshape(-1, 4)
                diff = int(np.count_nonzero(np.any(a != b, axis=1)))
            except Exception:
                diff = -1
            with self.lock:
                self.shadow_mismatches += 1
                self.last_shadow_diff_pixels = diff
            self.request_resync(
                "shadow composite mismatch %d pixels, damage did not "
                "cover the change" % diff)
            return []
        candidate = bytearray(shadow)
        for tile in tiles.values():
            left = tile["left"] - origin_x
            top = tile["top"] - origin_y
            row_bytes = tile["width"] * 4
            for y in range(top, top + tile["height"]):
                start = (y * width + left) * 4
                candidate[start:start + row_bytes] = \
                    redacted[start:start + row_bytes]
        ordered_tiles = [tiles[key] for key in sorted(tiles)]
        # Encode every tile before committing anything. Shadow,
        # sequence and composite sequence advance only after the
        # whole batch exists, so an encode failure midway can never
        # leave the producer shadow ahead of what was published.
        encoded: List[Tuple[Dict[str, int], bytes, str, str, float]] = []
        try:
            for tile in ordered_tiles:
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
                        if pixel_format == "BGRA":
                            row = bytearray(
                                redacted[start:start + tile["width"] * 4])
                            red = bytes(row[0::4])
                            row[0::4] = row[2::4]
                            row[2::4] = red
                            rows.append(bytes(row))
                        else:
                            rows.append(
                                redacted[start:start + tile["width"] * 4])
                    tile_rgba = b"".join(rows)
                encode_started = time.monotonic()
                data, image_format, encoder_name = self.encoder.encode(
                    tile["width"], tile["height"], tile_rgba, quality,
                    prefer_hardware=False)
                encode_ms = round(
                    (time.monotonic() - encode_started) * 1000, 2)
                encoded.append((tile, data, image_format, encoder_name,
                                encode_ms))
        except Exception as exc:
            # Shadow is still exactly the published composite, so a
            # retry is safe. Record the failure without forcing a
            # resync that the unchanged shadow does not need.
            with self.lock:
                self.tile_encode_failures += 1
                self.last_tile_error = str(exc)[:500]
            return []
        packets: List[FramePacket] = []
        with self.lock:
            if self.needs_resync \
                    or self._shadow_version != shadow_version \
                    or self.composite_generation != generation \
                    or self.composite_base_sequence != base_sequence:
                # Another batch or a resync landed while encoding.
                # This candidate is stale and must not commit. The
                # current shadow still matches published sight, so
                # no extra resync is forced here.
                return []
            captured_monotonic = max(
                captured_monotonic, self.last_captured_monotonic)
            self.sequence += 1
            batch_sequence = self.sequence
            self.composite_sequence += 1
            batch_composite_sequence = self.composite_sequence
            phase, action_id = self.temporal.classify(batch_sequence, True)
            for tile_index, (tile, data, image_format, encoder_name,
                             encode_ms) in enumerate(encoded):
                packet = FramePacket(
                    sequence=batch_sequence,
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
                    frame_kind="tile",
                    composite_generation=generation,
                    composite_sequence=batch_composite_sequence,
                    base_sequence=base_sequence,
                    tile_index=tile_index,
                    tile_count=len(ordered_tiles),
                    origin_x=origin_x,
                    origin_y=origin_y,
                )
                packets.append(packet)
            self._shadow = candidate
            self._shadow_version += 1
            self.tile_batches_sent += 1
            total_bytes = sum(len(packet.data) for packet in packets)
            self.frames_sent += len(packets)
            self.bytes_sent += total_bytes
            self.bytes_saved += max(0, len(rgba) - total_bytes)
            self.last_packet = packets[-1]
            self.last_sent_at = captured_monotonic
            self.last_captured_monotonic = captured_monotonic
            for packet in packets:
                self.buffer.put(packet)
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
            "composite": {
                "generation": self.composite_generation,
                "sequence": self.composite_sequence,
                "base_sequence": self.composite_base_sequence,
                "needs_resync": self.needs_resync,
                "resync_reason": self.resync_reason,
                "resync_count": self.resync_count,
                "shadow_mismatches": self.shadow_mismatches,
                "last_shadow_diff_pixels": self.last_shadow_diff_pixels,
                "tile_batches_sent": self.tile_batches_sent,
                "tile_encode_failures": self.tile_encode_failures,
                "last_tile_error": self.last_tile_error,
            },
        }


class CompositeAssembler:
    """Consumer side composite with validity, never plausible sight.

    Publishes an observation only when it is provably one desktop
    state: a full native frame, or a complete tile batch applied in
    composite sequence order on the matching generation and base.
    Partial batches, dropped tiles, out of order batches with a
    missing predecessor, generation changes and geometry changes
    never publish. They mark the composite invalid and require a
    full frame resync. Tiles arriving out of order inside one batch
    are fine. Batches arriving out of order are buffered within a
    hard count and byte bound and only published in sequence order
    once the predecessor lands. Capture time and sequence only move
    forward, tile paste is relative to the base frame origin, and
    decode refuses oversized pictures before loading pixels.
    """

    def __init__(self, max_pending_batches: int = MAX_PENDING_BATCHES,
                 max_pending_bytes: int = MAX_PENDING_BYTES) -> None:
        if not _valid_int(max_pending_batches) \
                or not _valid_int(max_pending_bytes):
            raise ValueError("pending bounds must be integers")
        self.max_pending_batches = max(
            1, min(MAX_PENDING_BATCHES, max_pending_batches))
        self.max_pending_bytes = max(
            1, min(MAX_PENDING_BYTES, max_pending_bytes))
        self.lock = threading.RLock()
        self.image = None
        self.generation = 0
        self.base_sequence = 0
        self.origin_x = 0
        self.origin_y = 0
        self.published_sequence = 0
        self.published_composite_sequence = 0
        self.published_capture_monotonic_ns = 0
        self.pending: Dict[int, Dict[str, Any]] = {}
        self.pending_bytes = 0
        self.valid = False
        self.needs_resync = True
        self.resync_reason = "no base frame yet"
        self.published_count = 0
        self.rejected_stale = 0
        self.invalid_count = 0
        self.last_metadata: Dict[str, Any] = {}
        self.published_monotonic_ns = 0

    def _invalidate(self, reason: str) -> Dict[str, Any]:
        self.valid = False
        self.needs_resync = True
        self.resync_reason = str(reason)[:500]
        self.invalid_count += 1
        self.pending.clear()
        self.pending_bytes = 0
        return {"status": "invalid", "reason": self.resync_reason,
                "needs_resync": True}

    @staticmethod
    def _meta_int(metadata: Dict[str, Any], name: str,
                  default: Optional[int] = None) -> int:
        value = metadata.get(name, default)
        if isinstance(value, bool) or value is None:
            raise ValueError("metadata field %s is invalid" % name)
        if isinstance(value, float):
            if not math.isfinite(value) or value != int(value):
                raise ValueError("metadata field %s is invalid" % name)
            value = int(value)
        if not isinstance(value, int):
            raise ValueError("metadata field %s is invalid" % name)
        return value

    @staticmethod
    def _decode(payload: bytes, expected_width: int,
                expected_height: int):
        if not isinstance(payload, (bytes, bytearray, memoryview)):
            raise ValueError("payload must be bytes")
        if not payload or len(payload) > MAX_ENCODED_BYTES:
            raise ValueError("payload size exceeds the supported bound")
        _validate_frame(expected_width, expected_height)
        from PIL import Image

        try:
            image = Image.open(io.BytesIO(bytes(payload)))
        except Exception as exc:
            if "pixel" in str(exc).lower() or "bomb" in str(exc).lower():
                raise ValueError(
                    "decoded pixel count exceeds the limit") from exc
            raise
        if image.format not in ("JPEG", "PNG"):
            raise ValueError("unsupported composite image format")
        # Header size is known before load. Refuse a decompression
        # bomb here, before any pixel allocation happens.
        if image.width <= 0 or image.height <= 0 \
                or image.width > MAX_FRAME_WIDTH \
                or image.height > MAX_FRAME_HEIGHT \
                or image.width * image.height > MAX_DECODE_PIXELS:
            raise ValueError("decoded pixel count exceeds the limit")
        if image.width != expected_width or image.height != expected_height:
            raise ValueError("decoded geometry mismatch")
        image.load()
        converted = image.convert("RGB")
        if converted.width != expected_width \
                or converted.height != expected_height:
            raise ValueError("decoded geometry mismatch")
        return converted

    def feed(self, metadata: Dict[str, Any],
             payload: bytes) -> Dict[str, Any]:
        if not isinstance(metadata, dict):
            return {"status": "ignored", "reason": "metadata is invalid"}
        kind = str(metadata.get("frame_kind", "context"))
        if kind not in ("full", "tile"):
            return {"status": "ignored", "reason": "not a composite frame"}
        with self.lock:
            try:
                return self._feed_locked(kind, metadata, payload)
            except ValueError as exc:
                return self._invalidate(str(exc))

    def _feed_locked(self, kind: str, metadata: Dict[str, Any],
                     payload: bytes) -> Dict[str, Any]:
        sequence = self._meta_int(metadata, "sequence", 0)
        generation = self._meta_int(metadata, "composite_generation", 0)
        base = self._meta_int(metadata, "base_sequence", 0)
        composite_sequence = self._meta_int(
            metadata, "composite_sequence", 0)
        capture_ns = self._meta_int(
            metadata, "captured_monotonic_ns", 0)
        origin_x = self._meta_int(metadata, "origin_x", 0)
        origin_y = self._meta_int(metadata, "origin_y", 0)
        source_width = self._meta_int(metadata, "source_width", 0)
        source_height = self._meta_int(metadata, "source_height", 0)
        if sequence <= 0 or generation <= 0 or base <= 0 \
                or composite_sequence <= 0 or capture_ns < 0:
            raise ValueError("composite identity metadata is invalid")
        _validate_origin(origin_x, origin_y)
        _validate_frame(source_width, source_height)
        if kind == "full":
            width = self._meta_int(metadata, "width", 0)
            height = self._meta_int(metadata, "height", 0)
            if width != source_width or height != source_height:
                raise ValueError("full frame is not native resolution")
            if base != sequence:
                raise ValueError("full frame base sequence mismatch")
            if self.published_sequence and (
                    sequence <= self.published_sequence
                    or generation < self.generation
                    or (capture_ns and self.published_capture_monotonic_ns
                        and capture_ns
                        < self.published_capture_monotonic_ns)):
                self.rejected_stale += 1
                return {"status": "stale",
                        "reason": "full frame is older than published sight"}
            try:
                image = self._decode(payload, width, height)
            except Exception as exc:
                return self._invalidate(
                    "full frame decode failed: %s" % exc)
            self.image = image
            self.generation = generation
            self.base_sequence = base
            self.origin_x = origin_x
            self.origin_y = origin_y
            self.published_sequence = sequence
            self.published_composite_sequence = composite_sequence
            if capture_ns:
                self.published_capture_monotonic_ns = capture_ns
            self.pending.clear()
            self.pending_bytes = 0
            self.valid = True
            self.needs_resync = False
            self.resync_reason = ""
            self.published_count += 1
            self.last_metadata = dict(metadata)
            self.published_monotonic_ns = time.monotonic_ns()
            return {"status": "published", "kind": "full",
                    "sequence": self.published_sequence,
                    "composite_sequence": self.published_composite_sequence}
        # Tile batch member.
        index = self._meta_int(metadata, "tile_index", -1)
        count = self._meta_int(metadata, "tile_count", 0)
        if not self.valid or self.image is None:
            return self._invalidate("tile batch without a valid base frame")
        if generation != self.generation or base != self.base_sequence:
            return self._invalidate(
                "tile generation or base does not match composite")
        if origin_x != self.origin_x or origin_y != self.origin_y:
            return self._invalidate("tile origin does not match base frame")
        if source_width != self.image.width \
                or source_height != self.image.height:
            return self._invalidate("tile source geometry mismatch")
        if composite_sequence <= self.published_composite_sequence \
                or sequence <= self.published_sequence:
            self.rejected_stale += 1
            return {"status": "stale", "reason": "batch already published"}
        if capture_ns and self.published_capture_monotonic_ns \
                and capture_ns < self.published_capture_monotonic_ns:
            self.rejected_stale += 1
            return {"status": "stale",
                    "reason": "tile capture time moved backward"}
        if count <= 0 or count > MAX_PENDING_TILES \
                or index < 0 or index >= count:
            return self._invalidate("tile index or count invalid")
        if composite_sequence > self.published_composite_sequence \
                + self.max_pending_batches + 1:
            return self._invalidate(
                "tile batch is beyond the bounded pending window")
        crop = metadata.get("crop")
        if not isinstance(crop, dict):
            return self._invalidate("tile crop is missing")
        crop_left = self._meta_int(crop, "left")
        crop_top = self._meta_int(crop, "top")
        crop_width = self._meta_int(crop, "width")
        crop_height = self._meta_int(crop, "height")
        crop_right = self._meta_int(crop, "right", crop_left + crop_width)
        crop_bottom = self._meta_int(
            crop, "bottom", crop_top + crop_height)
        _validate_frame(crop_width, crop_height)
        if crop_right != crop_left + crop_width \
                or crop_bottom != crop_top + crop_height:
            return self._invalidate("tile crop edges disagree with its size")
        paste_left = crop_left - self.origin_x
        paste_top = crop_top - self.origin_y
        if paste_left < 0 or paste_top < 0 \
                or paste_left + crop_width > self.image.width \
                or paste_top + crop_height > self.image.height:
            return self._invalidate("tile paste is outside the base frame")
        width = self._meta_int(metadata, "width", crop_width)
        height = self._meta_int(metadata, "height", crop_height)
        if width != crop_width or height != crop_height:
            return self._invalidate("tile size metadata mismatch")
        if not isinstance(payload, (bytes, bytearray, memoryview)) \
                or not payload or len(payload) > MAX_ENCODED_BYTES:
            return self._invalidate("tile payload size is invalid")
        batch = self.pending.get(composite_sequence)
        if batch is None:
            if len(self.pending) >= self.max_pending_batches:
                return self._invalidate(
                    "pending tile batches exceed the bound")
            batch = {"count": count, "tiles": {}, "bytes": 0,
                     "sequence": sequence, "capture_ns": capture_ns,
                     "metadata": dict(metadata)}
            self.pending[composite_sequence] = batch
        if batch["count"] != count or batch["sequence"] != sequence \
                or batch["capture_ns"] != capture_ns:
            return self._invalidate("tile batch identity changed")
        existing = batch["tiles"].get(index)
        if existing is not None:
            if existing[1] != bytes(payload):
                return self._invalidate("conflicting duplicate tile")
            return self._publish_ready()
        if self.pending_bytes + len(payload) > self.max_pending_bytes:
            return self._invalidate("pending tile bytes exceed the bound")
        batch["tiles"][index] = (dict(metadata), bytes(payload))
        batch["bytes"] += len(payload)
        self.pending_bytes += len(payload)
        return self._publish_ready()

    def _publish_ready(self) -> Dict[str, Any]:
        published = []
        while True:
            next_sequence = self.published_composite_sequence + 1
            batch = self.pending.get(next_sequence)
            if batch is None or len(batch["tiles"]) < batch["count"]:
                break
            if batch["capture_ns"] and self.published_capture_monotonic_ns \
                    and batch["capture_ns"] \
                    < self.published_capture_monotonic_ns:
                return self._invalidate(
                    "tile capture time moved backward")
            image = self.image.copy()
            try:
                for index in range(batch["count"]):
                    metadata, payload = batch["tiles"][index]
                    crop = metadata["crop"]
                    tile_image = self._decode(
                        payload, int(crop["width"]), int(crop["height"]))
                    paste_left = int(crop["left"]) - self.origin_x
                    paste_top = int(crop["top"]) - self.origin_y
                    if paste_left < 0 or paste_top < 0 \
                            or paste_left + tile_image.width > image.width \
                            or paste_top + tile_image.height > image.height:
                        return self._invalidate(
                            "tile paste is outside the base frame")
                    image.paste(tile_image, (paste_left, paste_top))
            except Exception as exc:
                return self._invalidate("tile decode failed: %s" % exc)
            del self.pending[next_sequence]
            self.pending_bytes -= batch["bytes"]
            self.image = image
            self.published_composite_sequence = next_sequence
            self.published_sequence = batch["sequence"]
            if batch["capture_ns"]:
                self.published_capture_monotonic_ns = batch["capture_ns"]
            self.last_metadata = dict(batch["metadata"])
            self.published_count += 1
            self.published_monotonic_ns = time.monotonic_ns()
            published.append(next_sequence)
        if published:
            return {"status": "published", "kind": "tile",
                    "composite_sequence": self.published_composite_sequence,
                    "published_batches": published}
        return {"status": "pending",
                "reason": "waiting for complete batch in sequence order",
                "pending_composite_sequences": sorted(self.pending),
                "expected_composite_sequence":
                    self.published_composite_sequence + 1}

    def state(self) -> Dict[str, Any]:
        with self.lock:
            return {
                "valid": self.valid,
                "needs_resync": self.needs_resync,
                "resync_reason": self.resync_reason,
                "generation": self.generation,
                "base_sequence": self.base_sequence,
                "origin_x": self.origin_x,
                "origin_y": self.origin_y,
                "published_sequence": self.published_sequence,
                "published_composite_sequence":
                    self.published_composite_sequence,
                "published_capture_monotonic_ns":
                    self.published_capture_monotonic_ns,
                "published_count": self.published_count,
                "rejected_stale": self.rejected_stale,
                "invalid_count": self.invalid_count,
                "pending_batches": sorted(self.pending),
                "pending_bytes": self.pending_bytes,
                "max_pending_batches": self.max_pending_batches,
                "max_pending_bytes": self.max_pending_bytes,
                "width": self.image.width if self.image else 0,
                "height": self.image.height if self.image else 0,
            }

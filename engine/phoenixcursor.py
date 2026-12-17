#!/usr/bin/env python3
"""Phoenix Vision virtual cursor.

The exact cursor Zenas chose: a bold black arrow pointer with a thick
white outline and a soft shadow, floating above the desktop as the
agent own visible hand. It is not the user system cursor. Each agent
thread owns a separate cursor context bound to its target window, so
parallel agents each show their own arrow in their own window while
the user cursor stays untouched wherever the platform allows
background window targeting. Full takeover is the one mode where the
virtual cursor and the real input cursor move as one.

States: idle, listening, thinking, working, paused, error, done.
The arrow itself never changes shape or colour. State reads from a
small badge at the tail plus motion: a breathing ring while
listening, orbiting dots while thinking, a click pulse on press, a
fading trail while dragging, and a guide ring at the target point.

Rendering is one shared sprite painter used by every platform
overlay, so Linux X11 and Windows show the identical cursor.
"""

from __future__ import annotations

import math
import os
import sys
import threading
import time
import uuid
from collections import deque
from typing import Any, Dict, List, Optional, Sequence, Tuple

CURSOR_STATES = ("idle", "listening", "thinking", "working", "paused", "error", "done")

# Arrow geometry in unit space, traced from the reference image:
# tip high and left, right wing out, inner notch, long tail down.
ARROW_POINTS: Tuple[Tuple[float, float], ...] = (
    (0.30, 0.04),   # tip
    (0.94, 0.42),   # right wing point
    (0.58, 0.52),   # inner notch
    (0.44, 0.98),   # tail bottom
    (0.16, 0.52),   # left inner edge
)
# The hotspot is the tip, so the arrow points at the exact pixel the
# agent means, like a real pointer.
HOTSPOT = (0.30, 0.04)

STATE_STYLE: Dict[str, Dict[str, Any]] = {
    "idle": {"accent": (120, 130, 145), "badge": "dot", "label": "Ready"},
    "listening": {"accent": (34, 197, 94), "badge": "ring", "label": "Listening"},
    "thinking": {"accent": (245, 158, 11), "badge": "orbit", "label": "Thinking"},
    "working": {"accent": (59, 130, 246), "badge": "ring", "label": "Working"},
    "paused": {"accent": (100, 116, 139), "badge": "bars", "label": "Paused"},
    "error": {"accent": (239, 68, 68), "badge": "cross", "label": "Error"},
    "done": {"accent": (34, 197, 94), "badge": "check", "label": "Done"},
}

DEFAULT_SIZE = 56  # sprite box in pixels at 1x, arrow inside with padding
MAX_CONTEXTS = 32
MAX_STEPS = 240
MAX_COORDINATE = 100000.0
MAX_TEXT_LENGTH = 160
MIN_SPRITE_SIZE = 16
MAX_SPRITE_SIZE = 256
TRAIL_MAX_POINTS = 64
TRAIL_TTL_SECONDS = 0.9
PRESS_SECONDS = 0.18
PULSE_SECONDS = 0.45
MAX_MOVEMENT_SECONDS = 5.0


def _finite_number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(name + " must be a finite number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(name + " must be a finite number")
    return number


def _coordinate(value: Any, name: str) -> float:
    number = _finite_number(value, name)
    if abs(number) > MAX_COORDINATE:
        raise ValueError(name + " is outside the supported coordinate range")
    return number


def _text(value: Any, name: str, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise ValueError(name + " must be text")
    value = value.strip()
    if not value and not allow_empty:
        raise ValueError(name + " must not be empty")
    return value[:MAX_TEXT_LENGTH]


def _steps(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("steps must be a whole number")
    if value < 1 or value > MAX_STEPS:
        raise ValueError("steps is outside the supported range")
    return value


def _sprite_size(value: Any, name: str = "size",
                 minimum: int = MIN_SPRITE_SIZE,
                 maximum: int = MAX_SPRITE_SIZE) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(name + " must be a whole number")
    if value < minimum or value > maximum:
        raise ValueError(name + " is outside the supported range")
    return value


def _duration(value: Optional[float], distance: float) -> float:
    if value is None:
        if distance < 1.0:
            return 0.0
        return min(0.45, max(0.12, distance / 2400.0))
    duration = _finite_number(value, "duration")
    if duration < 0.0 or duration > MAX_MOVEMENT_SECONDS:
        raise ValueError("duration is outside the supported range")
    return duration


def _moment(value: Optional[float]) -> float:
    if value is None:
        return time.monotonic()
    return _finite_number(value, "now")


def _accent(value: Any) -> Tuple[int, int, int]:
    if (not isinstance(value, (tuple, list)) or len(value) != 3 or
            any(isinstance(item, bool) or not isinstance(item, int) or
                item < 0 or item > 255 for item in value)):
        raise ValueError("accent must contain three colour values")
    return (value[0], value[1], value[2])


def _pil():
    from PIL import Image, ImageDraw, ImageFilter
    return Image, ImageDraw, ImageFilter


def arrow_polygon(size: int, pad: float = 0.10) -> List[Tuple[float, float]]:
    """Arrow polygon in pixels inside a square sprite box."""
    size = _sprite_size(size, maximum=4096)
    pad = _finite_number(pad, "pad")
    if pad < 0.0 or pad >= 0.5:
        raise ValueError("pad is outside the supported range")
    inner = size * (1.0 - 2.0 * pad)
    return [(pad * size + x * inner, pad * size + y * inner) for x, y in ARROW_POINTS]


def hotspot_offset(size: int, pad: float = 0.10) -> Tuple[int, int]:
    size = _sprite_size(size, maximum=4096)
    pad = _finite_number(pad, "pad")
    if pad < 0.0 or pad >= 0.5:
        raise ValueError("pad is outside the supported range")
    inner = size * (1.0 - 2.0 * pad)
    return (round(pad * size + HOTSPOT[0] * inner),
            round(pad * size + HOTSPOT[1] * inner))


def render_cursor(size: int = DEFAULT_SIZE, state: str = "idle",
                  phase: float = 0.0, pulse: float = 0.0,
                  scale: float = 1.0):
    """Paint the virtual cursor sprite as an RGBA PIL image.

    Bold black arrow, thick white outline with rounded joins, soft
    drop shadow. State badge sits at the tail. Phase drives motion
    (0..1 loop), pulse is click pulse progress (0..1, 0 = none),
    scale is the press squash factor.
    """
    size = _sprite_size(size)
    phase = _finite_number(phase, "phase") % 1.0
    pulse = min(1.0, max(0.0, _finite_number(pulse, "pulse")))
    scale = min(1.5, max(0.5, _finite_number(scale, "scale")))
    Image, ImageDraw, ImageFilter = _pil()
    if state not in STATE_STYLE:
        state = "error"
    style = STATE_STYLE[state]
    accent = style["accent"]
    ss = 4  # supersample for clean edges
    box = int(size * ss)
    pad = 0.16  # room for outline, shadow, badge and pulse ring
    img = Image.new("RGBA", (box, box), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    cx = cy = box / 2.0
    # Click pulse ring expanding from the tip area.
    if pulse > 0.0:
        hx, hy = hotspot_offset(box, pad)
        radius = (0.08 + 0.22 * pulse) * box
        alpha = int(200 * (1.0 - pulse))
        width = max(2, int(0.035 * box * (1.0 - pulse * 0.5)))
        draw.ellipse([hx - radius, hy - radius, hx + radius, hy + radius],
                     outline=accent + (alpha,), width=width)
    # Listening and working breathing ring around the whole arrow.
    if style["badge"] == "ring":
        breathe = 0.5 + 0.5 * math.sin(phase * 2.0 * math.pi)
        radius = box * (0.35 + 0.04 * breathe)
        alpha = int(90 + 90 * breathe)
        draw.ellipse([cx - radius, cy - radius, cx + radius, cy + radius],
                     outline=accent + (alpha,), width=max(2, int(0.022 * box)))

    points = arrow_polygon(box, pad)
    if scale != 1.0:
        hx, hy = hotspot_offset(box, pad)
        points = [(hx + (x - hx) * scale, hy + (y - hy) * scale) for x, y in points]

    # Soft shadow: black silhouette, blurred, offset down right.
    shadow = Image.new("RGBA", (box, box), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(shadow)
    offset = 0.035 * box
    sdraw.polygon([(x + offset, y + offset * 1.4) for x, y in points],
                  fill=(0, 0, 0, 110))
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=0.030 * box))
    img.alpha_composite(shadow)
    draw = ImageDraw.Draw(img)

    # Thick white outline first, then the black fill on top. Drawing
    # the outline as a wide jointed line keeps the corners rounded
    # exactly like the reference.
    outline_width = int(0.085 * box)
    draw.line(points + [points[0]], fill=(255, 255, 255, 255),
              width=outline_width, joint="curve")
    for x, y in points:
        r = outline_width / 2.0
        draw.ellipse([x - r, y - r, x + r, y + r], fill=(255, 255, 255, 255))
    draw.polygon(points, fill=(8, 10, 14, 255))

    _draw_badge(draw, box, style, phase)
    return img.resize((size, size), Image.LANCZOS)


def _draw_badge(draw, box: int, style: Dict[str, Any], phase: float) -> None:
    accent = style["accent"]
    badge = style["badge"]
    # Badge sits low right of the tail, clear of the arrow body.
    bx, by = box * 0.68, box * 0.76
    r = box * 0.115
    if badge == "orbit":
        for i in range(3):
            angle = phase * 2.0 * math.pi + i * (2.0 * math.pi / 3.0)
            ox, oy = bx + math.cos(angle) * r, by + math.sin(angle) * r
            dot = box * 0.038
            draw.ellipse([ox - dot, oy - dot, ox + dot, oy + dot],
                         fill=accent + (255,), outline=(255, 255, 255, 255),
                         width=max(2, int(box * 0.012)))
        return
    draw.ellipse([bx - r, by - r, bx + r, by + r], fill=accent + (255,),
                 outline=(255, 255, 255, 255), width=max(2, int(box * 0.02)))
    white = (255, 255, 255, 255)
    w = max(2, int(box * 0.028))
    if badge == "check":
        draw.line([(bx - r * 0.5, by + r * 0.05), (bx - r * 0.12, by + r * 0.45),
                   (bx + r * 0.55, by - r * 0.42)], fill=white, width=w, joint="curve")
    elif badge == "cross":
        d = r * 0.42
        draw.line([(bx - d, by - d), (bx + d, by + d)], fill=white, width=w)
        draw.line([(bx - d, by + d), (bx + d, by - d)], fill=white, width=w)
    elif badge == "bars":
        for dx in (-r * 0.34, r * 0.34):
            draw.line([(bx + dx, by - r * 0.45), (bx + dx, by + r * 0.45)],
                      fill=white, width=w)
    elif badge == "dot":
        d = r * 0.30
        draw.ellipse([bx - d, by - d, bx + d, by + d], fill=white)
    # ring badge is the breathing ring already drawn


def render_trail(size: int, points: Sequence[Tuple[float, float]],
                 accent: Tuple[int, int, int] = (59, 130, 246)):
    """Fading drag trail sprite covering the given box."""
    size = _sprite_size(size, minimum=1, maximum=2048)
    accent = _accent(accent)
    if not isinstance(points, (list, tuple)):
        raise ValueError("points must be a sequence")
    clean = []
    for point in list(points)[-512:]:
        if not isinstance(point, (list, tuple)) or len(point) < 2:
            raise ValueError("each trail point must contain x and y")
        clean.append((_coordinate(point[0], "trail x"),
                      _coordinate(point[1], "trail y")))
    Image, ImageDraw, _ = _pil()
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    if len(clean) < 2:
        return img
    draw = ImageDraw.Draw(img)
    total = len(clean)
    for i in range(1, total):
        frac = i / total
        alpha = int(40 + 170 * frac)
        width = max(2, int(3 + 7 * frac))
        draw.line([clean[i - 1], clean[i]], fill=accent + (alpha,), width=width)
    return img


def render_guide(size: int = 64, phase: float = 0.0,
                 accent: Tuple[int, int, int] = (59, 130, 246)):
    """Guide point ring sprite: pulsing ring plus centre dot."""
    size = _sprite_size(size)
    phase = _finite_number(phase, "phase") % 1.0
    accent = _accent(accent)
    Image, ImageDraw, _ = _pil()
    ss = 4
    box = size * ss
    img = Image.new("RGBA", (box, box), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    breathe = 0.5 + 0.5 * math.sin(phase * 2.0 * math.pi)
    radius = box * (0.30 + 0.08 * breathe)
    c = box / 2.0
    draw.ellipse([c - radius, c - radius, c + radius, c + radius],
                 outline=accent + (230,), width=max(2, int(box * 0.035)))
    r2 = radius * 0.55
    draw.ellipse([c - r2, c - r2, c + r2, c + r2],
                 outline=(255, 255, 255, 200), width=max(2, int(box * 0.02)))
    dot = box * 0.045
    draw.ellipse([c - dot, c - dot, c + dot, c + dot], fill=accent + (255,))
    return img.resize((size, size), Image.LANCZOS)


def curved_path(start: Tuple[float, float], end: Tuple[float, float],
                steps: int = 24) -> List[Tuple[float, float]]:
    """Visible curved movement path with ease in and out.

    A quadratic bezier bowed perpendicular to travel, so the arrow
    glides like a hand instead of sliding on rails. Ends exact.
    """
    steps = _steps(steps)
    if (not isinstance(start, (list, tuple)) or len(start) < 2 or
            not isinstance(end, (list, tuple)) or len(end) < 2):
        raise ValueError("path endpoints must contain x and y")
    sx = _coordinate(start[0], "start x")
    sy = _coordinate(start[1], "start y")
    ex = _coordinate(end[0], "end x")
    ey = _coordinate(end[1], "end y")
    dx, dy = ex - sx, ey - sy
    dist = math.hypot(dx, dy)
    if dist < 1.0:
        return [(ex, ey)]
    bow = min(0.22 * dist, 140.0)
    mx, my = (sx + ex) / 2.0, (sy + ey) / 2.0
    px, py = -dy / dist, dx / dist
    cx, cy = mx + px * bow, my + py * bow
    out = []
    for i in range(steps + 1):
        t = i / steps
        eased = t * t * (3.0 - 2.0 * t)  # smoothstep
        u = 1.0 - eased
        x = u * u * sx + 2 * u * eased * cx + eased * eased * ex
        y = u * u * sy + 2 * u * eased * cy + eased * eased * ey
        out.append((x, y))
    out[-1] = (ex, ey)
    return out








class CursorContext:
    """One agent thread own virtual cursor, bound to a target window.

    Movement is timed and advanced by snapshot and overlay rendering.
    A press releases on its own unless a drag or an explicit press is
    holding it. Trail points carry their own moment and expire.
    """

    def __init__(self, context_id: str, agent: str = "phoenix",
                 window_id: Optional[int] = None, window_title: str = "",
                 x: float = 0, y: float = 0) -> None:
        self.id = _text(context_id, "context id")
        self.agent = _text(agent, "agent")
        if window_id is not None and (
                isinstance(window_id, bool) or
                not isinstance(window_id, int) or window_id < 0):
            raise ValueError("window id must be a nonnegative whole number")
        self.window_id = window_id
        self.window_title = _text(window_title, "window title", True)
        self.x = _coordinate(x, "x")
        self.y = _coordinate(y, "y")
        self.state = "idle"
        self.label = STATE_STYLE["idle"]["label"]
        self.visible = True
        self.trail: deque = deque(maxlen=TRAIL_MAX_POINTS)
        self.pulse_started = 0.0
        self._press_scale = 1.0
        self._press_until = 0.0
        self._press_held = False
        self.guide: Optional[Tuple[float, float]] = None
        self.changed_at = time.time()
        self.lock = threading.RLock()
        self._movement: Optional[Dict[str, Any]] = None
        self._paused_at: Optional[float] = None

    @property
    def press_scale(self) -> float:
        return self.current_press_scale()

    @press_scale.setter
    def press_scale(self, value: float) -> None:
        scale = _finite_number(value, "press scale")
        if scale < 0.5 or scale > 1.5:
            raise ValueError("press scale is outside the supported range")
        with self.lock:
            self._press_scale = scale
            self._press_held = scale != 1.0
            self._press_until = 0.0

    def current_press_scale(self, now: Optional[float] = None) -> float:
        moment = _moment(now)
        with self.lock:
            self.advance(moment)
            if self._press_held or moment < self._press_until:
                return self._press_scale
            if self._press_until:
                self._press_until = 0.0
                self._press_scale = 1.0
            return 1.0

    def _prune_trail(self, moment: float) -> None:
        clean = []
        for point in self.trail:
            if not isinstance(point, (list, tuple)) or len(point) < 2:
                continue
            try:
                px = _coordinate(point[0], "trail x")
                py = _coordinate(point[1], "trail y")
                stamp = (_finite_number(point[2], "trail time")
                         if len(point) > 2 else moment)
            except ValueError:
                continue
            if moment - stamp <= TRAIL_TTL_SECONDS:
                clean.append((px, py, stamp))
        self.trail.clear()
        self.trail.extend(clean[-TRAIL_MAX_POINTS:])

    def trail_points(self, now: Optional[float] = None) -> List[Tuple[float, float]]:
        moment = _moment(now)
        with self.lock:
            self.advance(moment)
            self._prune_trail(moment)
            return [(point[0], point[1]) for point in self.trail]

    def _start_pulse(self, moment: float) -> None:
        self.pulse_started = moment
        self._press_scale = 0.88
        self._press_held = False
        self._press_until = moment + PRESS_SECONDS
        self.changed_at = time.time()

    def _release_press(self) -> None:
        self._press_held = False
        self._press_until = 0.0
        self._press_scale = 1.0

    def advance(self, now: Optional[float] = None) -> Tuple[float, float]:
        """Advance timed movement to the given monotonic moment."""
        moment = _moment(now)
        with self.lock:
            if self.state not in CURSOR_STATES:
                self.state = "error"
                self.label = "Unknown cursor state"
                self._movement = None
                self._paused_at = None
                self._release_press()
                self.pulse_started = 0.0
            movement = self._movement
            if movement is not None and self.state != "paused":
                path = movement["path"]
                duration = movement["duration"]
                elapsed = moment - movement["started"]
                if elapsed >= duration:
                    while movement["next_index"] < len(path):
                        index = movement["next_index"]
                        stamp = movement["started"] + duration * index / max(1, len(path) - 1)
                        self.trail.append((path[index][0], path[index][1], stamp))
                        movement["next_index"] += 1
                    self.x, self.y = movement["target"]
                    pending_click = movement["pending_click"]
                    arrival = movement["started"] + duration
                    self._movement = None
                    if movement["drag"]:
                        self._release_press()
                    if pending_click:
                        self._start_pulse(arrival)
                    self.changed_at = time.time()
                elif elapsed > 0.0:
                    fraction = elapsed / duration
                    position = fraction * (len(path) - 1)
                    lower = min(len(path) - 2, int(math.floor(position)))
                    blend = position - lower
                    self.x = path[lower][0] + (path[lower + 1][0] - path[lower][0]) * blend
                    self.y = path[lower][1] + (path[lower + 1][1] - path[lower][1]) * blend
                    while movement["next_index"] <= lower:
                        index = movement["next_index"]
                        stamp = movement["started"] + duration * index / max(1, len(path) - 1)
                        self.trail.append((path[index][0], path[index][1], stamp))
                        movement["next_index"] += 1
            self._prune_trail(moment)
            return (self.x, self.y)

    def set_state(self, state: str, label: str = "",
                  now: Optional[float] = None) -> Dict[str, Any]:
        moment = _moment(now)
        clean_label = _text(label, "label", True)
        with self.lock:
            self.advance(moment)
            if state not in CURSOR_STATES:
                state = "error"
                clean_label = clean_label or "Unknown cursor state"
            if self.state == "paused" and state != "paused":
                if self._paused_at is not None:
                    shift = max(0.0, moment - self._paused_at)
                    if self._movement is not None:
                        self._movement["started"] += shift
                    if self._press_until:
                        self._press_until += shift
                    if self.pulse_started:
                        self.pulse_started += shift
                self._paused_at = None
            if state == "paused" and self.state != "paused":
                self._paused_at = moment
            if state == "error":
                self._movement = None
                self._paused_at = None
                self._release_press()
                self.pulse_started = 0.0
            elif state == "done" and self._movement is not None:
                movement = self._movement
                self.x, self.y = movement["target"]
                self.trail.append((self.x, self.y, moment))
                pending_click = movement["pending_click"]
                self._movement = None
                if movement["drag"]:
                    self._release_press()
                if pending_click:
                    self._start_pulse(moment)
            self.state = state
            self.label = clean_label or STATE_STYLE[state]["label"]
            self.changed_at = time.time()
            return self.snapshot(moment)

    def mark_failure(self, label: str = "Cursor failure",
                     now: Optional[float] = None) -> Dict[str, Any]:
        return self.set_state("error", label, now=now)

    def move_to(self, x: float, y: float, steps: int = 24,
                duration: Optional[float] = None,
                now: Optional[float] = None) -> List[Tuple[float, float]]:
        return self._move_to(x, y, steps, duration, now, False, False)

    def _move_to(self, x: float, y: float, steps: int,
                 duration: Optional[float], now: Optional[float],
                 pending_click: bool, drag: bool) -> List[Tuple[float, float]]:
        target_x = _coordinate(x, "x")
        target_y = _coordinate(y, "y")
        clean_steps = _steps(steps)
        moment = _moment(now)
        with self.lock:
            self.advance(moment)
            path = curved_path((self.x, self.y), (target_x, target_y), clean_steps)
            distance = math.hypot(target_x - self.x, target_y - self.y)
            clean_duration = _duration(duration, distance)
            if not drag and not pending_click:
                self._release_press()
            if clean_duration == 0.0 or distance < 1.0:
                self._movement = None
                self.x, self.y = target_x, target_y
                for point in path:
                    self.trail.append((point[0], point[1], moment))
                if drag:
                    self._release_press()
                if pending_click:
                    self._start_pulse(moment)
            else:
                self.trail.append((self.x, self.y, moment))
                self._movement = {
                    "path": path,
                    "started": moment,
                    "duration": clean_duration,
                    "target": (target_x, target_y),
                    "next_index": 1,
                    "pending_click": pending_click,
                    "drag": drag,
                }
                if self.state == "paused":
                    self._paused_at = moment
            self.changed_at = time.time()
            return list(path)

    def click(self, x: Optional[float] = None, y: Optional[float] = None,
              steps: int = 24, duration: Optional[float] = None,
              now: Optional[float] = None) -> Dict[str, Any]:
        if (x is None) != (y is None):
            raise ValueError("click needs both x and y or neither")
        moment = _moment(now)
        with self.lock:
            if x is not None and y is not None:
                self._move_to(x, y, steps, duration, moment, True, False)
            else:
                self.advance(moment)
                if self._movement is not None:
                    self._movement["pending_click"] = True
                    self._movement["drag"] = False
                    self._release_press()
                else:
                    self._start_pulse(moment)
            self.changed_at = time.time()
            return self.snapshot(moment)

    def press(self, now: Optional[float] = None,
              scale: float = 0.88) -> Dict[str, Any]:
        moment = _moment(now)
        clean_scale = _finite_number(scale, "press scale")
        if clean_scale < 0.5 or clean_scale > 1.5:
            raise ValueError("press scale is outside the supported range")
        with self.lock:
            self.advance(moment)
            self._press_scale = clean_scale
            self._press_held = True
            self._press_until = 0.0
            self.changed_at = time.time()
            return self.snapshot(moment)

    def release(self, now: Optional[float] = None) -> Dict[str, Any]:
        moment = _moment(now)
        with self.lock:
            self.advance(moment)
            if self._movement is not None:
                self._movement["pending_click"] = False
                self._movement["drag"] = False
            self._release_press()
            self.changed_at = time.time()
            return self.snapshot(moment)

    def drag_to(self, x: float, y: float, steps: int = 32,
                duration: Optional[float] = None,
                now: Optional[float] = None) -> List[Tuple[float, float]]:
        target_x = _coordinate(x, "x")
        target_y = _coordinate(y, "y")
        clean_steps = _steps(steps)
        moment = _moment(now)
        with self.lock:
            self.advance(moment)
            distance = math.hypot(target_x - self.x, target_y - self.y)
            clean_duration = _duration(duration, distance)
            self._press_scale = 0.92
            self._press_held = True
            self._press_until = 0.0
            return self._move_to(target_x, target_y, clean_steps,
                                 clean_duration, moment, False, True)

    def cancel_movement(self, now: Optional[float] = None) -> Dict[str, Any]:
        moment = _moment(now)
        with self.lock:
            self.advance(moment)
            self._movement = None
            self._paused_at = None
            self._release_press()
            self.changed_at = time.time()
            return self.snapshot(moment)

    def set_visible(self, visible: bool,
                    now: Optional[float] = None) -> Dict[str, Any]:
        if not isinstance(visible, bool):
            raise ValueError("visible must be true or false")
        moment = _moment(now)
        with self.lock:
            self.advance(moment)
            self.visible = visible
            if not visible:
                self._movement = None
                self._paused_at = None
                self._release_press()
                self.pulse_started = 0.0
            self.changed_at = time.time()
            return self.snapshot(moment)

    def guide_point(self, x: float, y: float,
                    now: Optional[float] = None) -> Dict[str, Any]:
        guide = (_coordinate(x, "guide x"), _coordinate(y, "guide y"))
        moment = _moment(now)
        with self.lock:
            self.advance(moment)
            self.guide = guide
            self.changed_at = time.time()
            return self.snapshot(moment)

    def clear_guide(self, now: Optional[float] = None) -> Dict[str, Any]:
        moment = _moment(now)
        with self.lock:
            self.advance(moment)
            self.guide = None
            self.changed_at = time.time()
            return self.snapshot(moment)

    def pulse_progress(self, now: Optional[float] = None) -> float:
        moment = _moment(now)
        with self.lock:
            self.advance(moment)
            if not self.pulse_started:
                return 0.0
            elapsed = moment - self.pulse_started
            if elapsed < 0.0:
                return 0.0
            if elapsed >= PULSE_SECONDS:
                self.pulse_started = 0.0
                return 0.0
            return elapsed / PULSE_SECONDS

    def snapshot(self, now: Optional[float] = None) -> Dict[str, Any]:
        moment = _moment(now)
        with self.lock:
            self.advance(moment)
            movement = self._movement
            if movement is None:
                target_x, target_y = self.x, self.y
                progress = 1.0
            else:
                target_x, target_y = movement["target"]
                if self.state == "paused" and self._paused_at is not None:
                    elapsed = self._paused_at - movement["started"]
                else:
                    elapsed = moment - movement["started"]
                progress = min(1.0, max(0.0, elapsed / movement["duration"]))
            return {
                "id": self.id,
                "agent": self.agent,
                "window_id": self.window_id,
                "window_title": self.window_title,
                "state": self.state,
                "label": self.label,
                "x": round(self.x, 1),
                "y": round(self.y, 1),
                "target_x": round(target_x, 1),
                "target_y": round(target_y, 1),
                "moving": movement is not None,
                "movement_progress": round(progress, 4),
                "pressed": self.current_press_scale(moment) != 1.0,
                "press_scale": self.current_press_scale(moment),
                "pulse_progress": round(self.pulse_progress(moment), 4),
                "visible": self.visible,
                "guide": ({"x": self.guide[0], "y": self.guide[1]}
                          if self.guide else None),
                "trail_points": len(self.trail),
                "accent": list(STATE_STYLE[self.state]["accent"]),
                "changed_at": self.changed_at,
            }


class CursorManager:
    """All agent cursor contexts on this desktop.

    Background mode keeps every context independent and bound to its
    own window. Takeover mode is explicit and reported. Context ids
    are unique and the number of contexts is bounded.
    """

    def __init__(self, max_contexts: int = MAX_CONTEXTS) -> None:
        if (isinstance(max_contexts, bool) or
                not isinstance(max_contexts, int) or
                max_contexts < 1 or max_contexts > 128):
            raise ValueError("max contexts is outside the supported range")
        self.max_contexts = max_contexts
        self.contexts: Dict[str, CursorContext] = {}
        self.mode = "background"
        self.lock = threading.RLock()

    def create(self, agent: str = "phoenix", window_id: Optional[int] = None,
               window_title: str = "", x: float = 0, y: float = 0,
               context_id: str = "") -> CursorContext:
        clean_agent = _text(agent, "agent")
        clean_title = _text(window_title, "window title", True)
        clean_x = _coordinate(x, "x")
        clean_y = _coordinate(y, "y")
        if window_id is not None and (
                isinstance(window_id, bool) or
                not isinstance(window_id, int) or window_id < 0):
            raise ValueError("window id must be a nonnegative whole number")
        requested = _text(context_id, "context id", True) if context_id else ""
        with self.lock:
            if requested and requested in self.contexts:
                raise ValueError("cursor context id already exists")
            if len(self.contexts) >= self.max_contexts:
                raise RuntimeError("cursor context limit reached")
            cid = requested
            while not cid or cid in self.contexts:
                cid = "cursor_" + uuid.uuid4().hex[:12]
            ctx = CursorContext(cid, clean_agent, window_id, clean_title,
                                clean_x, clean_y)
            self.contexts[cid] = ctx
            return ctx

    def get(self, context_id: str) -> Optional[CursorContext]:
        if not isinstance(context_id, str):
            return None
        with self.lock:
            return self.contexts.get(context_id.strip())

    def remove(self, context_id: str,
               now: Optional[float] = None) -> bool:
        if not isinstance(context_id, str):
            return False
        moment = _moment(now)
        with self.lock:
            ctx = self.contexts.pop(context_id.strip(), None)
            if ctx is None:
                return False
            ctx.cancel_movement(moment)
            ctx.set_visible(False, moment)
            return True

    def set_mode(self, mode: str) -> Dict[str, Any]:
        if mode not in ("background", "takeover"):
            raise ValueError("cursor mode must be background or takeover")
        with self.lock:
            self.mode = mode
            return self.snapshot()

    def snapshot(self, now: Optional[float] = None) -> Dict[str, Any]:
        moment = _moment(now)
        with self.lock:
            contexts = list(self.contexts.values())
            mode = self.mode
            limit = self.max_contexts
        return {
            "mode": mode,
            "user_cursor_untouched": mode == "background",
            "context_count": len(contexts),
            "max_contexts": limit,
            "contexts": [ctx.snapshot(moment) for ctx in contexts],
        }


class _OverlayHealth:
    """Shared overlay failure state and animation thread control."""

    def _init_health(self, manager: CursorManager, size: int) -> None:
        if not isinstance(manager, CursorManager):
            raise ValueError("manager must be a cursor manager")
        self.manager = manager
        self.size = _sprite_size(size)
        self.windows: Dict[Tuple[str, str], int] = {}
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.frames = 0
        self.lock = threading.RLock()
        self.failed = False
        self.last_error = ""
        self._stopped = False

    def status(self) -> Dict[str, Any]:
        return {
            "failed": self.failed,
            "last_error": self.last_error,
            "frames": self.frames,
            "running": bool(self._thread and self._thread.is_alive()),
            "stopped": self._stopped,
            "windows": len(self.windows),
        }

    def _record_failure(self, exc: BaseException) -> None:
        message = type(exc).__name__ + ": " + str(exc)
        self.failed = True
        self.last_error = message[:MAX_TEXT_LENGTH]
        with self.manager.lock:
            contexts = list(self.manager.contexts.values())
        for ctx in contexts:
            if ctx.state != "error":
                ctx.mark_failure("Cursor overlay failed")

    def _render_guarded(self, phase: Optional[float], render) -> int:
        clean_phase = ((time.time() % 1.6) / 1.6 if phase is None
                       else _finite_number(phase, "phase") % 1.0)
        if self._stopped:
            raise RuntimeError("cursor overlay has been stopped")
        try:
            painted = render(clean_phase)
            self.failed = False
            self.last_error = ""
            return painted
        except Exception as exc:
            self._record_failure(exc)
            raise

    def _prepare_start(self) -> None:
        return None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        try:
            self._prepare_start()
        except Exception as exc:
            self._record_failure(exc)
            raise
        self._stop.clear()
        self.failed = False
        self.last_error = ""
        self._stopped = False

        def loop() -> None:
            while not self._stop.is_set():
                try:
                    self.render_once()
                except Exception:
                    break
                self._stop.wait(1.0 / 30.0)

        self._thread = threading.Thread(target=loop, daemon=True,
                                        name="phoenix_virtual_cursor")
        self._thread.start()

    def _stop_common(self, destroy_window, close) -> None:
        if self._stopped and not self.windows and not (
                self._thread and self._thread.is_alive()):
            return
        self._stop.set()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=2.0)
            if self._thread.is_alive():
                error = RuntimeError("cursor overlay thread did not stop")
                self._record_failure(error)
                raise error
        first_error: Optional[Exception] = None
        with self.lock:
            for win in list(self.windows.values()):
                try:
                    destroy_window(win)
                except Exception as exc:
                    if first_error is None:
                        first_error = exc
            self.windows.clear()
            try:
                close()
            except Exception as exc:
                if first_error is None:
                    first_error = exc
            self._stopped = True
        if first_error is not None:
            self._record_failure(first_error)
            raise first_error


def _trail_geometry(points: List[Tuple[float, float]]):
    recent = points[-24:]
    xs = [point[0] for point in recent]
    ys = [point[1] for point in recent]
    left = int(math.floor(min(xs))) - 12
    top = int(math.floor(min(ys))) - 12
    span = max(max(xs) - left, max(ys) - top) + 24
    extent = int(max(48, min(math.ceil(span), 900)))
    scale = min(1.0, (extent - 24) / max(1.0, span - 24)) if span > 24 else 1.0
    local = [((point[0] - left) * scale, (point[1] - top) * scale)
             for point in recent]
    return left, top, extent, local


class X11CursorOverlay(_OverlayHealth):
    """Shaped override redirect overlay windows on Linux X11.

    The bounding shape follows the sprite alpha. The input shape is
    empty, so clicks pass through the whole overlay including the
    solid arrow. Windows never take focus and never move the user
    cursor. Animation runs on its own thread at about 30 frames a
    second. A render failure is recorded and shown on every context.
    """

    SHAPE_BOUNDING = 0
    SHAPE_INPUT = 2
    SHAPE_SET = 0

    def __init__(self, manager: CursorManager, display_name: str = "",
                 size: int = DEFAULT_SIZE) -> None:
        import ctypes
        self._init_health(manager, size)
        self.ctypes = ctypes
        self.x11 = ctypes.CDLL("libX11.so.6")
        self.xext = ctypes.CDLL("libXext.so.6")
        self._bind()
        self.display_name = display_name
        self.display = None
        self.screen = 0
        self.root = 0
        self.depth = 0
        self.visual = None
        self._open_display()

    def _open_display(self) -> None:
        if self.display:
            return
        name = (self.display_name or os.environ.get("DISPLAY", "")).encode() or None
        display = self.x11.XOpenDisplay(name)
        if not display:
            raise RuntimeError("could not open X11 display for cursor overlay")
        self.display = display
        self.screen = self.x11.XDefaultScreen(self.display)
        self.root = self.x11.XRootWindow(self.display, self.screen)
        self.depth = self.x11.XDefaultDepth(self.display, self.screen)
        self.visual = self.x11.XDefaultVisual(self.display, self.screen)
        event_base = self.ctypes.c_int()
        error_base = self.ctypes.c_int()
        if not self.xext.XShapeQueryExtension(
                self.display, self.ctypes.byref(event_base),
                self.ctypes.byref(error_base)):
            self.x11.XCloseDisplay(self.display)
            self.display = None
            raise RuntimeError("X11 shape extension is unavailable for click through overlay")

    def _prepare_start(self) -> None:
        self._open_display()

    def _bind(self) -> None:
        c = self.ctypes
        vp, ul, i = c.c_void_p, c.c_ulong, c.c_int
        self.x11.XOpenDisplay.restype = vp
        self.x11.XOpenDisplay.argtypes = [c.c_char_p]
        self.x11.XDefaultScreen.restype = i
        self.x11.XDefaultScreen.argtypes = [vp]
        self.x11.XRootWindow.restype = ul
        self.x11.XRootWindow.argtypes = [vp, i]
        self.x11.XDefaultDepth.restype = i
        self.x11.XDefaultDepth.argtypes = [vp, i]
        self.x11.XDefaultVisual.restype = vp
        self.x11.XDefaultVisual.argtypes = [vp, i]
        self.x11.XCreateSimpleWindow.restype = ul
        self.x11.XCreateSimpleWindow.argtypes = [vp, ul, i, i, c.c_uint, c.c_uint,
                                                 c.c_uint, ul, ul]
        self.x11.XCreatePixmap.restype = ul
        self.x11.XCreatePixmap.argtypes = [vp, ul, c.c_uint, c.c_uint, c.c_uint]
        self.x11.XCreateGC.restype = vp
        self.x11.XCreateGC.argtypes = [vp, ul, ul, vp]
        self.x11.XSetForeground.argtypes = [vp, vp, ul]
        self.x11.XFillRectangle.argtypes = [vp, ul, vp, i, i, c.c_uint, c.c_uint]
        self.x11.XCreateImage.restype = vp
        self.x11.XCreateImage.argtypes = [vp, vp, c.c_uint, i, i, c.c_char_p,
                                          c.c_uint, c.c_uint, i, i]
        self.x11.XPutImage.argtypes = [vp, ul, vp, vp, i, i, i, i, c.c_uint, c.c_uint]
        self.x11.XMapRaised.argtypes = [vp, ul]
        self.x11.XMoveWindow.argtypes = [vp, ul, i, i]
        self.x11.XResizeWindow.argtypes = [vp, ul, c.c_uint, c.c_uint]
        self.x11.XUnmapWindow.argtypes = [vp, ul]
        self.x11.XDestroyWindow.argtypes = [vp, ul]
        self.x11.XFreePixmap.argtypes = [vp, ul]
        self.x11.XFreeGC.argtypes = [vp, vp]
        self.x11.XFlush.argtypes = [vp]
        self.x11.XSync.argtypes = [vp, i]
        self.x11.XCloseDisplay.argtypes = [vp]
        self.x11.XChangeWindowAttributes.argtypes = [vp, ul, ul, vp]
        self.x11.XDestroyImage.argtypes = [vp]
        self.xext.XShapeQueryExtension.restype = i
        self.xext.XShapeQueryExtension.argtypes = [vp, c.POINTER(i), c.POINTER(i)]
        self.xext.XShapeCombineMask.argtypes = [vp, ul, i, i, i, ul, i]
        self.xext.XShapeCombineRectangles.argtypes = [
            vp, ul, i, i, i, vp, i, i, i]

    def _make_click_through(self, win: int) -> None:
        self.xext.XShapeCombineRectangles(
            self.display, win, self.SHAPE_INPUT, 0, 0, None, 0,
            self.SHAPE_SET, 0)

    def _window_for(self, key: Tuple[str, str],
                    size: Optional[int] = None) -> int:
        clean_size = _sprite_size(self.size if size is None else size,
                                  minimum=1, maximum=2048)
        win = self.windows.get(key)
        if win:
            self.x11.XResizeWindow(self.display, win, clean_size, clean_size)
            self._make_click_through(win)
            return win
        win = self.x11.XCreateSimpleWindow(
            self.display, self.root, -200, -200, clean_size, clean_size, 0, 0, 0)
        if not win:
            raise RuntimeError("could not create X11 cursor overlay window")
        c = self.ctypes

        class XSetWindowAttributes(c.Structure):
            _fields_ = [("background_pixmap", c.c_ulong),
                        ("background_pixel", c.c_ulong),
                        ("border_pixmap", c.c_ulong),
                        ("border_pixel", c.c_ulong),
                        ("bit_gravity", c.c_int),
                        ("win_gravity", c.c_int),
                        ("backing_store", c.c_int),
                        ("backing_planes", c.c_ulong),
                        ("backing_pixel", c.c_ulong),
                        ("save_under", c.c_int),
                        ("event_mask", c.c_long),
                        ("do_not_propagate_mask", c.c_long),
                        ("override_redirect", c.c_int),
                        ("colormap", c.c_ulong),
                        ("cursor", c.c_ulong)]

        attrs = XSetWindowAttributes()
        attrs.event_mask = 0
        attrs.override_redirect = 1
        self.x11.XChangeWindowAttributes(
            self.display, win, (1 << 11) | (1 << 9), c.byref(attrs))
        self._make_click_through(win)
        self.windows[key] = win
        return win

    def _paint(self, win: int, sprite) -> None:
        c = self.ctypes
        size = _sprite_size(sprite.size[0], minimum=1, maximum=2048)
        if sprite.size[1] != size:
            raise ValueError("cursor sprite must be square")
        rgba = sprite.convert("RGBA")
        mask = self.x11.XCreatePixmap(self.display, win, size, size, 1)
        if not mask:
            raise RuntimeError("could not create X11 cursor shape mask")
        mgc = None
        try:
            mgc = self.x11.XCreateGC(self.display, mask, 0, None)
            if not mgc:
                raise RuntimeError("could not create X11 cursor shape context")
            self.x11.XSetForeground(self.display, mgc, 0)
            self.x11.XFillRectangle(self.display, mask, mgc, 0, 0, size, size)
            self.x11.XSetForeground(self.display, mgc, 1)
            alpha = rgba.getchannel("A").load()
            for y in range(size):
                run_start = None
                for x in range(size + 1):
                    solid = x < size and alpha[x, y] > 24
                    if solid and run_start is None:
                        run_start = x
                    if not solid and run_start is not None:
                        self.x11.XFillRectangle(self.display, mask, mgc,
                                                run_start, y, x - run_start, 1)
                        run_start = None
            self.xext.XShapeCombineMask(
                self.display, win, self.SHAPE_BOUNDING, 0, 0, mask,
                self.SHAPE_SET)
            self._make_click_through(win)
        finally:
            if mgc:
                self.x11.XFreeGC(self.display, mgc)
            self.x11.XFreePixmap(self.display, mask)
        bgra = bytearray(size * size * 4)
        px = rgba.load()
        index = 0
        for y in range(size):
            for x in range(size):
                r, g, b, a = px[x, y]
                bgra[index] = b
                bgra[index + 1] = g
                bgra[index + 2] = r
                bgra[index + 3] = a
                index += 4
        buffer = c.create_string_buffer(bytes(bgra), size * size * 4)
        image = self.x11.XCreateImage(self.display, self.visual, self.depth,
                                      2, 0, buffer, size, size, 32, size * 4)
        if not image:
            raise RuntimeError("could not create X11 cursor image")
        gc = None
        try:
            gc = self.x11.XCreateGC(self.display, win, 0, None)
            if not gc:
                raise RuntimeError("could not create X11 cursor paint context")
            self.x11.XPutImage(self.display, win, gc, image, 0, 0, 0, 0,
                               size, size)
        finally:
            if gc:
                self.x11.XFreeGC(self.display, gc)

            class XImage(c.Structure):
                _fields_ = [("width", c.c_int), ("height", c.c_int),
                            ("xoffset", c.c_int), ("format", c.c_int),
                            ("data", c.c_void_p), ("byte_order", c.c_int),
                            ("bitmap_unit", c.c_int),
                            ("bitmap_bit_order", c.c_int),
                            ("bitmap_pad", c.c_int), ("depth", c.c_int),
                            ("bytes_per_line", c.c_int),
                            ("bits_per_pixel", c.c_int),
                            ("red_mask", c.c_ulong), ("green_mask", c.c_ulong),
                            ("blue_mask", c.c_ulong), ("obdata", c.c_void_p)]

            c.cast(image, c.POINTER(XImage)).contents.data = None
            self.x11.XDestroyImage(image)

    def _render(self, phase: float) -> int:
        if not self.display:
            raise RuntimeError("X11 cursor overlay display is closed")
        painted = 0
        moment = time.monotonic()
        with self.lock:
            with self.manager.lock:
                contexts = list(self.manager.contexts.values())
            live = set()
            for ctx in contexts:
                key = (ctx.id, "cursor")
                live.add(key)
                win = self._window_for(key)
                ctx.advance(moment)
                if not ctx.visible:
                    self.x11.XUnmapWindow(self.display, win)
                    continue
                sprite = render_cursor(
                    self.size, ctx.state, phase, ctx.pulse_progress(moment),
                    ctx.current_press_scale(moment))
                hx, hy = hotspot_offset(self.size, 0.16)
                self.x11.XMoveWindow(self.display, win,
                                     int(ctx.x) - hx, int(ctx.y) - hy)
                self.x11.XMapRaised(self.display, win)
                self._paint(win, sprite)
                painted += 1
                if ctx.guide:
                    guide_key = (ctx.id, "guide")
                    live.add(guide_key)
                    guide_win = self._window_for(guide_key, 64)
                    self.x11.XMoveWindow(self.display, guide_win,
                                         int(ctx.guide[0]) - 32,
                                         int(ctx.guide[1]) - 32)
                    self.x11.XMapRaised(self.display, guide_win)
                    self._paint(guide_win, render_guide(
                        64, phase, STATE_STYLE[ctx.state]["accent"]))
                points = ctx.trail_points(moment)
                if len(points) > 3:
                    trail_key = (ctx.id, "trail")
                    live.add(trail_key)
                    left, top, extent, local = _trail_geometry(points)
                    trail_win = self._window_for(trail_key, extent)
                    self.x11.XMoveWindow(self.display, trail_win, left, top)
                    self.x11.XMapRaised(self.display, trail_win)
                    self._paint(trail_win, render_trail(
                        extent, local, STATE_STYLE[ctx.state]["accent"]))
            for key, win in list(self.windows.items()):
                if key not in live:
                    self.x11.XDestroyWindow(self.display, win)
                    del self.windows[key]
            self.x11.XFlush(self.display)
            self.frames += 1
        return painted

    def render_once(self, phase: Optional[float] = None) -> int:
        """Paint every visible context once. Returns windows painted."""
        return self._render_guarded(phase, self._render)

    def _close_display(self) -> None:
        if self.display:
            self.x11.XFlush(self.display)
            self.x11.XCloseDisplay(self.display)
            self.display = None

    def stop(self) -> None:
        self._stop_common(
            lambda win: self.x11.XDestroyWindow(self.display, win),
            self._close_display)


def bgra_bytes(sprite) -> bytes:
    """RGBA sprite to premultiplied BGRA for Windows layered windows."""
    size = _sprite_size(sprite.size[0], minimum=1, maximum=2048)
    if sprite.size[1] != size:
        raise ValueError("cursor sprite must be square")
    rgba = sprite.convert("RGBA")
    out = bytearray()
    for r, g, b, a in rgba.getdata():
        out += bytes((b * a // 255, g * a // 255, r * a // 255, a))
    return bytes(out)




class _WindowsTypes:
    """Resolved Windows ctypes types for the overlay.

    Attributes are set by _windows_types. Handle attributes are
    always pointer sized, even when ctypes.wintypes does not
    define a name such as HCURSOR.
    """


def _windows_types(ctypes_module=None, wintypes_module=None):
    """Resolve every Windows type the overlay uses.

    ctypes.wintypes has no HCURSOR on some Python builds, and
    reading it raised AttributeError before the overlay could
    register its window class. Every handle name therefore falls
    back to c_void_p, which is the correct pointer sized type
    for a Windows handle. The remaining scalar and structure
    types fall back the same way, so a missing name can never
    stop the overlay from starting.
    """
    if ctypes_module is None:
        import ctypes as ctypes_module
    if wintypes_module is None:
        from ctypes import wintypes as wintypes_module
    c = ctypes_module
    w = wintypes_module
    t = _WindowsTypes()

    def pick(name, fallback):
        value = getattr(w, name, None)
        return fallback if value is None else value

    for name in ("HCURSOR", "HICON", "HBRUSH", "HINSTANCE", "HWND",
                 "HDC", "HBITMAP", "HGDIOBJ", "HMENU", "HANDLE"):
        setattr(t, name, pick(name, c.c_void_p))
    t.UINT = pick("UINT", c.c_uint)
    t.DWORD = pick("DWORD", c.c_uint)
    t.WORD = pick("WORD", c.c_ushort)
    t.LONG = pick("LONG", c.c_int)
    t.BOOL = pick("BOOL", c.c_int)
    t.ATOM = pick("ATOM", c.c_ushort)
    t.COLORREF = pick("COLORREF", c.c_uint)
    t.LPCWSTR = pick("LPCWSTR", c.c_wchar_p)
    t.WPARAM = pick("WPARAM", c.c_size_t)
    t.LPARAM = pick("LPARAM", c.c_ssize_t)
    t.LRESULT = pick("LRESULT", c.c_ssize_t)

    class POINT(c.Structure):
        _fields_ = [("x", t.LONG), ("y", t.LONG)]

    class SIZE(c.Structure):
        _fields_ = [("cx", t.LONG), ("cy", t.LONG)]

    t.POINT = pick("POINT", POINT)
    t.SIZE = pick("SIZE", SIZE)

    class WNDCLASSW(c.Structure):
        _fields_ = [("style", t.UINT), ("lpfnWndProc", c.c_void_p),
                    ("cbClsExtra", c.c_int), ("cbWndExtra", c.c_int),
                    ("hInstance", t.HINSTANCE), ("hIcon", t.HICON),
                    ("hCursor", t.HCURSOR), ("hbrBackground", t.HBRUSH),
                    ("lpszMenuName", t.LPCWSTR),
                    ("lpszClassName", t.LPCWSTR)]

    class BITMAPINFOHEADER(c.Structure):
        _fields_ = [("biSize", t.DWORD), ("biWidth", t.LONG),
                    ("biHeight", t.LONG), ("biPlanes", t.WORD),
                    ("biBitCount", t.WORD), ("biCompression", t.DWORD),
                    ("biSizeImage", t.DWORD), ("biXPelsPerMeter", t.LONG),
                    ("biYPelsPerMeter", t.LONG), ("biClrUsed", t.DWORD),
                    ("biClrImportant", t.DWORD)]

    class BLENDFUNCTION(c.Structure):
        _fields_ = [("BlendOp", c.c_byte), ("BlendFlags", c.c_byte),
                    ("SourceConstantAlpha", c.c_byte),
                    ("AlphaFormat", c.c_byte)]

    t.WNDCLASSW = WNDCLASSW
    t.BITMAPINFOHEADER = BITMAPINFOHEADER
    t.BLENDFUNCTION = BLENDFUNCTION
    return t


def _bind_windows_api(user32, gdi32, kernel32, ctypes_module, t):
    """Set pointer safe signatures on every Windows call used.

    Without argtypes and restype, ctypes treats arguments and
    return values as C int, which truncates 64 bit handles and
    pointers. Every handle and pointer below is therefore
    declared with its pointer sized type.
    """
    c = ctypes_module
    kernel32.GetModuleHandleW.argtypes = [t.LPCWSTR]
    kernel32.GetModuleHandleW.restype = t.HINSTANCE
    user32.RegisterClassW.argtypes = [c.POINTER(t.WNDCLASSW)]
    user32.RegisterClassW.restype = t.ATOM
    user32.DefWindowProcW.argtypes = [t.HWND, t.UINT, t.WPARAM, t.LPARAM]
    user32.DefWindowProcW.restype = t.LRESULT
    user32.CreateWindowExW.argtypes = [
        t.DWORD, t.LPCWSTR, t.LPCWSTR, t.DWORD,
        c.c_int, c.c_int, c.c_int, c.c_int,
        t.HWND, t.HMENU, t.HINSTANCE, c.c_void_p]
    user32.CreateWindowExW.restype = t.HWND
    user32.GetDC.argtypes = [t.HWND]
    user32.GetDC.restype = t.HDC
    user32.ReleaseDC.argtypes = [t.HWND, t.HDC]
    user32.ReleaseDC.restype = c.c_int
    user32.UpdateLayeredWindow.argtypes = [
        t.HWND, t.HDC, c.POINTER(t.POINT), c.POINTER(t.SIZE), t.HDC,
        c.POINTER(t.POINT), t.COLORREF, c.POINTER(t.BLENDFUNCTION),
        t.DWORD]
    user32.UpdateLayeredWindow.restype = t.BOOL
    user32.ShowWindow.argtypes = [t.HWND, c.c_int]
    user32.ShowWindow.restype = t.BOOL
    user32.DestroyWindow.argtypes = [t.HWND]
    user32.DestroyWindow.restype = t.BOOL
    gdi32.CreateCompatibleDC.argtypes = [t.HDC]
    gdi32.CreateCompatibleDC.restype = t.HDC
    gdi32.CreateDIBSection.argtypes = [
        t.HDC, c.POINTER(t.BITMAPINFOHEADER), t.UINT,
        c.POINTER(c.c_void_p), t.HANDLE, t.DWORD]
    gdi32.CreateDIBSection.restype = t.HBITMAP
    gdi32.SelectObject.argtypes = [t.HDC, t.HGDIOBJ]
    gdi32.SelectObject.restype = t.HGDIOBJ
    gdi32.DeleteObject.argtypes = [t.HGDIOBJ]
    gdi32.DeleteObject.restype = t.BOOL
    gdi32.DeleteDC.argtypes = [t.HDC]
    gdi32.DeleteDC.restype = t.BOOL


class WindowsCursorOverlay(_OverlayHealth):
    """Layered click through overlay windows on Windows.

    WS_EX_LAYERED with UpdateLayeredWindow gives true per pixel
    alpha, WS_EX_TRANSPARENT passes clicks through to the target
    window, WS_EX_TOPMOST keeps the arrow visible, WS_EX_TOOLWINDOW
    keeps it out of the taskbar and alt tab, and WS_EX_NOACTIVATE
    keeps focus with the target. A render failure is recorded and
    shown on every context.
    """

    WS_POPUP = 0x80000000
    WS_EX_LAYERED = 0x00080000
    WS_EX_TRANSPARENT = 0x00000020
    WS_EX_TOPMOST = 0x00000008
    WS_EX_TOOLWINDOW = 0x00000080
    WS_EX_NOACTIVATE = 0x08000000
    ULW_ALPHA = 0x00000002
    AC_SRC_OVER = 0x00
    AC_SRC_ALPHA = 0x01
    CLICK_THROUGH_STYLE = (WS_EX_LAYERED | WS_EX_TRANSPARENT |
                           WS_EX_TOPMOST | WS_EX_TOOLWINDOW |
                           WS_EX_NOACTIVATE)

    def __init__(self, manager: CursorManager, size: int = DEFAULT_SIZE) -> None:
        if sys.platform != "win32":
            raise RuntimeError("Windows cursor overlay needs Windows")
        import ctypes
        from ctypes import wintypes
        self._init_health(manager, size)
        self.ctypes = ctypes
        self.wintypes = wintypes
        self._win_types = _windows_types(ctypes, wintypes)
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        _bind_windows_api(self.user32, self.gdi32, self.kernel32,
                          ctypes, self._win_types)
        self._class_name = "PhoenixVirtualCursor"
        self._register_class()

    def _register_class(self) -> None:
        c, t = self.ctypes, self._win_types
        self._wndproc = c.WINFUNCTYPE(
            t.LRESULT, t.HWND, t.UINT, t.WPARAM, t.LPARAM)(
            lambda hwnd, msg, wp, lp: self.user32.DefWindowProcW(hwnd, msg, wp, lp))
        wc = t.WNDCLASSW()
        wc.lpfnWndProc = c.cast(self._wndproc, c.c_void_p).value
        wc.hInstance = self.kernel32.GetModuleHandleW(None)
        wc.lpszClassName = self._class_name
        if not self.user32.RegisterClassW(c.byref(wc)):
            err = c.get_last_error()
            if err != 1410:
                raise RuntimeError("RegisterClassW failed: %d" % err)

    def _window_for(self, key: Tuple[str, str],
                    size: Optional[int] = None) -> int:
        clean_size = _sprite_size(self.size if size is None else size,
                                  minimum=1, maximum=2048)
        win = self.windows.get(key)
        if win:
            return win
        win = self.user32.CreateWindowExW(
            self.CLICK_THROUGH_STYLE, self._class_name, "", self.WS_POPUP,
            -200, -200, clean_size, clean_size, None, None,
            self.kernel32.GetModuleHandleW(None), None)
        if not win:
            raise RuntimeError("CreateWindowExW failed: %d"
                               % self.ctypes.get_last_error())
        self.windows[key] = win
        return win

    def _paint(self, win: int, sprite, x: int, y: int) -> None:
        c, t = self.ctypes, self._win_types
        size = _sprite_size(sprite.size[0], minimum=1, maximum=2048)
        if sprite.size[1] != size:
            raise ValueError("cursor sprite must be square")
        clean_x = int(_coordinate(x, "overlay x"))
        clean_y = int(_coordinate(y, "overlay y"))
        data = bgra_bytes(sprite)
        header = t.BITMAPINFOHEADER()
        header.biSize = c.sizeof(t.BITMAPINFOHEADER)
        header.biWidth = size
        header.biHeight = -size
        header.biPlanes = 1
        header.biBitCount = 32
        bits = c.c_void_p()
        screen_dc = self.user32.GetDC(None)
        if not screen_dc:
            raise RuntimeError("GetDC failed: %d" % c.get_last_error())
        mem_dc = None
        bitmap = None
        old = None
        try:
            mem_dc = self.gdi32.CreateCompatibleDC(screen_dc)
            if not mem_dc:
                raise RuntimeError("CreateCompatibleDC failed: %d"
                                   % c.get_last_error())
            bitmap = self.gdi32.CreateDIBSection(
                mem_dc, c.byref(header), 0, c.byref(bits), None, 0)
            if not bitmap or not bits:
                raise RuntimeError("CreateDIBSection failed: %d"
                                   % c.get_last_error())
            c.memmove(bits, data, len(data))
            old = self.gdi32.SelectObject(mem_dc, bitmap)
            if not old:
                raise RuntimeError("SelectObject failed: %d"
                                   % c.get_last_error())

            blend = t.BLENDFUNCTION(self.AC_SRC_OVER, 0, 255, self.AC_SRC_ALPHA)
            dst = t.POINT(clean_x, clean_y)
            src = t.POINT(0, 0)
            extent = t.SIZE(size, size)
            if not self.user32.UpdateLayeredWindow(
                    win, screen_dc, c.byref(dst), c.byref(extent), mem_dc,
                    c.byref(src), 0, c.byref(blend), self.ULW_ALPHA):
                raise RuntimeError("UpdateLayeredWindow failed: %d"
                                   % c.get_last_error())
        finally:
            if mem_dc and old:
                self.gdi32.SelectObject(mem_dc, old)
            if bitmap:
                self.gdi32.DeleteObject(bitmap)
            if mem_dc:
                self.gdi32.DeleteDC(mem_dc)
            self.user32.ReleaseDC(None, screen_dc)

    def _render(self, phase: float) -> int:
        painted = 0
        moment = time.monotonic()
        with self.lock:
            with self.manager.lock:
                contexts = list(self.manager.contexts.values())
            live = set()
            for ctx in contexts:
                key = (ctx.id, "cursor")
                live.add(key)
                win = self._window_for(key)
                ctx.advance(moment)
                if not ctx.visible:
                    self.user32.ShowWindow(win, 0)
                    continue
                sprite = render_cursor(
                    self.size, ctx.state, phase, ctx.pulse_progress(moment),
                    ctx.current_press_scale(moment))
                hx, hy = hotspot_offset(self.size, 0.16)
                self._paint(win, sprite, int(ctx.x) - hx, int(ctx.y) - hy)
                self.user32.ShowWindow(win, 8)
                painted += 1
                if ctx.guide:
                    guide_key = (ctx.id, "guide")
                    live.add(guide_key)
                    guide_win = self._window_for(guide_key, 64)
                    self._paint(guide_win, render_guide(
                        64, phase, STATE_STYLE[ctx.state]["accent"]),
                        int(ctx.guide[0]) - 32, int(ctx.guide[1]) - 32)
                    self.user32.ShowWindow(guide_win, 8)
                points = ctx.trail_points(moment)
                if len(points) > 3:
                    trail_key = (ctx.id, "trail")
                    live.add(trail_key)
                    left, top, extent, local = _trail_geometry(points)
                    trail_win = self._window_for(trail_key, extent)
                    self._paint(trail_win, render_trail(
                        extent, local, STATE_STYLE[ctx.state]["accent"]),
                        left, top)
                    self.user32.ShowWindow(trail_win, 8)
            for key, win in list(self.windows.items()):
                if key not in live:
                    self.user32.DestroyWindow(win)
                    del self.windows[key]
            self.frames += 1
        return painted

    def render_once(self, phase: Optional[float] = None) -> int:
        return self._render_guarded(phase, self._render)

    def stop(self) -> None:
        self._stop_common(
            lambda win: self.user32.DestroyWindow(win),
            lambda: None)


def make_overlay(manager: CursorManager, size: int = DEFAULT_SIZE):
    """Platform overlay for this desktop, honest refusal elsewhere."""
    size = _sprite_size(size)
    if not isinstance(manager, CursorManager):
        raise ValueError("manager must be a cursor manager")
    if sys.platform == "win32":
        return WindowsCursorOverlay(manager, size)
    if os.environ.get("DISPLAY"):
        return X11CursorOverlay(manager, size=size)
    raise RuntimeError("no desktop display for virtual cursor overlay")

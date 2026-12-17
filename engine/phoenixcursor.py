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


def _pil():
    from PIL import Image, ImageDraw, ImageFilter
    return Image, ImageDraw, ImageFilter


def arrow_polygon(size: int, pad: float = 0.10) -> List[Tuple[float, float]]:
    """Arrow polygon in pixels inside a square sprite box."""
    inner = size * (1.0 - 2.0 * pad)
    return [(pad * size + x * inner, pad * size + y * inner) for x, y in ARROW_POINTS]


def hotspot_offset(size: int, pad: float = 0.10) -> Tuple[int, int]:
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
    Image, ImageDraw, _ = _pil()
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    if len(points) < 2:
        return img
    draw = ImageDraw.Draw(img)
    total = len(points)
    for i in range(1, total):
        frac = i / total
        alpha = int(40 + 170 * frac)
        width = max(2, int(3 + 7 * frac))
        draw.line([points[i - 1], points[i]], fill=accent + (alpha,), width=width)
    return img


def render_guide(size: int = 64, phase: float = 0.0,
                 accent: Tuple[int, int, int] = (59, 130, 246)):
    """Guide point ring sprite: pulsing ring plus centre dot."""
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
    if steps < 2:
        steps = 2
    sx, sy = float(start[0]), float(start[1])
    ex, ey = float(end[0]), float(end[1])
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

    The context moves its arrow, pulses on click, trails on drag and
    rings a guide point, all without touching the user system
    cursor. Background targeting means the arrow lives over its
    window while the user keeps working elsewhere.
    """

    def __init__(self, context_id: str, agent: str = "phoenix",
                 window_id: Optional[int] = None, window_title: str = "",
                 x: int = 0, y: int = 0) -> None:
        self.id = context_id
        self.agent = agent
        self.window_id = window_id
        self.window_title = window_title
        self.x = float(x)
        self.y = float(y)
        self.state = "idle"
        self.label = STATE_STYLE["idle"]["label"]
        self.visible = True
        self.trail: deque = deque(maxlen=40)
        self.pulse_started = 0.0
        self.press_scale = 1.0
        self.guide: Optional[Tuple[float, float]] = None
        self.changed_at = time.time()
        self.lock = threading.RLock()

    def set_state(self, state: str, label: str = "") -> Dict[str, Any]:
        with self.lock:
            if state not in CURSOR_STATES:
                state = "error"
                label = label or "Unknown cursor state"
            self.state = state
            self.label = label or STATE_STYLE[state]["label"]
            self.changed_at = time.time()
            return self.snapshot()

    def move_to(self, x: float, y: float, steps: int = 24) -> List[Tuple[float, float]]:
        """Curved visible movement. Returns the path frames taken."""
        with self.lock:
            path = curved_path((self.x, self.y), (x, y), steps)
            for px, py in path:
                self.trail.append((px, py))
            self.x, self.y = float(x), float(y)
            self.changed_at = time.time()
            return path

    def click(self, x: Optional[float] = None, y: Optional[float] = None) -> Dict[str, Any]:
        with self.lock:
            if x is not None and y is not None:
                self.move_to(x, y)
            self.pulse_started = time.time()
            self.press_scale = 0.88
            self.changed_at = time.time()
            return self.snapshot()

    def release(self) -> None:
        with self.lock:
            self.press_scale = 1.0

    def drag_to(self, x: float, y: float, steps: int = 32) -> List[Tuple[float, float]]:
        with self.lock:
            self.press_scale = 0.92
            path = self.move_to(x, y, steps)
            self.press_scale = 1.0
            return path

    def guide_point(self, x: float, y: float) -> Dict[str, Any]:
        with self.lock:
            self.guide = (float(x), float(y))
            self.changed_at = time.time()
            return self.snapshot()

    def clear_guide(self) -> None:
        with self.lock:
            self.guide = None

    def pulse_progress(self, now: Optional[float] = None) -> float:
        if not self.pulse_started:
            return 0.0
        elapsed = (now or time.time()) - self.pulse_started
        if elapsed < 0 or elapsed > 0.45:
            return 0.0
        return elapsed / 0.45

    def snapshot(self) -> Dict[str, Any]:
        with self.lock:
            return {
                "id": self.id,
                "agent": self.agent,
                "window_id": self.window_id,
                "window_title": self.window_title,
                "state": self.state,
                "label": self.label,
                "x": round(self.x, 1),
                "y": round(self.y, 1),
                "visible": self.visible,
                "guide": ({"x": self.guide[0], "y": self.guide[1]}
                          if self.guide else None),
                "trail_points": len(self.trail),
                "accent": list(STATE_STYLE[self.state]["accent"]),
                "changed_at": self.changed_at,
            }


class CursorManager:
    """All agent cursor contexts on this desktop.

    Background mode: every context is independent, bound to its own
    window, and the user system cursor is never moved. Takeover
    mode: the primary context drives the real input cursor too, the
    armed full takeover Zenas ordered. The mode is explicit and
    reported, never silent.
    """

    def __init__(self) -> None:
        self.contexts: Dict[str, CursorContext] = {}
        self.mode = "background"  # background or takeover
        self.lock = threading.RLock()

    def create(self, agent: str = "phoenix", window_id: Optional[int] = None,
               window_title: str = "", x: int = 0, y: int = 0,
               context_id: str = "") -> CursorContext:
        with self.lock:
            cid = context_id or ("cursor-" + uuid.uuid4().hex[:8])
            ctx = CursorContext(cid, agent, window_id, window_title, x, y)
            self.contexts[cid] = ctx
            return ctx

    def get(self, context_id: str) -> Optional[CursorContext]:
        with self.lock:
            return self.contexts.get(context_id)

    def remove(self, context_id: str) -> bool:
        with self.lock:
            return self.contexts.pop(context_id, None) is not None

    def set_mode(self, mode: str) -> Dict[str, Any]:
        if mode not in ("background", "takeover"):
            raise ValueError("cursor mode must be background or takeover")
        with self.lock:
            self.mode = mode
            return self.snapshot()

    def snapshot(self) -> Dict[str, Any]:
        with self.lock:
            return {
                "mode": self.mode,
                "user_cursor_untouched": self.mode == "background",
                "contexts": [ctx.snapshot() for ctx in self.contexts.values()],
            }


# ----------------------------------------------------------------------
# Platform overlays. One sprite painter, two window systems.
# ----------------------------------------------------------------------

class X11CursorOverlay:
    """Shaped override redirect overlay windows on Linux X11.

    Each context gets its own window shaped by the sprite alpha via
    the XShape extension, click through by shape, always on top,
    never taking focus and never moving the user cursor. Animation
    runs on its own thread at about 30 frames a second.
    """

    def __init__(self, manager: CursorManager, display_name: str = "",
                 size: int = DEFAULT_SIZE) -> None:
        import ctypes
        self.manager = manager
        self.size = size
        self.ctypes = ctypes
        self.x11 = ctypes.CDLL("libX11.so.6")
        self.xext = ctypes.CDLL("libXext.so.6")
        self._bind()
        name = (display_name or os.environ.get("DISPLAY", "")).encode() or None
        self.display = self.x11.XOpenDisplay(name)
        if not self.display:
            raise RuntimeError("could not open X11 display for cursor overlay")
        self.screen = self.x11.XDefaultScreen(self.display)
        self.root = self.x11.XRootWindow(self.display, self.screen)
        self.depth = self.x11.XDefaultDepth(self.display, self.screen)
        self.visual = self.x11.XDefaultVisual(self.display, self.screen)
        self.windows: Dict[str, int] = {}
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.frames = 0
        self.lock = threading.RLock()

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
        self.xext.XShapeCombineMask.argtypes = [vp, ul, i, i, i, ul, i]

    def _window_for(self, context_id: str, size: Optional[int] = None) -> int:
        size = size or self.size
        win = self.windows.get(context_id)
        if win:
            self.x11.XResizeWindow(self.display, win, size, size)
            return win
        win = self.x11.XCreateSimpleWindow(
            self.display, self.root, -200, -200, size, size, 0, 0, 0)
        # Override redirect so no window manager decorates or focuses it.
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
        attrs.override_redirect = 1
        # CWOverrideRedirect = 1 << 9.
        self.x11.XChangeWindowAttributes(self.display, win, 1 << 9,
                                         c.byref(attrs))
        self.windows[context_id] = win
        return win

    def _paint(self, win: int, sprite) -> None:
        c = self.ctypes
        size = sprite.size[0]
        rgba = sprite.convert("RGBA")
        # Shape mask from alpha so the window is exactly the arrow.
        mask = self.x11.XCreatePixmap(self.display, win, size, size, 1)
        mgc = self.x11.XCreateGC(self.display, mask, 0, None)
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
        # ShapeBounding = 0, ShapeSet = 0.
        self.xext.XShapeCombineMask(self.display, win, 0, 0, 0, mask, 0)
        self.x11.XFreeGC(self.display, mgc)
        self.x11.XFreePixmap(self.display, mask)
        # Premultiply over black is wrong on light desktops, so blend
        # alpha into the pixel values and let the shape cut the rest.
        bgra = bytearray(size * size * 4)
        px = rgba.load()
        i = 0
        for y in range(size):
            for x in range(size):
                r, g, b, a = px[x, y]
                bgra[i] = b
                bgra[i + 1] = g
                bgra[i + 2] = r
                bgra[i + 3] = a
                i += 4
        buffer = c.create_string_buffer(bytes(bgra), size * size * 4)
        image = self.x11.XCreateImage(self.display, self.visual, self.depth,
                                      2, 0, buffer, size, size, 32, size * 4)
        gc = self.x11.XCreateGC(self.display, win, 0, None)
        self.x11.XPutImage(self.display, win, gc, image, 0, 0, 0, 0, size, size)
        self.x11.XFreeGC(self.display, gc)
        # XDestroyImage frees the data pointer too. The buffer belongs
        # to Python, so detach it from the struct before destroying.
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

    def render_once(self, phase: Optional[float] = None) -> int:
        """Paint every visible context once. Returns windows painted."""
        if phase is None:
            phase = (time.time() % 1.6) / 1.6
        painted = 0
        with self.lock:
            live = set()
            for ctx in list(self.manager.contexts.values()):
                live.add(ctx.id)
                win = self._window_for(ctx.id)
                if not ctx.visible:
                    self.x11.XUnmapWindow(self.display, win)
                    continue
                sprite = render_cursor(self.size, ctx.state, phase,
                                       ctx.pulse_progress(), ctx.press_scale)
                hx, hy = hotspot_offset(self.size, 0.16)
                self.x11.XMoveWindow(self.display, win,
                                     int(ctx.x) - hx, int(ctx.y) - hy)
                # Map before paint or the first frame loses its pixels
                # to the expose that follows mapping.
                self.x11.XMapRaised(self.display, win)
                self._paint(win, sprite)
                painted += 1
                if ctx.guide:
                    gid = ctx.id + ":guide"
                    live.add(gid)
                    gwin = self._window_for(gid, 64)
                    self.x11.XMoveWindow(self.display, gwin,
                                         int(ctx.guide[0]) - 32,
                                         int(ctx.guide[1]) - 32)
                    self.x11.XMapRaised(self.display, gwin)
                    self._paint(gwin, render_guide(
                        64, phase, STATE_STYLE[ctx.state]["accent"]))
                if len(ctx.trail) > 3:
                    tid = ctx.id + ":trail"
                    live.add(tid)
                    points = list(ctx.trail)[-24:]
                    xs = [pt[0] for pt in points]
                    ys = [pt[1] for pt in points]
                    left, top = int(min(xs)) - 12, int(min(ys)) - 12
                    extent = int(max(max(xs) - left, max(ys) - top)) + 24
                    extent = max(48, min(extent, 900))
                    twin = self._window_for(tid, extent)
                    local = [(pt[0] - left, pt[1] - top) for pt in points]
                    self.x11.XMoveWindow(self.display, twin, left, top)
                    self.x11.XMapRaised(self.display, twin)
                    self._paint(twin, render_trail(
                        extent, local, STATE_STYLE[ctx.state]["accent"]))
            for cid, win in list(self.windows.items()):
                if cid not in live:
                    self.x11.XDestroyWindow(self.display, win)
                    del self.windows[cid]
            self.x11.XFlush(self.display)
            self.frames += 1
        return painted

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()

        def loop() -> None:
            while not self._stop.is_set():
                try:
                    self.render_once()
                except Exception:
                    break
                self._stop.wait(1.0 / 30.0)

        self._thread = threading.Thread(target=loop, daemon=True,
                                        name="phoenix-virtual-cursor")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2.0)
        with self.lock:
            for win in self.windows.values():
                self.x11.XDestroyWindow(self.display, win)
            self.windows.clear()
            self.x11.XFlush(self.display)
            self.x11.XCloseDisplay(self.display)


def bgra_bytes(sprite) -> bytes:
    """RGBA sprite to premultiplied BGRA for Windows layered windows."""
    rgba = sprite.convert("RGBA")
    out = bytearray()
    for r, g, b, a in rgba.getdata():
        out += bytes((b * a // 255, g * a // 255, r * a // 255, a))
    return bytes(out)


class WindowsCursorOverlay:
    """Layered click through overlay windows on Windows.

    WS_EX_LAYERED with UpdateLayeredWindow gives true per pixel
    alpha, WS_EX_TRANSPARENT passes clicks through to the target
    window, WS_EX_TOPMOST keeps the arrow visible, WS_EX_TOOLWINDOW
    keeps it out of the taskbar and alt tab. The user cursor is
    never moved in background mode.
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

    def __init__(self, manager: CursorManager, size: int = DEFAULT_SIZE) -> None:
        if sys.platform != "win32":
            raise RuntimeError("Windows cursor overlay needs Windows")
        import ctypes
        from ctypes import wintypes
        self.manager = manager
        self.size = size
        self.ctypes = ctypes
        self.wintypes = wintypes
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.windows: Dict[str, int] = {}
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.frames = 0
        self.lock = threading.RLock()
        self._class_name = "PhoenixVirtualCursor"
        self._register_class()

    def _register_class(self) -> None:
        c, w = self.ctypes, self.wintypes

        class WNDCLASSW(c.Structure):
            _fields_ = [("style", w.UINT), ("lpfnWndProc", c.c_void_p),
                        ("cbClsExtra", c.c_int), ("cbWndExtra", c.c_int),
                        ("hInstance", w.HINSTANCE), ("hIcon", w.HICON),
                        ("hCursor", w.HCURSOR), ("hbrBackground", w.HBRUSH),
                        ("lpszMenuName", w.LPCWSTR), ("lpszClassName", w.LPCWSTR)]

        self._wndproc = c.WINFUNCTYPE(
            c.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)(
            lambda hwnd, msg, wp, lp: self.user32.DefWindowProcW(hwnd, msg, wp, lp))
        wc = WNDCLASSW()
        wc.lpfnWndProc = c.cast(self._wndproc, c.c_void_p).value
        wc.hInstance = self.kernel32.GetModuleHandleW(None)
        wc.lpszClassName = self._class_name
        if not self.user32.RegisterClassW(c.byref(wc)):
            err = c.get_last_error()
            if err != 1410:  # class already exists
                raise RuntimeError("RegisterClassW failed: %d" % err)

    def _window_for(self, context_id: str) -> int:
        win = self.windows.get(context_id)
        if win:
            return win
        ex_style = (self.WS_EX_LAYERED | self.WS_EX_TRANSPARENT |
                    self.WS_EX_TOPMOST | self.WS_EX_TOOLWINDOW |
                    self.WS_EX_NOACTIVATE)
        win = self.user32.CreateWindowExW(
            ex_style, self._class_name, "", self.WS_POPUP,
            -200, -200, self.size, self.size, None, None,
            self.kernel32.GetModuleHandleW(None), None)
        if not win:
            raise RuntimeError("CreateWindowExW failed: %d"
                               % self.ctypes.get_last_error())
        self.windows[context_id] = win
        return win

    def _paint(self, win: int, sprite, x: int, y: int) -> None:
        c, w = self.ctypes, self.wintypes
        size = self.size
        data = bgra_bytes(sprite)

        class BITMAPINFOHEADER(c.Structure):
            _fields_ = [("biSize", w.DWORD), ("biWidth", w.LONG),
                        ("biHeight", w.LONG), ("biPlanes", w.WORD),
                        ("biBitCount", w.WORD), ("biCompression", w.DWORD),
                        ("biSizeImage", w.DWORD), ("biXPelsPerMeter", w.LONG),
                        ("biYPelsPerMeter", w.LONG), ("biClrUsed", w.DWORD),
                        ("biClrImportant", w.DWORD)]

        header = BITMAPINFOHEADER()
        header.biSize = c.sizeof(BITMAPINFOHEADER)
        header.biWidth = size
        header.biHeight = -size  # top down
        header.biPlanes = 1
        header.biBitCount = 32
        bits = c.c_void_p()
        screen_dc = self.user32.GetDC(None)
        mem_dc = self.gdi32.CreateCompatibleDC(screen_dc)
        bitmap = self.gdi32.CreateDIBSection(
            mem_dc, c.byref(header), 0, c.byref(bits), None, 0)
        if not bitmap:
            raise RuntimeError("CreateDIBSection failed")
        c.memmove(bits, data, len(data))
        old = self.gdi32.SelectObject(mem_dc, bitmap)

        class BLENDFUNCTION(c.Structure):
            _fields_ = [("BlendOp", c.c_byte), ("BlendFlags", c.c_byte),
                        ("SourceConstantAlpha", c.c_byte),
                        ("AlphaFormat", c.c_byte)]

        blend = BLENDFUNCTION(self.AC_SRC_OVER, 0, 255, self.AC_SRC_ALPHA)
        dst = w.POINT(x, y)
        src = w.POINT(0, 0)
        extent = w.SIZE(size, size)
        ok = self.user32.UpdateLayeredWindow(
            win, screen_dc, c.byref(dst), c.byref(extent), mem_dc,
            c.byref(src), 0, c.byref(blend), self.ULW_ALPHA)
        self.gdi32.SelectObject(mem_dc, old)
        self.gdi32.DeleteObject(bitmap)
        self.gdi32.DeleteDC(mem_dc)
        self.user32.ReleaseDC(None, screen_dc)
        if not ok:
            raise RuntimeError("UpdateLayeredWindow failed: %d"
                               % c.get_last_error())

    def render_once(self, phase: Optional[float] = None) -> int:
        if phase is None:
            phase = (time.time() % 1.6) / 1.6
        painted = 0
        with self.lock:
            live = set()
            for ctx in list(self.manager.contexts.values()):
                live.add(ctx.id)
                win = self._window_for(ctx.id)
                if not ctx.visible:
                    self.user32.ShowWindow(win, 0)  # SW_HIDE
                    continue
                sprite = render_cursor(self.size, ctx.state, phase,
                                       ctx.pulse_progress(), ctx.press_scale)
                hx, hy = hotspot_offset(self.size, 0.16)
                self._paint(win, sprite, int(ctx.x) - hx, int(ctx.y) - hy)
                self.user32.ShowWindow(win, 8)  # SW_SHOWNA, no activation
                painted += 1
            for cid, win in list(self.windows.items()):
                if cid not in live:
                    self.user32.DestroyWindow(win)
                    del self.windows[cid]
            self.frames += 1
        return painted

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()

        def loop() -> None:
            while not self._stop.is_set():
                try:
                    self.render_once()
                except Exception:
                    break
                self._stop.wait(1.0 / 30.0)

        self._thread = threading.Thread(target=loop, daemon=True,
                                        name="phoenix-virtual-cursor")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2.0)
        with self.lock:
            for win in self.windows.values():
                self.user32.DestroyWindow(win)
            self.windows.clear()


def make_overlay(manager: CursorManager, size: int = DEFAULT_SIZE):
    """Platform overlay for this desktop, honest refusal elsewhere."""
    if sys.platform == "win32":
        return WindowsCursorOverlay(manager, size)
    if os.environ.get("DISPLAY"):
        return X11CursorOverlay(manager, size=size)
    raise RuntimeError("no desktop display for virtual cursor overlay")

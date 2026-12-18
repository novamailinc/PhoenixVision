#!/usr/bin/env python3
"""Native Linux X11 platform layer for Phoenix Vision.

Phoenix own operating tools on Linux, like VM operation from inside the
session: XTest native input injection for mouse and keyboard, X11
window discovery and focus management, X selection clipboard, capture
with tile change detection, XFCE session awareness, and display
recovery after session changes.

Wayland is a separate platform. X11 tools do not control a Wayland
desktop, XWayland windows aside, so a Wayland session is detected and
refused plainly here instead of pretending. A Wayland backend is a
separate path with its own portals and protocols.

Capture is real MIT SHM shared memory plus XDamage change regions,
driven through the native libX11, libXext, libXdamage and libXfixes
libraries because python-xlib ships no shm or damage module. Frames
land in a SysV shared segment the X server writes directly, so no
pixel bytes cross the X socket. Damage events give the exact changed
rectangles, which map to changed tiles without signature scanning.

Capture honesty: if an extension, library or shared segment is
unavailable, capture falls back to Xlib get_image with tile
signatures and the exact reason is reported in platform state. The
path that actually ran is always the path that is claimed.
"""

from __future__ import annotations

import ctypes
import hashlib
import os
import threading
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple


def detect_session(env: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    env = dict(os.environ if env is None else env)
    session_type = env.get("XDG_SESSION_TYPE", "").lower()
    wayland = bool(env.get("WAYLAND_DISPLAY")) or session_type == "wayland"
    display = env.get("DISPLAY", "")
    desktop = env.get("XDG_CURRENT_DESKTOP", "") or env.get("DESKTOP_SESSION", "")
    return {
        "session_type": session_type or ("wayland" if wayland else
                                         "x11" if display else "unknown"),
        "wayland": wayland,
        "x11_display": display,
        "desktop": desktop,
        "xfce": "xfce" in desktop.lower(),
        "xdg_session_id": env.get("XDG_SESSION_ID", ""),
    }


class WaylandRefusal(RuntimeError):
    pass


_AUTH_LOCK = threading.RLock()


class _auth_env:
    """Point XAUTHORITY at one agent cookie while opening a display.

    X client libraries read the cookie path from the process
    environment, so parallel agents must serialize the open call
    itself. The connection keeps its authority after opening, so
    only the open is serialized, never the work.
    """

    def __init__(self, xauthority: str = "") -> None:
        self.xauthority = xauthority or ""
        self.previous: Optional[str] = None

    def __enter__(self):
        if self.xauthority:
            _AUTH_LOCK.acquire()
            self.previous = os.environ.get("XAUTHORITY")
            os.environ["XAUTHORITY"] = self.xauthority
        return self

    def __exit__(self, *exc):
        if self.xauthority:
            if self.previous is None:
                os.environ.pop("XAUTHORITY", None)
            else:
                os.environ["XAUTHORITY"] = self.previous
            _AUTH_LOCK.release()
        return False


KEYSYMS = {
    "enter": 0xFF0D, "return": 0xFF0D, "tab": 0xFF09, "space": 0x20,
    "backspace": 0xFF08, "delete": 0xFFFF, "escape": 0xFF1B, "esc": 0xFF1B,
    "left": 0xFF51, "up": 0xFF52, "right": 0xFF53, "down": 0xFF54,
    "home": 0xFF50, "end": 0xFF57, "pageup": 0xFF55, "pagedown": 0xFF56,
    "ctrl": 0xFFE3, "control": 0xFFE3, "alt": 0xFFE9, "shift": 0xFFE1,
    "super": 0xFFEB, "win": 0xFFEB,
}
for _i in range(1, 13):
    KEYSYMS["f%d" % _i] = 0xFFBD + _i

# Emergency stop is Ctrl plus Alt plus Shift plus Escape, either side
# modifier counts, matching the Windows chord exactly.
EMERGENCY_STOP_KEYSYMS = (
    (0xFFE3, 0xFFE4),   # Control left, Control right
    (0xFFE9, 0xFFEA),   # Alt left, Alt right
    (0xFFE1, 0xFFE2),   # Shift left, Shift right
    (0xFF1B,),          # Escape
)


def emergency_chord_pressed(conn) -> bool:
    """True only while every emergency stop key is physically down.

    Reads the X server keymap, so a chord held by the user is seen
    even when another window owns input focus. Any X error reports
    not pressed instead of guessing, and the caller keeps polling.
    """
    try:
        keymap = conn.query_keymap()
    except Exception:
        return False
    if not keymap or len(keymap) < 32:
        return False
    for alternatives in EMERGENCY_STOP_KEYSYMS:
        down = False
        for keysym in alternatives:
            try:
                pairs = conn.keysym_to_keycodes(keysym)
            except Exception:
                pairs = []
            for pair in pairs or []:
                code = int(pair[0]) if isinstance(pair, (tuple, list)) \
                    else int(pair)
                if 0 <= code < 256 and \
                        (int(keymap[code // 8]) >> (code % 8)) & 1:
                    down = True
                    break
            if down:
                break
        if not down:
            return False
    return True


def damage_tiles(rects: Sequence[Dict[str, int]], width: int, height: int,
                 tile: int = 160) -> List[Dict[str, int]]:
    """Map exact damage rectangles to the tile grid they touch."""
    seen = set()
    out = []
    for rect in rects:
        x0 = max(0, int(rect.get("x", 0)))
        y0 = max(0, int(rect.get("y", 0)))
        x1 = min(width, x0 + max(0, int(rect.get("width", 0))))
        y1 = min(height, y0 + max(0, int(rect.get("height", 0))))
        if x1 <= x0 or y1 <= y0:
            continue
        for ty in range(y0 // tile * tile, y1, tile):
            for tx in range(x0 // tile * tile, x1, tile):
                key = (tx, ty)
                if key in seen:
                    continue
                seen.add(key)
                out.append({"x": tx, "y": ty,
                            "width": min(tile, width - tx),
                            "height": min(tile, height - ty)})
    out.sort(key=lambda item: (item["y"], item["x"]))
    return out


class _ShmSegmentInfo(ctypes.Structure):
    _fields_ = [("shmseg", ctypes.c_ulong), ("shmid", ctypes.c_int),
                ("shmaddr", ctypes.c_void_p), ("read_only", ctypes.c_int)]


class _XImage(ctypes.Structure):
    _fields_ = [("width", ctypes.c_int), ("height", ctypes.c_int),
                ("xoffset", ctypes.c_int), ("format", ctypes.c_int),
                ("data", ctypes.c_void_p), ("byte_order", ctypes.c_int),
                ("bitmap_unit", ctypes.c_int),
                ("bitmap_bit_order", ctypes.c_int),
                ("bitmap_pad", ctypes.c_int), ("depth", ctypes.c_int),
                ("bytes_per_line", ctypes.c_int),
                ("bits_per_pixel", ctypes.c_int),
                ("red_mask", ctypes.c_ulong),
                ("green_mask", ctypes.c_ulong),
                ("blue_mask", ctypes.c_ulong),
                ("obdata", ctypes.c_void_p)]


class NativeCapture:
    """MIT SHM capture plus XDamage regions on a native X connection.

    A dedicated libX11 connection owns capture so pixel traffic never
    queues behind input or window calls. Shared segments are cached
    per region size, so full frames and adaptive crops both reuse
    their segment. Damage uses ReportNonEmpty with XDamageSubtract
    into an XFixes region, which returns the exact accumulated
    rectangles since the last drain.
    """

    def __init__(self, display_name: str,
                 xauthority: str = "") -> None:
        self.display_name = display_name
        self.xauthority = xauthority or ""
        self.shm_ok = False
        self.damage_ok = False
        self.shm_reason = ""
        self.damage_reason = ""
        self.damage_event_base = -1
        self._segments: Dict[Tuple[int, int], Dict[str, Any]] = {}
        self._damage_id = 0
        self._damage_primed = False
        self.lock = threading.RLock()
        self._load_libraries()
        self._open()

    def _load_libraries(self) -> None:
        try:
            self.x11 = ctypes.CDLL("libX11.so.6")
            self.xext = ctypes.CDLL("libXext.so.6")
            self.libc = ctypes.CDLL("libc.so.6", use_errno=True)
        except OSError as exc:
            raise RuntimeError("native X libraries unavailable: %s" % exc)
        try:
            self.xdamage = ctypes.CDLL("libXdamage.so.1")
            self.xfixes = ctypes.CDLL("libXfixes.so.3")
        except OSError as exc:
            self.xdamage = None
            self.xfixes = None
            self.damage_reason = "libXdamage or libXfixes unavailable: %s" % exc
        # Pointer returning calls must declare restype or ctypes
        # truncates addresses to 32 bits and the process crashes.
        self.x11.XOpenDisplay.restype = ctypes.c_void_p
        self.x11.XDefaultVisual.restype = ctypes.c_void_p
        self.libc.shmat.restype = ctypes.c_void_p
        self.xext.XShmCreateImage.restype = ctypes.POINTER(_XImage)
        if self.xdamage is not None:
            self.xdamage.XDamageCreate.restype = ctypes.c_ulong
            self.xfixes.XFixesCreateRegion.restype = ctypes.c_ulong
            self.xfixes.XFixesFetchRegion.restype = ctypes.c_void_p

    def _open(self) -> None:
        with _auth_env(self.xauthority):
            self.display = self.x11.XOpenDisplay(
                self.display_name.encode("utf-8"))
        if not self.display:
            raise RuntimeError(
                "native capture could not open display %s" % self.display_name)
        disp = ctypes.c_void_p(self.display)
        self.screen = self.x11.XDefaultScreen(disp)
        self.root = self.x11.XRootWindow(disp, self.screen)
        self.visual = self.x11.XDefaultVisual(disp, self.screen)
        self.depth = self.x11.XDefaultDepth(disp, self.screen)
        if self.xext.XShmQueryExtension(disp):
            major = ctypes.c_int()
            minor = ctypes.c_int()
            shared_pixmaps = ctypes.c_int()
            self.xext.XShmQueryVersion(
                disp, ctypes.byref(major), ctypes.byref(minor),
                ctypes.byref(shared_pixmaps))
            self.shm_version = "%d.%d" % (major.value, minor.value)
            self.shm_ok = True
        else:
            self.shm_version = ""
            self.shm_reason = "MIT-SHM extension missing on this X server"
        if self.xdamage is not None:
            event_base = ctypes.c_int()
            error_base = ctypes.c_int()
            if self.xdamage.XDamageQueryExtension(
                    disp, ctypes.byref(event_base), ctypes.byref(error_base)):
                self.damage_event_base = event_base.value
                major = ctypes.c_int(1)
                minor = ctypes.c_int(1)
                self.xdamage.XDamageQueryVersion(
                    disp, ctypes.byref(major), ctypes.byref(minor))
                self.damage_version = "%d.%d" % (major.value, minor.value)
                # Level 3 is XDamageReportNonEmpty.
                self._damage_id = self.xdamage.XDamageCreate(
                    disp, ctypes.c_ulong(self.root), 3)
                if self._damage_id:
                    self.damage_ok = True
                    self.x11.XSync(disp, 0)
                    # First drain reports the whole screen. Prime it
                    # away so later drains are exact change only.
                    self._subtract_region()
                    self._damage_primed = True
                else:
                    self.damage_reason = "XDamageCreate returned no damage object"
            else:
                self.damage_reason = "DAMAGE extension missing on this X server"
        if not self.shm_ok and not self.damage_ok:
            reason = self.shm_reason or self.damage_reason
            self.close()
            raise RuntimeError(reason or "native capture unavailable")

    # shared memory segments -----------------------------------------
    def _segment(self, width: int, height: int) -> Dict[str, Any]:
        key = (width, height)
        cached = self._segments.get(key)
        if cached is not None:
            return cached
        if len(self._segments) >= 4:
            oldest = next(iter(self._segments))
            self._free_segment(self._segments.pop(oldest))
        size = width * height * 4
        # IPC_PRIVATE 0, IPC_CREAT 0o1000, owner only 0o600.
        shmid = self.libc.shmget(0, size, 0o1000 | 0o600)
        if shmid < 0:
            raise RuntimeError("shmget failed errno %d" % ctypes.get_errno())
        addr = self.libc.shmat(shmid, None, 0)
        if not addr or addr == ctypes.c_void_p(-1).value:
            err = ctypes.get_errno()
            self.libc.shmctl(shmid, 0, None)
            raise RuntimeError("shmat failed errno %d" % err)
        info = _ShmSegmentInfo(0, shmid, addr, 0)
        disp = ctypes.c_void_p(self.display)
        if not self.xext.XShmAttach(disp, ctypes.byref(info)):
            self.libc.shmdt(ctypes.c_void_p(addr))
            self.libc.shmctl(shmid, 0, None)
            raise RuntimeError(
                "XShmAttach refused, server cannot use this shared segment")
        self.x11.XSync(disp, 0)
        # Mark for removal now. The segment lives until server and
        # client both detach, and never leaks if the process dies.
        self.libc.shmctl(shmid, 0, None)
        # Format 2 is ZPixmap.
        image = self.xext.XShmCreateImage(
            disp, ctypes.c_void_p(self.visual), self.depth, 2,
            ctypes.c_void_p(addr), ctypes.byref(info), width, height)
        if not image:
            self.xext.XShmDetach(disp, ctypes.byref(info))
            self.libc.shmdt(ctypes.c_void_p(addr))
            raise RuntimeError("XShmCreateImage returned no image")
        segment = {"info": info, "addr": addr, "image": image,
                   "bytes_per_line": int(image.contents.bytes_per_line),
                   "bits_per_pixel": int(image.contents.bits_per_pixel)}
        self._segments[key] = segment
        return segment

    def _free_segment(self, segment: Dict[str, Any]) -> None:
        disp = ctypes.c_void_p(self.display)
        try:
            self.xext.XShmDetach(disp, ctypes.byref(segment["info"]))
            self.x11.XSync(disp, 0)
        except Exception:
            pass
        try:
            self.libc.shmdt(ctypes.c_void_p(segment["addr"]))
        except Exception:
            pass

    def capture_bgra(self, left: int, top: int, width: int,
                     height: int) -> bytes:
        """One region straight from shared memory in native BGRA order.

        The live stream consumes BGRA directly and swaps channels
        once inside resize and encode, so no full frame swap pass
        sits between capture and sight. That pass was the lag.
        """
        if not self.shm_ok:
            raise RuntimeError(self.shm_reason or "MIT-SHM unavailable")
        with self.lock:
            segment = self._segment(width, height)
            disp = ctypes.c_void_p(self.display)
            ok = self.xext.XShmGetImage(
                disp, ctypes.c_ulong(self.root), segment["image"],
                int(left), int(top), 0xFFFFFFFF)
            if not ok:
                raise RuntimeError(
                    "XShmGetImage failed for region %d,%d %dx%d"
                    % (left, top, width, height))
            stride = segment["bytes_per_line"]
            addr = segment["addr"]
            if stride == width * 4:
                return ctypes.string_at(addr, width * height * 4)
            return b"".join(
                ctypes.string_at(addr + row * stride, width * 4)
                for row in range(height))

    def capture_rgba(self, left: int, top: int, width: int,
                     height: int) -> bytes:
        """One region from shared memory swapped to RGBA for callers
        whose contract is RGBA, like pixel checks and template match."""
        raw = self.capture_bgra(left, top, width, height)
        from PIL import Image
        return Image.frombytes("RGBA", (width, height), raw,
                               "raw", "BGRA").tobytes()

    # damage regions ---------------------------------------------------
    def _subtract_region(self) -> List[Dict[str, int]]:
        disp = ctypes.c_void_p(self.display)
        region = self.xfixes.XFixesCreateRegion(disp, None, 0)
        self.xdamage.XDamageSubtract(
            disp, ctypes.c_ulong(self._damage_id), ctypes.c_ulong(0),
            ctypes.c_ulong(region))
        self.x11.XSync(disp, 0)
        count = ctypes.c_int()
        bounds = ctypes.create_string_buffer(8)
        rects_ptr = self.xfixes.XFixesFetchRegion(
            disp, ctypes.c_ulong(region), ctypes.byref(count), bounds)
        rects = []
        if rects_ptr:
            for index in range(count.value):
                x, y, w, h = ctypes.cast(
                    rects_ptr + index * 8,
                    ctypes.POINTER(ctypes.c_short * 4)).contents
                if w > 0 and h > 0:
                    rects.append({"x": int(x), "y": int(y),
                                  "width": int(w), "height": int(h)})
            self.x11.XFree(ctypes.c_void_p(rects_ptr))
        self.xfixes.XFixesDestroyRegion(disp, ctypes.c_ulong(region))
        return rects

    def drain_damage(self) -> List[Dict[str, int]]:
        """Exact changed rectangles since the last drain."""
        if not self.damage_ok:
            raise RuntimeError(self.damage_reason or "DAMAGE unavailable")
        with self.lock:
            disp = ctypes.c_void_p(self.display)
            # Consume notify events so the queue never grows. The
            # subtracted region is the authoritative rectangle list.
            buffer = ctypes.create_string_buffer(192)
            while self.x11.XPending(disp):
                self.x11.XNextEvent(disp, buffer)
            return self._subtract_region()

    def close(self) -> None:
        with self.lock:
            for segment in list(self._segments.values()):
                self._free_segment(segment)
            self._segments.clear()
            if getattr(self, "display", None):
                disp = ctypes.c_void_p(self.display)
                if self._damage_id and self.xdamage is not None:
                    try:
                        self.xdamage.XDamageDestroy(
                            disp, ctypes.c_ulong(self._damage_id))
                    except Exception:
                        pass
                    self._damage_id = 0
                try:
                    self.x11.XCloseDisplay(disp)
                except Exception:
                    pass
                self.display = None

    def state(self) -> Dict[str, Any]:
        return {
            "shm": self.shm_ok,
            "shm_version": getattr(self, "shm_version", ""),
            "shm_reason": self.shm_reason,
            "damage": self.damage_ok,
            "damage_version": getattr(self, "damage_version", ""),
            "damage_reason": self.damage_reason,
            "cached_segments": len(self._segments),
        }


class X11Backend:
    """Native X11 desktop backend. Duck typed with the bridge Backend."""

    name = "x11_native"

    def __init__(self, display_name: str = "",
                 xauthority: str = "") -> None:
        self.xauthority = xauthority or ""
        session = detect_session()
        if session["wayland"] and not display_name:
            raise WaylandRefusal(
                "Wayland session detected. X11 native input does not "
                "control a Wayland desktop. A separate Wayland backend "
                "is required. Nothing was simulated.")
        self.session = session
        self.display_name = display_name or session["x11_display"]
        if not self.display_name:
            raise RuntimeError(
                "No X11 display. DISPLAY is not set. Nothing was simulated.")
        self.action_speed = "balanced"
        self.mouse_speed = 1.0
        self.typing_speed = 1.0
        self.voice_muted = False
        self.lock = threading.RLock()
        self.reconnects = 0
        self._clipboard_text: Optional[str] = None
        self._clipboard_thread: Optional[threading.Thread] = None
        self._tile_hashes: Dict[str, str] = {}
        self._native: Optional[NativeCapture] = None
        self._native_reason = ""
        self._native_tried = False
        self.capture_sequence = 0
        self.capture_method = "Xlib get_image"
        self.last_capture_ms = 0.0
        self.last_captured_monotonic = 0.0
        self.last_captured_epoch = 0.0
        self._keycode_cache: Dict[int, int] = {}
        self._connect()

    # connection and recovery ---------------------------------------
    def _connect(self) -> None:
        from Xlib import display as xdisplay
        with _auth_env(self.xauthority):
            self.conn = xdisplay.Display(self.display_name)
        self.root = self.conn.screen().root
        exts = []
        try:
            exts = self.conn.list_extensions()
        except Exception:
            pass
        self.extensions = {
            "xtest": "XTEST" in exts,
            "mit_shm": "MIT-SHM" in exts,
            "damage": "DAMAGE" in exts,
            "randr": "RANDR" in exts,
            "xinput": "XInputExtension" in exts,
        }
        if not self.extensions["xtest"]:
            raise RuntimeError("XTEST extension missing on this X server")

    def _recover(self) -> None:
        """Reconnect after display or session change, then recheck size."""
        if self._native is not None:
            try:
                self._native.close()
            except Exception:
                pass
            self._native = None
            self._native_tried = False
            self._native_reason = ""
        try:
            self.conn.close()
        except Exception:
            pass
        self._connect()
        self.reconnects += 1

    def _native_capture(self) -> Optional[NativeCapture]:
        if self._native is not None:
            return self._native
        if self._native_tried:
            return None
        self._native_tried = True
        try:
            self._native = NativeCapture(self.display_name,
                                         self.xauthority)
        except Exception as exc:
            self._native_reason = str(exc)
            self._native = None
        return self._native

    def _guarded(self, fn):
        # One Xlib connection, many threads: capture producer,
        # executor and verifier run concurrently by design. Every
        # connection use serialises on this reentrant lock, or
        # concurrent requests corrupt each other and hang.
        with self.lock:
            try:
                return fn()
            except Exception:
                self._recover()
                return fn()

    def configure(self, settings: Dict[str, Any]) -> Dict[str, Any]:
        speed = str(settings.get("action_speed", self.action_speed)).lower()
        if speed not in ("deliberate", "balanced", "fast", "fastest"):
            raise ValueError("action speed invalid")
        self.action_speed = speed
        self.mouse_speed = float(settings.get("mouse_speed", self.mouse_speed))
        self.typing_speed = float(settings.get("typing_speed", self.typing_speed))
        return {"action_speed": self.action_speed,
                "mouse_speed": self.mouse_speed,
                "typing_speed": self.typing_speed}

    def speed_factor(self) -> float:
        return {"deliberate": 0.55, "balanced": 1.0,
                "fast": 1.8, "fastest": 3.6}[self.action_speed]

    # screen and capture --------------------------------------------
    def screen_info(self):
        from phoenixvision import ScreenInfo
        geom = self._guarded(lambda: self.root.get_geometry())
        return ScreenInfo(0, 0, int(geom.width), int(geom.height))

    def screenshot_region_rgba(self, left, top, width, height):
        from phoenixvision import ScreenInfo
        started = time.perf_counter()
        native = self._native_capture()
        if native is not None and native.shm_ok:
            try:
                rgba = native.capture_rgba(left, top, width, height)
                self.capture_method = "MIT SHM XShmGetImage"
                self._stamp_capture(started)
                return ScreenInfo(left, top, width, height), rgba
            except Exception as exc:
                # Exact reason kept, fallback below is the honest path.
                self._native_reason = str(exc)
                native.shm_ok = False
                native.shm_reason = str(exc)
        from Xlib import X as xconst
        def grab():
            raw = self.root.get_image(left, top, width, height,
                                      xconst.ZPixmap, 0xFFFFFFFF)
            from PIL import Image
            data = raw.data
            if isinstance(data, str):
                data = data.encode("latin1")
            rgba = Image.frombytes("RGBA", (width, height), data,
                                   "raw", "BGRA").tobytes()
            return ScreenInfo(left, top, width, height), rgba
        result = self._guarded(grab)
        self.capture_method = "Xlib get_image fallback"
        self._stamp_capture(started)
        return result

    def _stamp_capture(self, started: float) -> None:
        self.capture_sequence += 1
        self.last_capture_ms = round((time.perf_counter() - started) * 1000, 3)
        self.last_captured_monotonic = time.monotonic()
        self.last_captured_epoch = time.time()

    def screenshot_rgba(self):
        info = self.screen_info()
        return self.screenshot_region_rgba(0, 0, info.width, info.height)

    def damage_regions(self) -> Optional[List[Dict[str, int]]]:
        """Exact XDamage rectangles, or None when DAMAGE is unavailable.

        Damage is a single consumer stream. Whichever live path drains
        it owns the change list for that cycle, so context stream and
        tile delta never double count the same change.
        """
        native = self._native_capture()
        if native is None or not native.damage_ok:
            return None
        try:
            return native.drain_damage()
        except Exception as exc:
            native.damage_ok = False
            native.damage_reason = str(exc)
            self._native_reason = str(exc)
            return None

    def capture_frame(self, tile: int = 160) -> Dict[str, Any]:
        """One live stream frame with damage, timing and sequence.

        This is the video path, not a screenshot turn. Damage drains
        first so the rectangles describe what changed up to this
        frame, then shared memory capture reads current pixels.
        """
        info = self.screen_info()
        # Drain, capture, drain again and union. Changes landing
        # between the first drain and the capture are reported by
        # the second drain; recapture so pixels and damage describe
        # the same desktop state. Bounded rounds, and the stream
        # shadow verification forces a full resync if any race
        # still slips through, so correctness never rests on this
        # loop alone.
        rects = self.damage_regions()
        pixels = b""
        pixel_format = "RGBA"
        started = time.perf_counter()
        for _round in range(3):
            started = time.perf_counter()
            native = self._native_capture()
            if native is not None and native.shm_ok:
                try:
                    pixels = native.capture_bgra(0, 0, info.width, info.height)
                    self.capture_method = "MIT SHM XShmGetImage"
                    self._stamp_capture(started)
                    pixel_format = "BGRA"
                except Exception as exc:
                    self._native_reason = str(exc)
                    native.shm_ok = False
                    native.shm_reason = str(exc)
                    _, pixels = self.screenshot_region_rgba(
                        0, 0, info.width, info.height)
                    pixel_format = "RGBA"
            else:
                _, pixels = self.screenshot_region_rgba(
                    0, 0, info.width, info.height)
                pixel_format = "RGBA"
            if rects is None:
                break
            more = self.damage_regions()
            if more is None:
                rects = None
                break
            if not more:
                break
            rects = list(rects) + list(more)
        return {
            "info": info,
            "pixels": pixels,
            "pixel_format": pixel_format,
            "sequence": self.capture_sequence,
            "captured_monotonic": self.last_captured_monotonic,
            "captured_epoch": self.last_captured_epoch,
            "frame_age_ms": round(
                (time.monotonic() - self.last_captured_monotonic) * 1000, 3),
            "capture_ms": self.last_capture_ms,
            "capture_method": self.capture_method,
            "damage_regions": rects,
            "changed_tiles": (damage_tiles(rects, info.width, info.height, tile)
                              if rects is not None else None),
            "bytes": len(pixels),
        }

    def changed_tiles(self, tile: int = 160) -> Dict[str, Any]:
        """Changed tiles from XDamage regions, signature fallback only.

        The mechanism field names the path that actually ran. When
        DAMAGE is unavailable the exact reason rides along.
        """
        info = self.screen_info()
        started = time.perf_counter()
        rects = self.damage_regions()
        if rects is not None:
            changed = damage_tiles(rects, info.width, info.height, tile)
            return {"changed": changed, "count": len(changed),
                    "damage_regions": rects,
                    "damage_extension": True,
                    "mechanism": "XDamage regions",
                    "elapsed_ms": round(
                        (time.perf_counter() - started) * 1000, 2)}
        changed = []
        for ty in range(0, info.height, tile):
            for tx in range(0, info.width, tile):
                w = min(tile, info.width - tx)
                h = min(tile, info.height - ty)
                _, rgba = self.screenshot_region_rgba(tx, ty, w, h)
                digest = hashlib.sha256(rgba[::64]).hexdigest()[:16]
                key = "%d,%d" % (tx, ty)
                if self._tile_hashes.get(key) != digest:
                    changed.append({"x": tx, "y": ty, "width": w, "height": h})
                    self._tile_hashes[key] = digest
        native = self._native
        reason = (native.damage_reason if native is not None else
                  self._native_reason)
        return {"changed": changed, "count": len(changed),
                "damage_regions": None,
                "damage_extension": self.extensions.get("damage", False),
                "mechanism": "tile signatures fallback",
                "fallback_reason": reason or "DAMAGE unavailable",
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 2)}

    def pixel_color(self, x, y):
        _, rgba = self.screenshot_region_rgba(x, y, 1, 1)
        return int(rgba[0]), int(rgba[1]), int(rgba[2])

    # XTest native input --------------------------------------------
    def _fake(self, event_type: int, detail: int = 0,
              x: int = 0, y: int = 0, sync: bool = False) -> None:
        # Flush, never sync per event. A sync round trip per key or
        # mouse step was the input lag. Events pipeline back to back
        # and callers sync once at the end of an action when the
        # result must be visible before verification reads the screen.
        from Xlib.ext import xtest
        with self.lock:
            xtest.fake_input(self.conn, event_type, detail, x=x, y=y)
            if sync:
                self.conn.sync()
            else:
                self.conn.flush()

    def cursor(self) -> Tuple[int, int]:
        pointer = self._guarded(lambda: self.root.query_pointer())
        return int(pointer.root_x), int(pointer.root_y)

    def move(self, x: int, y: int) -> None:
        from Xlib import X as xconst
        with self.lock:
            self._guarded(lambda: self._fake(xconst.MotionNotify, 0, int(x), int(y)))

    def move_path(self, x: int, y: int, steps: int = 0,
                  duration: float = 0,
                  curve: float = 0.18) -> List[Tuple[int, int]]:
        import math
        sx, sy = self.cursor()
        distance = math.hypot(x - sx, y - sy)
        if distance < 2:
            self.move(x, y)
            return [(int(x), int(y))]
        pps = 1450 * self.mouse_speed * self.speed_factor()
        if duration <= 0:
            duration = max(0.0, distance / max(1.0, pps))
        count = steps if steps and steps > 0 else max(
            2, min(28, int(distance / 60) + 2))
        if self.action_speed == "fastest":
            count = min(count, 10)
        started = time.perf_counter()
        path: List[Tuple[int, int]] = []
        for i in range(1, count + 1):
            t = i / count
            ease = t * t * (3 - 2 * t)
            bend = math.sin(t * math.pi) * curve * min(60.0, distance * 0.08)
            nx = sx + (x - sx) * ease
            ny = sy + (y - sy) * ease + bend * 0.3
            if i == count:
                nx, ny = float(x), float(y)
            self.move(int(nx), int(ny))
            path.append((int(nx), int(ny)))
            if duration > 0 and i < count:
                target = started + duration * t
                wait = target - time.perf_counter()
                if wait > 0:
                    time.sleep(wait)
        self.move(int(x), int(y))
        return path

    def click(self, x: int, y: int, button: str, count: int) -> None:
        from Xlib import X as xconst
        code = {"left": 1, "middle": 2, "right": 3}[button]
        self.move_path(x, y)
        settle = {"deliberate": 0.05, "balanced": 0.03,
                  "fast": 0.01, "fastest": 0.002}[self.action_speed]
        time.sleep(settle)
        with self.lock:
            hold = {"deliberate": 0.06, "balanced": 0.04,
                    "fast": 0.02, "fastest": 0.012}[self.action_speed]
            for _ in range(max(1, count)):
                self._fake(xconst.ButtonPress, code, int(x), int(y))
                time.sleep(hold)
                self._fake(xconst.ButtonRelease, code, int(x), int(y))

    def mouse_down(self, button: str) -> None:
        from Xlib import X as xconst
        code = {"left": 1, "middle": 2, "right": 3}[button]
        x, y = self.cursor()
        self._fake(xconst.ButtonPress, code, x, y)

    def mouse_up(self, button: str) -> None:
        from Xlib import X as xconst
        code = {"left": 1, "middle": 2, "right": 3}[button]
        x, y = self.cursor()
        self._fake(xconst.ButtonRelease, code, x, y)

    def drag(self, start_x, start_y, end_x, end_y, button, steps) -> None:
        self.move_path(start_x, start_y)
        time.sleep(0.03 / self.speed_factor())
        self.mouse_down(button)
        try:
            time.sleep(0.02 / self.speed_factor())
            self.move_path(end_x, end_y, steps=steps or 16)
            time.sleep(0.02 / self.speed_factor())
        finally:
            self.mouse_up(button)

    def scroll(self, x, y, delta_x, delta_y) -> None:
        from Xlib import X as xconst
        self.move_path(x, y)
        with self.lock:
            # X11 wheel is buttons 4 up, 5 down, 6 left, 7 right.
            for _ in range(abs(int(delta_y))):
                code = 5 if delta_y < 0 else 4
                self._fake(xconst.ButtonPress, code, int(x), int(y))
                self._fake(xconst.ButtonRelease, code, int(x), int(y))
            for _ in range(abs(int(delta_x))):
                code = 7 if delta_x > 0 else 6
                self._fake(xconst.ButtonPress, code, int(x), int(y))
                self._fake(xconst.ButtonRelease, code, int(x), int(y))

    def _keycode(self, keysym: int) -> int:
        cached = self._keycode_cache.get(keysym)
        if cached:
            return cached
        code = self.conn.keysym_to_keycode(keysym)
        if not code:
            raise RuntimeError("no keycode for keysym %r" % keysym)
        self._keycode_cache[keysym] = code
        return code

    def _char_key(self, char: str) -> Optional[Tuple[int, bool]]:
        """Cached keycode and shift need per character, None if unmapped."""
        cache = getattr(self, "_char_key_cache", None)
        if cache is None:
            cache = self._char_key_cache = {}
        if char in cache:
            return cache[char]
        keysym = ord(char)
        code = self.conn.keysym_to_keycode(keysym)
        if not code:
            cache[char] = None
            return None
        need_shift = self.conn.keycode_to_keysym(code, 0) != keysym
        cache[char] = (code, need_shift)
        return cache[char]

    def _press_keysym(self, keysym: int) -> None:
        from Xlib import X as xconst
        code = self._keycode(keysym)
        self._fake(xconst.KeyPress, code)
        self._fake(xconst.KeyRelease, code)

    def type_text(self, text: str) -> None:
        """Phoenix own keyboard. Fastest is back to back XTest events."""
        from Xlib import X as xconst
        interval = 0.0 if self.action_speed in ("fast", "fastest") else \
            0.02 / max(0.2, self.typing_speed) / self.speed_factor()
        shift_code = self._keycode(KEYSYMS["shift"])
        with self.lock:
            for char in text:
                if char == "\n":
                    self._press_keysym(KEYSYMS["enter"])
                elif char == "\t":
                    self._press_keysym(KEYSYMS["tab"])
                else:
                    mapped = self._char_key(char)
                    if mapped is None:
                        # Fall back through clipboard paste for glyphs
                        # with no keycode on this layout. Still Phoenix
                        # tools, never the user keyboard.
                        self.clipboard_set(char)
                        self.press_key("ctrl+v")
                        continue
                    code, need_shift = mapped
                    if need_shift:
                        self._fake(xconst.KeyPress, shift_code)
                    self._fake(xconst.KeyPress, code)
                    self._fake(xconst.KeyRelease, code)
                    if need_shift:
                        self._fake(xconst.KeyRelease, shift_code)
                if interval:
                    time.sleep(interval)
            self.conn.sync()

    def press_key(self, keys: str) -> None:
        from Xlib import X as xconst
        parts = [p.strip().lower() for p in keys.replace("+", " ").split() if p.strip()]
        codes = []
        for part in parts:
            keysym = KEYSYMS.get(part, ord(part[0]) if len(part) == 1 else 0)
            if not keysym:
                raise ValueError("unsupported key: " + part)
            codes.append(self._keycode(keysym))
        with self.lock:
            for code in codes:
                self._fake(xconst.KeyPress, code)
            for code in reversed(codes):
                self._fake(xconst.KeyRelease, code)
            self.conn.sync()

    def key(self, keys: Sequence[str]) -> None:
        self.press_key("+".join(keys))

    def key_down(self, key: str) -> None:
        from Xlib import X as xconst
        keysym = KEYSYMS.get(key.lower(), ord(key[0]))
        self._fake(xconst.KeyPress, self._keycode(keysym))

    def key_up(self, key: str) -> None:
        from Xlib import X as xconst
        keysym = KEYSYMS.get(key.lower(), ord(key[0]))
        self._fake(xconst.KeyRelease, self._keycode(keysym))

    # windows and focus ---------------------------------------------
    def _atom(self, name: str) -> int:
        return self.conn.intern_atom(name)

    def _window_title(self, win) -> str:
        for atom_name in ("_NET_WM_NAME", "WM_NAME"):
            try:
                prop = win.get_full_property(self._atom(atom_name), 0)
                if prop and prop.value:
                    raw = prop.value
                    if isinstance(raw, bytes):
                        return raw.decode("utf-8", "replace")
                    return str(raw)
            except Exception:
                continue
        return ""

    def _windows_locked(self) -> List[Dict[str, Any]]:
        out = []
        try:
            prop = self.root.get_full_property(
                self._atom("_NET_CLIENT_LIST"), 0)
            ids = list(prop.value) if prop and prop.value else []
        except Exception:
            ids = []
        if not ids:
            try:
                tree = self.root.query_tree()
                ids = [c.id for c in tree.children]
            except Exception:
                ids = []
        for wid in ids:
            try:
                win = self.conn.create_resource_object("window", int(wid))
                geom = win.get_geometry()
                title = self._window_title(win)
                if geom.width <= 1 or geom.height <= 1:
                    continue
                out.append({"id": int(wid), "title": title,
                            "x": int(geom.x), "y": int(geom.y),
                            "width": int(geom.width), "height": int(geom.height)})
            except Exception:
                continue
        return out

    def _active_window_locked(self) -> Dict[str, Any]:
        try:
            prop = self.root.get_full_property(
                self._atom("_NET_ACTIVE_WINDOW"), 0)
            if prop and prop.value:
                wid = int(prop.value[0])
                win = self.conn.create_resource_object("window", wid)
                return {"id": wid, "title": self._window_title(win)}
        except Exception:
            pass
        try:
            focus = self.conn.get_input_focus().focus
            return {"id": int(focus.id), "title": self._window_title(focus)}
        except Exception:
            return {"id": 0, "title": ""}

    def _focus_window_locked(self, title: str) -> Dict[str, Any]:
        needle = title.lower()
        # Stacking order: later windows sit on top. Focus the topmost
        # match, wrapper windows with the same title sit below clients.
        for win_info in reversed(self.windows()):
            if needle in win_info["title"].lower():
                win = self.conn.create_resource_object("window", win_info["id"])
                from Xlib import X as xconst, protocol as xproto
                win.set_input_focus(xconst.RevertToParent, xconst.CurrentTime)
                # EWMH activation request for window managers incl XFCE xfwm4.
                event = xproto.event.ClientMessage(
                    window=win, client_type=self._atom("_NET_ACTIVE_WINDOW"),
                    data=(32, [1, xconst.CurrentTime, 0, 0, 0]))
                self.root.send_event(
                    event, event_mask=xconst.SubstructureRedirectMask |
                    xconst.SubstructureNotifyMask)
                self.conn.sync()
                return {"ok": True, "focused": win_info}
        raise RuntimeError("window not found: " + title)

    def windows(self) -> List[Dict[str, Any]]:
        with self.lock:
            return self._windows_locked()

    def active_window(self) -> Dict[str, Any]:
        with self.lock:
            return self._active_window_locked()

    def focus_window(self, title: str) -> Dict[str, Any]:
        with self.lock:
            return self._focus_window_locked(title)

    def elements(self) -> List[Dict[str, Any]]:
        # X11 has no universal element tree. Windows are the honest unit.
        return [{"name": w["title"], "control_type": "window",
                 "x": w["x"], "y": w["y"], "width": w["width"],
                 "height": w["height"]} for w in self.windows() if w["title"]]

    # clipboard X selections -----------------------------------------
    def clipboard_set(self, text: str) -> None:
        from Xlib import display as xdisplay, X as xconst, protocol as xproto
        with _auth_env(self.xauthority):
            conn = xdisplay.Display(self.display_name)
        root = conn.screen().root
        win = root.create_window(0, 0, 1, 1, 0, xconst.CopyFromParent)
        clipboard = conn.intern_atom("CLIPBOARD")
        utf8 = conn.intern_atom("UTF8_STRING")
        targets = conn.intern_atom("TARGETS")
        data = text.encode("utf-8")
        win.set_selection_owner(clipboard, xconst.CurrentTime)
        conn.sync()
        self._clipboard_text = text
        old = getattr(self, "_clipboard_conn", None)
        if old is not None:
            try:
                old.close()
            except Exception:
                pass
        self._clipboard_conn = conn

        def serve() -> None:
            while True:
                try:
                    event = conn.next_event()
                except Exception:
                    return
                if event.type == xconst.SelectionClear:
                    return
                if event.type != xconst.SelectionRequest:
                    continue
                if event.target == targets:
                    event.requestor.change_property(
                        event.property, xconst.ATOM, 32,
                        [targets, utf8, 31])
                elif event.target in (utf8, 31):
                    event.requestor.change_property(
                        event.property, event.target, 8, data)
                else:
                    continue
                notify = xproto.event.SelectionNotify(
                    time=event.time, requestor=event.requestor,
                    selection=event.selection, target=event.target,
                    property=event.property)
                event.requestor.send_event(notify)
                conn.sync()

        self._clipboard_thread = threading.Thread(
            target=serve, daemon=True, name="phoenix-x11-clipboard")
        self._clipboard_thread.start()

    def clipboard_get(self) -> str:
        from Xlib import display as xdisplay, X as xconst
        with _auth_env(self.xauthority):
            conn = xdisplay.Display(self.display_name)
        root = conn.screen().root
        win = root.create_window(0, 0, 1, 1, 0, xconst.CopyFromParent)
        clipboard = conn.intern_atom("CLIPBOARD")
        utf8 = conn.intern_atom("UTF8_STRING")
        prop = conn.intern_atom("PHOENIX_CLIPBOARD")
        win.convert_selection(clipboard, utf8, prop, xconst.CurrentTime)
        conn.sync()
        deadline = time.time() + 2
        result = None
        while time.time() < deadline:
            if not conn.pending_events():
                time.sleep(0.01)
                continue
            event = conn.next_event()
            if event.type == xconst.SelectionNotify:
                if event.property != xconst.NONE:
                    value = win.get_full_property(prop, utf8)
                    if value is not None:
                        raw = value.value
                        result = raw if isinstance(raw, str) else \
                            bytes(raw).decode("utf-8", "replace")
                break
        conn.close()
        if result is not None:
            return result
        if self._clipboard_text is not None:
            return self._clipboard_text
        raise RuntimeError("clipboard selection empty or owner refused")

    # misc bridge surface ---------------------------------------------
    def launch_app(self, target: str) -> Dict[str, Any]:
        import subprocess
        proc = subprocess.Popen([target], stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                                env={**os.environ, "DISPLAY": self.display_name})
        return {"ok": True, "target": target, "pid": proc.pid}

    def monitors(self) -> List[Dict[str, Any]]:
        info = self.screen_info()
        return [{"x": 0, "y": 0, "width": info.width, "height": info.height,
                 "primary": True, "randr": self.extensions.get("randr", False)}]

    def release_all(self) -> None:
        for key in ("ctrl", "alt", "shift", "super"):
            try:
                self.key_up(key)
            except Exception:
                pass
        for button in ("left", "middle", "right"):
            try:
                self.mouse_up(button)
            except Exception:
                pass

    def emergency_stop_pressed(self) -> bool:
        # Serialise on the connection lock like every other X call.
        # The monitor loop polls this while armed and disarms on the
        # chord, so Linux gets the same safety stop as Windows.
        with self.lock:
            return emergency_chord_pressed(self.conn)

    def close(self) -> None:
        if self._native is not None:
            try:
                self._native.close()
            except Exception:
                pass
            self._native = None
        try:
            self.conn.close()
        except Exception:
            pass

    def platform_state(self) -> Dict[str, Any]:
        native = self._native_capture()
        if native is not None and native.shm_ok and native.damage_ok:
            capture_path = "MIT SHM XShmGetImage with XDamage regions"
        elif native is not None and native.shm_ok:
            capture_path = ("MIT SHM XShmGetImage, tile signature fallback "
                            "for change: " + (native.damage_reason or
                                              "DAMAGE unavailable"))
        elif native is not None and native.damage_ok:
            capture_path = ("Xlib get_image fallback for pixels: "
                            + (native.shm_reason or "MIT-SHM unavailable")
                            + ", XDamage regions for change")
        else:
            capture_path = ("Xlib get_image with tile signatures fallback: "
                            + (self._native_reason or
                               "native capture unavailable"))
        return {"backend": self.name, "session": self.session,
                "display": self.display_name, "extensions": self.extensions,
                "reconnects": self.reconnects,
                "capture_path": capture_path,
                "capture_method_last": self.capture_method,
                "capture_sequence": self.capture_sequence,
                "last_capture_ms": self.last_capture_ms,
                "native_capture": native.state() if native else None,
                "input_path": "XTest fake_input pipelined flush",
                "clipboard_path": "X CLIPBOARD selection owner"}

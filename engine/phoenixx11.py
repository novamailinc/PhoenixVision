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

Capture honesty: MIT-SHM and DAMAGE extensions are probed on the live
server. Frames are read through Xlib get_image, which is the path that
works everywhere. Tile signatures give change detection without
re-reading more than needed. The probe result is reported, never
dressed up as a faster path than the one that ran.
"""

from __future__ import annotations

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


class X11Backend:
    """Native X11 desktop backend. Duck typed with the bridge Backend."""

    name = "x11_native"

    def __init__(self, display_name: str = "") -> None:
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
        self._connect()

    # connection and recovery ---------------------------------------
    def _connect(self) -> None:
        from Xlib import display as xdisplay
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
        try:
            self.conn.close()
        except Exception:
            pass
        self._connect()
        self.reconnects += 1

    def _guarded(self, fn):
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
        return self._guarded(grab)

    def screenshot_rgba(self):
        info = self.screen_info()
        return self.screenshot_region_rgba(0, 0, info.width, info.height)

    def changed_tiles(self, tile: int = 160) -> Dict[str, Any]:
        """Change detection by tile signatures over a low cost pass.

        DAMAGE extension presence is reported. The signature pass is
        the mechanism that runs everywhere, so that is what is claimed.
        """
        info = self.screen_info()
        changed = []
        started = time.perf_counter()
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
        return {"changed": changed, "count": len(changed),
                "damage_extension": self.extensions.get("damage", False),
                "mechanism": "tile signatures",
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 2)}

    def pixel_color(self, x, y):
        _, rgba = self.screenshot_region_rgba(x, y, 1, 1)
        return int(rgba[0]), int(rgba[1]), int(rgba[2])

    # XTest native input --------------------------------------------
    def _fake(self, event_type: int, detail: int = 0,
              x: int = 0, y: int = 0) -> None:
        from Xlib.ext import xtest
        xtest.fake_input(self.conn, event_type, detail, x=x, y=y)
        self.conn.sync()

    def cursor(self) -> Tuple[int, int]:
        pointer = self._guarded(lambda: self.root.query_pointer())
        return int(pointer.root_x), int(pointer.root_y)

    def move(self, x: int, y: int) -> None:
        from Xlib import X as xconst
        with self.lock:
            self._guarded(lambda: self._fake(xconst.MotionNotify, 0, int(x), int(y)))

    def move_path(self, x: int, y: int, steps: Optional[int] = None,
                  curve: float = 0.18) -> None:
        import math
        sx, sy = self.cursor()
        distance = math.hypot(x - sx, y - sy)
        if distance < 2:
            self.move(x, y)
            return
        pps = 1450 * self.mouse_speed * self.speed_factor()
        duration = max(0.0, distance / max(1.0, pps))
        count = steps or max(2, min(28, int(distance / 60) + 2))
        if self.action_speed == "fastest":
            count = min(count, 10)
        started = time.perf_counter()
        for i in range(1, count + 1):
            t = i / count
            ease = t * t * (3 - 2 * t)
            bend = math.sin(t * math.pi) * curve * min(60.0, distance * 0.08)
            nx = sx + (x - sx) * ease
            ny = sy + (y - sy) * ease + bend * 0.3
            self.move(int(nx), int(ny))
            if duration > 0:
                target = started + duration * t
                wait = target - time.perf_counter()
                if wait > 0:
                    time.sleep(wait)
        self.move(int(x), int(y))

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
        code = self.conn.keysym_to_keycode(keysym)
        if not code:
            raise RuntimeError("no keycode for keysym %r" % keysym)
        return code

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
                    keysym = ord(char)
                    code = self.conn.keysym_to_keycode(keysym)
                    if not code:
                        # Fall back through clipboard paste for glyphs
                        # with no keycode on this layout. Still Phoenix
                        # tools, never the user keyboard.
                        self.clipboard_set(char)
                        self.press_key("ctrl+v")
                        continue
                    # Shift needed when the unshifted keysym differs.
                    unshifted = self.conn.keycode_to_keysym(code, 0)
                    need_shift = unshifted != keysym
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

    def windows(self) -> List[Dict[str, Any]]:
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

    def active_window(self) -> Dict[str, Any]:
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

    def focus_window(self, title: str) -> Dict[str, Any]:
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

    def elements(self) -> List[Dict[str, Any]]:
        # X11 has no universal element tree. Windows are the honest unit.
        return [{"name": w["title"], "control_type": "window",
                 "x": w["x"], "y": w["y"], "width": w["width"],
                 "height": w["height"]} for w in self.windows() if w["title"]]

    # clipboard X selections -----------------------------------------
    def clipboard_set(self, text: str) -> None:
        from Xlib import display as xdisplay, X as xconst, protocol as xproto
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
        return False

    def platform_state(self) -> Dict[str, Any]:
        return {"backend": self.name, "session": self.session,
                "display": self.display_name, "extensions": self.extensions,
                "reconnects": self.reconnects,
                "capture_path": "Xlib get_image with tile change detection",
                "input_path": "XTest fake_input",
                "clipboard_path": "X CLIPBOARD selection owner"}

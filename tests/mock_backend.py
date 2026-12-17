"""Test only desktop double. Never shipped, never selectable in the product.

The shipped Windows path uses the real native Windows backend and the real
PyAutoGui backend only. This module exists so automated tests can run
without a physical desktop. It lives under tests and is excluded from the
install package.
"""

import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
from phoenixvision import Backend, ScreenInfo, utc_now  # noqa: E402


class MockBackend(Backend):
    """Deterministic desktop used for tests and safe local rehearsal."""

    name = "mock"

    def __init__(self, width: int = 1280, height: int = 720) -> None:
        super().__init__()
        self.info = ScreenInfo(0, 0, width, height)
        self.cursor_x = width // 2
        self.cursor_y = height // 2
        self.actions: List[Dict[str, Any]] = []
        self.typed = ""
        self.spoken: List[str] = []
        self.overlays: List[Dict[str, Any]] = []
        self.active_title = "Phoenix Vision rehearsal window"
        self.mock_transcript = "open the rehearsal window"
        self.clipboard = ""
        self.launched: List[str] = []
        self._red_row = bytes(
            18 + (x * 35 // max(1, width)) for x in range(width)
        )
        self._base_pixels: Optional[bytearray] = None
        self.lock = threading.RLock()

    def screen_info(self) -> ScreenInfo:
        return self.info

    def screenshot_rgba(self) -> Tuple[ScreenInfo, bytes]:
        width = self.info.width
        height = self.info.height
        if self._base_pixels is None:
            base = bytearray(width * height * 4)
            for y in range(height):
                green = 24 + (y * 45 // max(1, height))
                row = bytearray(width * 4)
                row[0::4] = self._red_row
                row[1::4] = bytes([green]) * width
                row[2::4] = bytes([42]) * width
                row[3::4] = bytes([255]) * width
                start = y * width * 4
                base[start : start + width * 4] = row
            self._rect(base, 90, 80, 760, 520, (238, 242, 247, 255))
            self._rect(base, 90, 80, 760, 126, (24, 92, 160, 255))
            self._rect(base, 130, 180, 520, 226, (255, 255, 255, 255))
            self._rect(base, 130, 260, 310, 316, (22, 132, 92, 255))
            self._rect(base, 340, 260, 520, 316, (210, 220, 232, 255))
            self._base_pixels = base
        pixels = bytearray(self._base_pixels)
        cx, cy = self.cursor()
        self._rect(pixels, cx - 8, cy - 1, cx + 9, cy + 2, (255, 64, 64, 255))
        self._rect(pixels, cx - 1, cy - 8, cx + 2, cy + 9, (255, 64, 64, 255))
        return self.info, bytes(pixels)

    def _rect(
        self,
        pixels: bytearray,
        x0: int,
        y0: int,
        x1: int,
        y1: int,
        color: Tuple[int, int, int, int],
    ) -> None:
        width = self.info.width
        height = self.info.height
        left = max(0, x0)
        right = min(width, x1)
        if right <= left:
            return
        row = bytes(color) * (right - left)
        for y in range(max(0, y0), min(height, y1)):
            start = (y * width + left) * 4
            pixels[start : start + len(row)] = row

    def cursor(self) -> Tuple[int, int]:
        with self.lock:
            return self.cursor_x, self.cursor_y

    def set_cursor_external(self, x: int, y: int) -> None:
        with self.lock:
            self.cursor_x = x
            self.cursor_y = y

    def _record(self, action: Dict[str, Any]) -> None:
        with self.lock:
            self.actions.append(action)

    def move(self, x: int, y: int) -> None:
        with self.lock:
            self.cursor_x = x
            self.cursor_y = y
            self.actions.append({"type": "move", "x": x, "y": y})

    def click(self, x: int, y: int, button: str, count: int) -> None:
        path = self.move_path(x, y)
        time.sleep(0.04 / self.speed_factor())
        self._record(
            {
                "type": "click",
                "x": x,
                "y": y,
                "button": button,
                "count": count,
                "path_points": len(path),
            }
        )

    def mouse_down(self, button: str) -> None:
        self._record({"type": "mouse_down", "button": button})

    def mouse_up(self, button: str) -> None:
        self._record({"type": "mouse_up", "button": button})

    def drag(
        self, start_x: int, start_y: int, end_x: int, end_y: int, button: str, steps: int
    ) -> None:
        self.move_path(start_x, start_y)
        path = self.move_path(end_x, end_y, steps=steps)
        self._record(
            {
                "type": "drag",
                "start_x": start_x,
                "start_y": start_y,
                "end_x": end_x,
                "end_y": end_y,
                "button": button,
                "steps": steps,
                "path_points": len(path),
            }
        )

    def scroll(self, x: int, y: int, delta_x: int, delta_y: int) -> None:
        self.move_path(x, y)
        self._record(
            {"type": "scroll", "x": x, "y": y, "delta_x": delta_x, "delta_y": delta_y}
        )

    def type_text(self, text: str) -> None:
        for char in text:
            with self.lock:
                self.typed += char
            pause = 0.018 / max(0.2, self.typing_speed * self.speed_factor())
            if char in " .,;:!?":
                pause *= 2.2
            time.sleep(pause)
        self._record({"type": "type", "chars": len(text)})

    def key(self, keys: Sequence[str]) -> None:
        self._record({"type": "key", "keys": list(keys)})

    def key_down(self, key: str) -> None:
        self._record({"type": "key_down", "key": key})

    def key_up(self, key: str) -> None:
        self._record({"type": "key_up", "key": key})

    def windows(self) -> List[Dict[str, Any]]:
        return [
            {
                "title": "Phoenix Vision rehearsal window",
                "left": 90,
                "top": 80,
                "right": 760,
                "bottom": 520,
                "visible": True,
            }
        ]

    def elements(self) -> List[Dict[str, Any]]:
        return [
            {
                "name": "Name field",
                "control_type": "Edit",
                "left": 130,
                "top": 180,
                "right": 520,
                "bottom": 226,
                "center_x": 325,
                "center_y": 203,
                "enabled": True,
            },
            {
                "name": "Continue",
                "control_type": "Button",
                "left": 130,
                "top": 260,
                "right": 310,
                "bottom": 316,
                "center_x": 220,
                "center_y": 288,
                "enabled": True,
            },
            {
                "name": "Cancel",
                "control_type": "Button",
                "left": 340,
                "top": 260,
                "right": 520,
                "bottom": 316,
                "center_x": 430,
                "center_y": 288,
                "enabled": True,
            },
        ]

    def speak(self, text: str) -> None:
        with self.lock:
            self.spoken.append(text)
            self.actions.append({"type": "speak", "chars": len(text)})

    def listen(self, seconds: float) -> Dict[str, Any]:
        self._record({"type": "listen", "seconds": seconds})
        return {"text": self.mock_transcript, "confidence": 0.99, "seconds": seconds}

    def listen_events(self, seconds: float, chunk_seconds: float = 2.5):
        text = self.mock_transcript.strip()
        words = text.split()
        for index in range(1, len(words) + 1):
            yield {
                "event": "partial",
                "text": " ".join(words[:index]),
                "confidence": 0.99,
                "time": utc_now(),
            }
        yield {
            "event": "final",
            "text": text,
            "rolling_transcript": text,
            "confidence": 0.99,
            "time": utc_now(),
        }

    def active_window(self) -> Dict[str, Any]:
        window = dict(self.windows()[0])
        window["title"] = self.active_title
        return window

    def focus_window(self, title: str) -> Dict[str, Any]:
        for window in self.windows():
            if title.lower() in str(window["title"]).lower():
                self.active_title = str(window["title"])
                self._record({"type": "focus_window", "title": self.active_title})
                return dict(window)
        raise ValueError("window not found")

    def window_action(self, title: str, action: str) -> Dict[str, Any]:
        window = self.focus_window(title)
        self._record({"type": "window_action", "title": window["title"], "action": action})
        return {**window, "action": action}

    def show_overlay(self, text: str, x: int, y: int, seconds: float) -> None:
        with self.lock:
            self.overlays.append({"text": text, "x": x, "y": y, "seconds": seconds})
            self.actions.append({"type": "overlay", "chars": len(text), "x": x, "y": y})

    def draw_overlay(self, shapes: Sequence[Dict[str, Any]], seconds: float) -> None:
        with self.lock:
            self.overlays.append({"shapes": list(shapes), "seconds": seconds})
            self.actions.append({"type": "draw_overlay", "shapes": len(shapes)})

    def clear_overlay(self) -> None:
        with self.lock:
            self.overlays.clear()
            self.actions.append({"type": "clear_overlay"})

    def clipboard_get(self) -> str:
        return self.clipboard

    def clipboard_set(self, text: str) -> None:
        self.clipboard = text
        self._record({"type": "clipboard_set", "chars": len(text)})

    def launch_app(self, target: str) -> Dict[str, Any]:
        self.launched.append(target)
        self._record({"type": "launch_app", "target": target})
        return {"target": target, "launched": True}

    def stop_speaking(self) -> None:
        self._record({"type": "stop_speaking"})

    def release_all(self) -> None:
        self._record({"type": "release_all"})

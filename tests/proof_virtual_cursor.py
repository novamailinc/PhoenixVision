#!/usr/bin/env python3
"""Live X11 proof for the Phoenix Vision virtual cursor.

Two application windows on one desktop, three agent cursor contexts
in different states over them, user system cursor parked and proven
untouched, curved movement frames, click pulse, drag trail and guide
ring captured from the real overlay windows. Screenshots land in
proof_cursor and numbers in PROOF_4_9_0.json.
"""

from __future__ import annotations

import json
import os
import sys
import time
import tkinter as tk
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine"))
import phoenixcursor as cur
from phoenixx11 import NativeCapture

OUT = ROOT / "proof_cursor"
OUT.mkdir(exist_ok=True)


def user_cursor(display_name: str):
    import ctypes
    x11 = ctypes.CDLL("libX11.so.6")
    x11.XOpenDisplay.restype = ctypes.c_void_p
    display = x11.XOpenDisplay(display_name.encode())
    screen = x11.XDefaultScreen(display)
    root = x11.XRootWindow(display, screen)
    root_ret, child = ctypes.c_ulong(), ctypes.c_ulong()
    rx, ry, wx, wy = (ctypes.c_int(), ctypes.c_int(),
                      ctypes.c_int(), ctypes.c_int())
    mask = ctypes.c_uint()
    x11.XQueryPointer(display, root, ctypes.byref(root_ret),
                      ctypes.byref(child), ctypes.byref(rx), ctypes.byref(ry),
                      ctypes.byref(wx), ctypes.byref(wy), ctypes.byref(mask))
    x11.XCloseDisplay(display)
    return rx.value, ry.value


def capture(capture_obj, name: str) -> str:
    from PIL import Image
    rgba = capture_obj.capture_rgba(0, 0, 1280, 800)
    img = Image.frombytes("RGBA", (1280, 800), rgba).convert("RGB")
    path = OUT / name
    img.save(path)
    return str(path.relative_to(ROOT))


def main() -> int:
    display_name = os.environ.get("DISPLAY", ":99")
    root = tk.Tk()
    root.title("Editor window")
    root.geometry("560x520+60+80")
    root.configure(bg="#e8eef6")
    tk.Label(root, text="Editor", font=("DejaVu Sans", 28, "bold"),
             bg="#e8eef6").pack(pady=30)
    tk.Label(root, text="Agent one works here in the background.",
             font=("DejaVu Sans", 14), bg="#e8eef6").pack()
    browser = tk.Toplevel(root)
    browser.title("Browser window")
    browser.geometry("560x520+660+80")
    browser.configure(bg="#fdf6e3")
    tk.Label(browser, text="Browser", font=("DejaVu Sans", 28, "bold"),
             bg="#fdf6e3").pack(pady=30)
    tk.Label(browser, text="Agent two works here at the same time.",
             font=("DejaVu Sans", 14), bg="#fdf6e3").pack()
    root.update_idletasks()
    root.update()
    time.sleep(0.4)
    root.update()

    manager = cur.CursorManager()
    one = manager.create(agent="agent one", window_title="Editor window",
                         x=140, y=180)
    two = manager.create(agent="agent two", window_title="Browser window",
                         x=760, y=180)
    three = manager.create(agent="agent three", window_title="Editor window",
                           x=300, y=520)
    overlay = cur.X11CursorOverlay(manager, display_name, size=72)
    capture_obj = NativeCapture(display_name)
    shots = []
    before = user_cursor(display_name)

    # States over separate windows at once.
    one.set_state("working", "Clicking in Editor")
    two.set_state("thinking", "Reading Browser")
    three.set_state("listening", "Listening")
    overlay.render_once(phase=0.25)
    root.update()
    time.sleep(0.2)
    shots.append(capture(capture_obj, "states_background.png"))

    # Curved visible movement, frame by frame.
    path = cur.curved_path((one.x, one.y), (430, 430), steps=18)
    started = time.perf_counter()
    for px, py in path:
        one.x, one.y = px, py
        one.trail.append((px, py))
        overlay.render_once()
        root.update()
        time.sleep(0.016)
    move_seconds = time.perf_counter() - started
    shots.append(capture(capture_obj, "curved_move.png"))

    # Click pulse plus guide point.
    one.click(430, 430)
    one.guide_point(500, 300)
    two.set_state("done", "Browser task done")
    three.set_state("error", "Needs attention")
    time.sleep(0.18)
    overlay.render_once(phase=0.5)
    root.update()
    shots.append(capture(capture_obj, "click_pulse_guide.png"))

    # Drag with trail, paused state.
    one.set_state("paused", "Paused by user")
    one.drag_to(220, 560, steps=24)
    overlay.render_once(phase=0.75)
    root.update()
    shots.append(capture(capture_obj, "drag_paused.png"))

    after = user_cursor(display_name)
    proof = {
        "version": "4.9.0",
        "display": display_name,
        "contexts": manager.snapshot(),
        "user_cursor_before": before,
        "user_cursor_after": after,
        "user_cursor_untouched": before == after,
        "overlay_frames": overlay.frames,
        "curved_move_frames": len(path),
        "curved_move_seconds": round(move_seconds, 3),
        "screenshots": shots,
        "states_shown": ["working", "thinking", "listening", "done",
                         "error", "paused"],
        "limits": [
            "Linux X11 overlay proven on Xvfb virtual desktop",
            "Windows layered overlay code shipped, PC run unproven",
            "Background targeting shows separate arrows per window; "
            "real input injection still uses the system pointer in "
            "takeover, background input routing is platform limited",
        ],
    }
    (ROOT / "PROOF_4_9_0.json").write_text(json.dumps(proof, indent=2))
    overlay.stop()
    root.destroy()
    print(json.dumps({k: proof[k] for k in
                      ("user_cursor_untouched", "overlay_frames",
                       "curved_move_frames", "screenshots")}, indent=2))
    return 0 if proof["user_cursor_untouched"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

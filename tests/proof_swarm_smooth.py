#!/usr/bin/env python3
"""Live VM proof: seven swarm cursors gliding like a normal mouse.

The first swarm video sampled about one frame a second, so every
cursor teleported between frames and read as lag. This proof keeps
the same seven isolated workers, colours, typing, clipboard and
Save work, and fixes the presentation path end to end:

* each worker glides through waypoints as one continuous movement
* the recorder composites cached panels at a steady frame rate and
  draws every cursor from its live interpolated position
* the real X11 overlay runs seven coloured cursors on one display
  and reports its measured frame rate and frame time

Metrics land in proof.json: recorder frame rate, frame interval
spread, largest cursor jump between video frames, overlay frame
rate and frame time, plus the original swarm correctness checks.
"""
import json
import os
import shutil
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine"))
sys.path.insert(0, os.path.expanduser(
    "~/.local/lib/python3.12/site-packages"))

from PIL import Image, ImageDraw, ImageFont

from phoenixcursor import (CursorManager, RESERVED_CURSOR_COLORS,
                           X11CursorOverlay, hotspot_offset,
                           render_cursor)
from phoenixswarm import PhoenixSwarm

BASE = Path("/tmp/phoenix_swarm_smooth_proof")
OUT = ROOT / "proof_swarm_smooth_20261218"
COLOURS = ["#%02x%02x%02x" % rgb for name, rgb in
           RESERVED_CURSOR_COLORS[:7]]
COLOR_NAMES = [name for name, rgb in RESERVED_CURSOR_COLORS[:7]]
ROUNDS = 12
TASKS = ["Editor", "Notes", "Board", "Mail", "Sheet", "Slides",
         "Browser"]
PANEL_W, PANEL_H, HEAD = 360, 248, 28
CANVAS_W = 4 * PANEL_W
CANVAS_H = 54 + 2 * (PANEL_H + HEAD)
VIDEO_FPS = 30.0

APP = '''
import json, os
import tkinter as tk
title, colour, worker, color_name = __import__("sys").argv[1:5]
root = tk.Tk(); root.title(title); root.geometry("840x540+30+30")
root.configure(bg="#111827")
tk.Frame(root, bg=colour, height=18).place(x=0, y=0, width=840)
tk.Label(root, text=title, font=("DejaVu Sans", 30, "bold"),
         bg="#111827", fg="white").place(x=36, y=34)
tk.Label(root, text=worker.upper() + "  " + color_name.upper() + " CURSOR",
         font=("DejaVu Sans", 18, "bold"), bg="#111827",
         fg=colour).place(x=36, y=92)
entry = tk.Entry(root, font=("DejaVu Sans", 20), width=36)
entry.place(x=36, y=150, height=52)
status = tk.Label(root, text="ready", font=("DejaVu Sans", 17),
                  bg="#111827", fg="white")
status.place(x=36, y=400)
log = tk.Text(root, font=("DejaVu Sans", 14), width=42, height=7,
              bg="#1f2937", fg="white")
log.place(x=430, y=150, width=370, height=250)
clicks = [0]
history = []
def save():
    clicks[0] += 1
    text = entry.get()
    history.append(text)
    log.insert("end", text + "\\n")
    log.see("end")
    entry.delete(0, "end")
    payload = {"title": title, "text": text, "history": history,
               "clicks": clicks[0], "worker": worker,
               "color_name": color_name,
               "home": os.environ.get("HOME", ""),
               "display": os.environ.get("DISPLAY", "")}
    with open(os.path.join(os.environ["HOME"], "state.json"), "w") as fh:
        json.dump(payload, fh)
    status.configure(text="saved %d" % clicks[0])
tk.Button(root, text="Save", font=("DejaVu Sans", 20, "bold"),
          command=save).place(x=36, y=250, width=200, height=64)
root.mainloop()
'''


def font(size):
    for path in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                 "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def wait_window(env, title, timeout=25):
    deadline = time.time() + timeout
    while time.time() < deadline:
        for win in env.windows():
            if title in str(win.get("title", "")):
                return win
        time.sleep(0.15)
    raise RuntimeError("window never appeared " + title)


def static_background(swarm):
    """Headers and coordinator cell, painted once for every frame."""
    canvas = Image.new("RGB", (CANVAS_W, CANVAS_H), (10, 12, 20))
    draw = ImageDraw.Draw(canvas)
    draw.text((18, 12), "PHOENIX SWARM  smooth glide  7 workers  "
              "30 frames a second", font=font(24),
              fill=(255, 255, 255))
    workers = list(swarm.workers.values())
    for index, worker in enumerate(workers):
        col, row = index % 4, index // 4
        x0, y0 = col * PANEL_W, 54 + row * (PANEL_H + HEAD)
        colour = COLOURS[index]
        draw.rectangle([x0, y0, x0 + PANEL_W, y0 + HEAD],
                       fill=tuple(int(colour[i:i + 2], 16)
                                  for i in (1, 3, 5)))
        draw.text((x0 + 10, y0 + 6),
                  "%s  %s  %s" % (worker.worker_id.upper(),
                                  worker.cursor.color_name.upper(),
                                  worker.environment.display_name),
                  font=font(18), fill=(255, 255, 255))
    x0, y0 = 3 * PANEL_W, 54 + (PANEL_H + HEAD)
    draw.rectangle([x0, y0, x0 + PANEL_W, y0 + HEAD + PANEL_H],
                   fill=(17, 24, 39))
    draw.text((x0 + 24, y0 + 16), "MAIN PHOENIX", font=font(24),
              fill=(250, 204, 21))
    draw.text((x0 + 24, y0 + 52), "7 swarm agents  reserved colours",
              font=font(16), fill=(255, 255, 255))
    for i, worker in enumerate(workers):
        yy = y0 + 88 + i * 30
        sprite = render_cursor(40, "working",
                               color=worker.cursor.color_name,
                               badge_text=worker.cursor.badge_text)
        canvas.paste(sprite, (x0 + 24, yy - 6), sprite)
        draw.text((x0 + 76, yy + 2),
                  "%s  %s" % (worker.worker_id.upper(),
                              worker.cursor.color_name.upper()),
                  font=font(19), fill=worker.cursor.color)
    return canvas


SPRITES = [render_cursor(54, "working", color=name,
                         badge_text=name[0].upper())
           for name in COLOR_NAMES]


def composite(swarm, background, panels):
    """One video frame: cached panels plus live cursor positions."""
    canvas = background.copy()
    workers = list(swarm.workers.values())
    positions = []
    for index, worker in enumerate(workers):
        col, row = index % 4, index // 4
        x0, y0 = col * PANEL_W, 54 + row * (PANEL_H + HEAD)
        panel = panels[index]
        if panel is not None:
            canvas.paste(panel, (x0, y0 + HEAD))
        px, py = worker.cursor.advance()
        cx = x0 + int(px / swarm.width * PANEL_W)
        cy = y0 + HEAD + int(py / swarm.height * PANEL_H)
        positions.append((cx, cy))
        sprite = SPRITES[index]
        hx, hy = hotspot_offset(54, 0.16)
        canvas.paste(sprite, (cx - hx, cy - hy), sprite)
    return canvas, positions


def overlay_bench(display_name, backend):
    """Seven coloured cursors on the real X11 overlay, measured."""
    manager = CursorManager(max_contexts=16)
    contexts = []
    for index, (name, rgb) in enumerate(RESERVED_CURSOR_COLORS[:7]):
        ctx = manager.create(agent=name, context_id="swarm_" + name,
                             x=90 + index * 60, y=90 + index * 40,
                             color=name,
                             badge_text=name[0].upper())
        ctx.set_state("working", "smooth glide")
        contexts.append(ctx)
    overlay = X11CursorOverlay(manager, display_name=display_name,
                               size=56)
    overlay.start()
    try:
        time.sleep(0.5)
        for round_no in range(2):
            for index, ctx in enumerate(contexts):
                ctx.move_through(
                    [(180 + index * 110, 140 + (index % 3) * 70),
                     (760 - index * 70, 300 + (index % 4) * 80),
                     (240 + index * 95, 560 - (index % 3) * 60),
                     (820 - index * 60, 150 + (index % 5) * 60)],
                    duration=2.0)
            time.sleep(0.65)
            if round_no == 0:
                info, rgba = backend.screenshot_rgba()
                image = Image.frombytes(
                    "RGBA", (info.width, info.height),
                    rgba).convert("RGB")
                image.save(OUT / "overlay_screenshot.png")
            time.sleep(1.45)
        status = overlay.status()
    finally:
        overlay.stop()
    return status


def main():
    if BASE.exists():
        shutil.rmtree(BASE)
    OUT.mkdir(exist_ok=True)

    user_number = 99
    while Path("/tmp/.X11-unix/X%d" % user_number).exists():
        user_number += 1
    user_server = subprocess.Popen(
        ["Xvfb", ":%d" % user_number, "-screen", "0", "1024x700x24",
         "-nolisten", "tcp"], stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL)
    time.sleep(1.0)
    from phoenixx11 import X11Backend
    user_backend = X11Backend(":%d" % user_number)
    user_backend.move(321, 234)
    time.sleep(0.3)
    user_before = user_backend.cursor()
    bench = overlay_bench(":%d" % user_number, user_backend)
    print("overlay bench", bench)

    swarm = PhoenixSwarm(str(BASE), size=7, width=900, height=620)
    started = time.time()
    try:
        state = swarm.start()
        assert state["reserve"] == 7, state
        for worker in swarm.workers.values():
            (worker.environment.home / "app.py").write_text(APP)

        def make_task(index):
            title = TASKS[index] + " task"

            def run(worker):
                env = worker.environment
                order = list(swarm.workers).index(worker.worker_id)
                env.launch(["python3", str(env.home / "app.py"),
                            title, COLOURS[order], worker.worker_id,
                            worker.cursor.color_name])
                wait_window(env, title)
                env.focus_window(title)
                for round_no in range(1, ROUNDS + 1):
                    # One continuous glide through every waypoint.
                    # No stop and start between points, which is
                    # what made the old video feel like lag.
                    waypoints = []
                    for step in range(8):
                        waypoints.append((
                            80 + ((step + round_no) % 8) * 92,
                            110 + ((step + round_no) % 3) * 92))
                    worker.cursor.move_through(waypoints,
                                               duration=3.4)
                    time.sleep(3.45)
                    worker.cursor.move_to(300, 206, duration=0.6)
                    time.sleep(0.63)
                    env.click(300, 206)
                    worker.cursor.click(300, 206)
                    time.sleep(0.18)
                    env.type_text("%s %s round %02d working" % (
                        worker.worker_id,
                        worker.cursor.color_name, round_no))
                    time.sleep(0.18)
                    env.clipboard_set(
                        worker.worker_id + " clipboard only")
                    worker.cursor.move_to(166, 342, duration=0.6)
                    time.sleep(0.63)
                    env.click(166, 342)
                    worker.cursor.click(166, 342)
                    time.sleep(0.25)
                deadline = time.time() + 20
                state_path = env.home / "state.json"
                data = {}
                while time.time() < deadline:
                    if state_path.exists():
                        data = json.loads(state_path.read_text())
                        if data.get("clicks", 0) >= ROUNDS:
                            break
                    time.sleep(0.15)
                else:
                    raise RuntimeError("save never landed " + title)
                clip = env.clipboard_get()
                shot = env.observe()
                return {"title": title, "saved": data,
                        "clipboard": clip,
                        "windows": [w.get("title", "")
                                    for w in shot["windows"]],
                        "cursor": shot["cursor"],
                        "display": env.display_name}
            return run

        background = static_background(swarm)
        panels = [None] * 7
        recording = {"on": True, "count": 0, "stamps": [],
                     "positions": [], "started_at": 0.0,
                     "ended_at": 0.0}

        def refresh_panels():
            # Observation is slow, so it never sits in the frame
            # path. Panels refresh round robin in the background
            # while cursors draw from live positions every frame.
            index = 0
            workers = list(swarm.workers.values())
            while recording["on"]:
                worker = workers[index % len(workers)]
                try:
                    shot = worker.environment.observe()
                    panels[index % len(workers)] = Image.frombytes(
                        "RGBA", (shot["width"], shot["height"]),
                        shot["rgba"]).convert("RGB").resize(
                            (PANEL_W, PANEL_H))
                except Exception:
                    pass
                index += 1
                # Observation is background context, not the frame
                # path. Throttling it keeps CPU for the cursors.
                time.sleep(0.35)

        encoder = subprocess.Popen(
            ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo",
             "-pix_fmt", "rgb24", "-s",
             "%dx%d" % (CANVAS_W, CANVAS_H), "-r", str(VIDEO_FPS),
             "-i", "-", "-c:v", "libx264", "-pix_fmt", "yuv420p",
             "-preset", "ultrafast", "-crf", "27",
             "-vf", "scale=1280:-2", str(OUT / "swarm_smooth_proof.mp4")],
            stdin=subprocess.PIPE)

        def record():
            recording["started_at"] = time.monotonic()
            deadline = time.monotonic()
            interval = 1.0 / VIDEO_FPS
            while recording["on"]:
                frame, positions = composite(swarm, background, panels)
                try:
                    encoder.stdin.write(frame.tobytes())
                except BrokenPipeError:
                    break
                recording["count"] += 1
                recording["stamps"].append(time.monotonic())
                recording["positions"].append(positions)
                deadline += interval
                now = time.monotonic()
                if deadline < now - 2 * interval:
                    deadline = now
                time.sleep(max(0.0, deadline - now))
            recording["ended_at"] = time.monotonic()

        refresher = threading.Thread(target=refresh_panels,
                                     daemon=True)
        recorder = threading.Thread(target=record, daemon=True)
        refresher.start()
        recorder.start()
        tasks = [swarm.submit(TASKS[i], make_task(i))
                 for i in range(7)]
        idle = swarm.wait_idle(timeout=180)
        time.sleep(0.6)
        recording["on"] = False
        recorder.join(timeout=10)
        refresher.join(timeout=10)
        encoder.stdin.close()
        encoder.wait(timeout=60)
        assert idle, "swarm never went idle"

        results = {}
        for task in tasks:
            assert task.status == "done", (task.title, task.error)
            results[task.worker_id] = task.result
        clips = {wid: r["clipboard"] for wid, r in results.items()}
        assert len(set(clips.values())) == 7, clips
        displays = {r["display"] for r in results.values()}
        assert len(displays) == 7, displays
        cursor_colors = {wid: swarm.workers[wid].cursor.color_name
                         for wid in results}
        assert [cursor_colors[name] for name in
                ("atlas", "beacon", "comet", "delta", "ember",
                 "flare", "glint")] == COLOR_NAMES, cursor_colors
        for wid, result in results.items():
            assert result["saved"]["clicks"] == ROUNDS
            assert len(result["saved"]["history"]) == ROUNDS
            assert clips[wid] == wid + " clipboard only"

        for index, worker in enumerate(swarm.workers.values()):
            try:
                shot = worker.environment.observe()
                panels[index] = Image.frombytes(
                    "RGBA", (shot["width"], shot["height"]),
                    shot["rgba"]).convert("RGB").resize(
                        (PANEL_W, PANEL_H))
            except Exception:
                pass
        final, _ = composite(swarm, background, panels)
        final.save(OUT / "swarm_screenshot.png")
        user_after = user_backend.cursor()

        stamps = recording["stamps"]
        intervals = [(b - a) * 1000.0
                     for a, b in zip(stamps, stamps[1:])]
        jumps = []
        steady_jumps = []
        for frame_index, (before, after) in enumerate(zip(
                recording["positions"], recording["positions"][1:])):
            for (ax, ay), (bx, by) in zip(before, after):
                jump = ((bx - ax) ** 2 + (by - ay) ** 2) ** 0.5
                jumps.append(jump)
                # A recorder stall lets the movement clock run on,
                # so the next frame legitimately shows the cursor
                # further along. Steady frames are the smoothness
                # measure; stalls are reported separately.
                if intervals[frame_index] <= 50.0:
                    steady_jumps.append(jump)
        moving = [jump for jump in jumps if jump > 0.5]
        proof = {
            "workers": 7,
            "reserve_before": 7,
            "reserve_after": swarm.reserve_count(),
            "parallel_tasks_done": len(results),
            "displays": sorted(displays),
            "clipboards_distinct": len(set(clips.values())),
            "cursor_colors": cursor_colors,
            "rounds_per_worker": ROUNDS,
            "user_cursor_before": user_before,
            "user_cursor_after": user_after,
            "user_cursor_untouched": user_before == user_after,
            "elapsed_seconds": round(time.time() - started, 3),
            "video_frames": recording["count"],
            "recording_seconds": round(
                recording["ended_at"] - recording["started_at"], 3),
            "video_fps_measured": round(
                (len(stamps) - 1) / (stamps[-1] - stamps[0]), 3),
            "frame_interval_ms_median": round(
                statistics.median(intervals), 3),
            "frame_interval_ms_p95": round(
                sorted(intervals)[int(0.95 * len(intervals))], 3),
            "frame_interval_ms_max": round(max(intervals), 3),
            "cursor_jump_steady_px_per_frame_max": round(
                max(steady_jumps), 2),
            "cursor_jump_steady_px_per_frame_p99": round(
                sorted(steady_jumps)[
                    int(0.99 * len(steady_jumps))], 2),
            "cursor_jump_px_per_frame_max": round(max(jumps), 2),
            "cursor_jump_px_per_frame_p99": round(
                sorted(jumps)[int(0.99 * len(jumps))], 2),
            "cursor_jump_px_per_frame_mean_moving": round(
                statistics.mean(moving), 2),
            "previous_video_fps": 0.9484,
            "overlay_bench": bench,
            "windows_proven": False,
            "windows_reason": "Windows PC qualification pending",
        }
        (OUT / "proof.json").write_text(json.dumps(proof, indent=2,
                                                   default=str))
        print(json.dumps(proof, indent=2, default=str))
    finally:
        swarm.stop_all()
        try:
            user_backend.close()
        except Exception:
            pass
        user_server.terminate()

    proof = json.loads((OUT / "proof.json").read_text())
    duration = float(subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1",
         str(OUT / "swarm_smooth_proof.mp4")], text=True).strip())
    proof["video_duration_seconds"] = round(duration, 3)
    (OUT / "proof.json").write_text(json.dumps(proof, indent=2,
                                               default=str))
    assert proof["video_fps_measured"] >= 24.0, proof
    assert proof["cursor_jump_steady_px_per_frame_p99"] < 45.0, proof
    assert 45.0 <= duration <= 120.0, duration
    print("video", OUT / "swarm_smooth_proof.mp4",
          "duration", duration)


if __name__ == "__main__":
    main()

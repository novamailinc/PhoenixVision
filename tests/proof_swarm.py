#!/usr/bin/env python3
"""Live VM proof: seven swarm workers in parallel, one coordinator.

Each worker owns a separate X server, window, focus, clipboard,
observation stream and virtual cursor. Main Phoenix submits seven
tasks at once, records a composite video while they run, then checks
every worker result, clipboard separation and user cursor untouched.
"""
import json
import os
import shutil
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

from phoenixcursor import RESERVED_CURSOR_COLORS, hotspot_offset, render_cursor
from phoenixswarm import PhoenixSwarm, WORKER_NAMES

BASE = Path("/tmp/phoenix_swarm_proof")
OUT = ROOT / "proof_swarm_20261218"
COLOURS = ["#%02x%02x%02x" % rgb for name, rgb in
           RESERVED_CURSOR_COLORS[:7]]
COLOR_NAMES = [name for name, rgb in RESERVED_CURSOR_COLORS[:7]]
ROUNDS = 12
TASKS = ["Editor", "Notes", "Board", "Mail", "Sheet", "Slides",
         "Browser"]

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


def composite(swarm, label, shots_cache=None, refresh_index=None):
    panel_w, panel_h, head = 470, 324, 34
    cols, rows = 4, 2
    canvas = Image.new("RGB", (cols * panel_w, rows * (panel_h + head)
                               + 54), (10, 12, 20))
    draw = ImageDraw.Draw(canvas)
    draw.text((18, 12), "PHOENIX SWARM  main coordinator  7 workers  "
              + label, font=font(24), fill=(255, 255, 255))
    workers = list(swarm.workers.values())
    if shots_cache is None:
        shots = [None] * len(workers)

        def grab(i, w):
            try:
                shots[i] = w.environment.observe()
            except Exception:
                shots[i] = None

        threads = [threading.Thread(target=grab, args=(i, w))
                   for i, w in enumerate(workers)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
    else:
        shots = shots_cache
        if refresh_index is not None:
            worker = workers[refresh_index % len(workers)]
            try:
                shots[refresh_index % len(workers)] = \
                    worker.environment.observe()
            except Exception:
                pass
    for index, worker in enumerate(workers):
        col, row = index % cols, index // cols
        x0 = col * panel_w
        y0 = 54 + row * (panel_h + head)
        colour = COLOURS[index]
        draw.rectangle([x0, y0, x0 + panel_w, y0 + head],
                       fill=tuple(int(colour[i:i + 2], 16)
                                  for i in (1, 3, 5)))
        draw.text((x0 + 10, y0 + 6),
                  "%s  %s  %s  %s" % (worker.worker_id.upper(),
                                   worker.cursor.color_name.upper(),
                                   worker.environment.display_name,
                                   worker.status),
                  font=font(19), fill=(255, 255, 255))
        try:
            shot = shots[index]
            image = Image.frombytes(
                "RGBA", (shot["width"], shot["height"]),
                shot["rgba"]).convert("RGB")
        except Exception:
            image = Image.new("RGB", (900, 620), (30, 30, 40))
        image = image.resize((panel_w, panel_h))
        canvas.paste(image, (x0, y0 + head))
        snap = worker.cursor.snapshot()
        cx = x0 + int(snap["x"] / swarm.width * panel_w)
        cy = y0 + head + int(snap["y"] / swarm.height * panel_h)
        sprite = render_cursor(62, snap["state"],
                               color=snap["color_name"],
                               badge_text=snap["badge_text"])
        hx, hy = hotspot_offset(62, 0.16)
        canvas.paste(sprite, (cx - hx, cy - hy), sprite)
    # Eighth cell: coordinator summary.
    x0, y0 = 3 * panel_w, 54 + (panel_h + head)
    draw.rectangle([x0, y0, x0 + panel_w, y0 + head + panel_h],
                   fill=(17, 24, 39))
    draw.text((x0 + 24, y0 + 16), "MAIN PHOENIX", font=font(24),
              fill=(250, 204, 21))
    draw.text((x0 + 24, y0 + 52), "7 swarm agents  reserved colours",
              font=font(19), fill=(255, 255, 255))
    for i, worker in enumerate(workers):
        yy = y0 + 92 + i * 38
        sprite = render_cursor(42, "working",
                               color=worker.cursor.color_name,
                               badge_text=worker.cursor.badge_text)
        canvas.paste(sprite, (x0 + 24, yy - 6), sprite)
        draw.text((x0 + 78, yy + 2),
                  "%s  %s" % (worker.worker_id.upper(),
                              worker.cursor.color_name.upper()),
                  font=font(20), fill=worker.cursor.color)
    return canvas


def main():
    if BASE.exists():
        shutil.rmtree(BASE)
    OUT.mkdir(exist_ok=True)
    frames_dir = OUT / "frames"
    if frames_dir.exists():
        shutil.rmtree(frames_dir)
    frames_dir.mkdir()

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

    swarm = PhoenixSwarm(str(BASE), size=7, width=900, height=620)
    started = time.time()
    try:
        state = swarm.start()
        assert state["reserve"] == 7, state
        for index, worker in enumerate(swarm.workers.values()):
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
                # Twelve visible work rounds. Every round sweeps
                # the reserved colour cursor, clicks the entry,
                # types its own line, sets its own clipboard and
                # clicks Save, all on its own isolated display.
                for round_no in range(1, ROUNDS + 1):
                    for step in range(8):
                        x = 80 + ((step + round_no) % 8) * 92
                        y = 110 + ((step + round_no) % 3) * 92
                        worker.cursor.move_to(x, y, steps=10,
                                              duration=0.42)
                        time.sleep(0.46)
                    env.click(300, 206)
                    worker.cursor.click(300, 206)
                    time.sleep(0.22)
                    env.type_text("%s %s round %02d working" % (
                        worker.worker_id,
                        worker.cursor.color_name, round_no))
                    time.sleep(0.22)
                    env.clipboard_set(
                        worker.worker_id + " clipboard only")
                    worker.cursor.move_to(166, 342, steps=12,
                                          duration=0.30)
                    time.sleep(0.34)
                    env.click(166, 342)
                    worker.cursor.click(166, 342)
                    time.sleep(0.30)
                deadline = time.time() + 20
                state_path = env.home / "state.json"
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

        recording = {"on": True, "count": 0,
                     "started_at": time.time(), "ended_at": 0.0}
        shots_cache = [None] * 7

        def record():
            while recording["on"]:
                try:
                    frame = composite(
                        swarm, "parallel work live",
                        shots_cache=shots_cache,
                        refresh_index=recording["count"])
                    frame.save(frames_dir / ("f%04d.jpg"
                                             % recording["count"]),
                               quality=82)
                    recording["count"] += 1
                except Exception:
                    pass
                time.sleep(0.16)
            recording["ended_at"] = time.time()

        recorder = threading.Thread(target=record, daemon=True)
        recorder.start()
        tasks = [swarm.submit(TASKS[i], make_task(i))
                 for i in range(7)]
        idle = swarm.wait_idle(timeout=150)
        time.sleep(0.6)
        recording["on"] = False
        recorder.join(timeout=10)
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
        assert len(set(cursor_colors.values())) == 7
        for wid, result in results.items():
            assert result["saved"]["text"] == "%s %s round %02d working" % (
                wid, cursor_colors[wid], ROUNDS)
            assert result["saved"]["clicks"] == ROUNDS
            assert len(result["saved"]["history"]) == ROUNDS
            assert result["saved"]["color_name"] == cursor_colors[wid]
            assert clips[wid] == wid + " clipboard only"
            assert result["title"] in result["windows"], \
                (wid, result["title"], result["windows"])

        final = composite(swarm, "all seven complete")
        final.save(OUT / "swarm_screenshot.png")
        user_after = user_backend.cursor()
        elapsed = time.time() - started
        proof = {
            "workers": 7,
            "reserve_before": 7,
            "reserve_after": swarm.reserve_count(),
            "parallel_tasks_done": len(results),
            "displays": sorted(displays),
            "clipboards_distinct": len(set(clips.values())),
            "clipboards": clips,
            "results": results,
            "user_cursor_before": user_before,
            "user_cursor_after": user_after,
            "user_cursor_untouched": user_before == user_after,
            "elapsed_seconds": round(elapsed, 3),
            "video_frames": recording["count"],
            "recording_seconds": round(
                recording["ended_at"] - recording["started_at"], 3),
            "rounds_per_worker": ROUNDS,
            "cursor_colors": cursor_colors,
            "cursor_color_rgb": {
                wid: list(swarm.workers[wid].cursor.color)
                for wid in results},
            "cursor_badges": {
                wid: swarm.workers[wid].cursor.badge_text
                for wid in results},
            "state": {k: swarm.state()[k] for k in
                      ("coordinator", "size", "reserve", "working",
                       "cursor_mode", "user_cursor_untouched")},
            "windows_proven": False,
            "windows_reason": "Windows PC qualification pending",
        }
        (OUT / "proof.json").write_text(json.dumps(proof, indent=2,
                                                   default=str))
        print(json.dumps({k: proof[k] for k in
                          ("workers", "parallel_tasks_done",
                           "clipboards_distinct", "cursor_colors",
                           "rounds_per_worker",
                           "user_cursor_untouched",
                           "elapsed_seconds", "recording_seconds",
                           "video_frames")}, indent=2))
    finally:
        swarm.stop_all()
        try:
            user_backend.close()
        except Exception:
            pass
        user_server.terminate()

    proof = json.loads((OUT / "proof.json").read_text())
    fps = proof["video_frames"] / proof["recording_seconds"]
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-framerate", "%.4f" % fps,
         "-i", str(frames_dir / "f%04d.jpg"),
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "12",
         "-vf", "scale=1280:-2", str(OUT / "swarm_proof.mp4")],
        check=True)
    duration = float(subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1",
         str(OUT / "swarm_proof.mp4")], text=True).strip())
    proof["video_duration_seconds"] = round(duration, 3)
    proof["video_fps"] = round(fps, 4)
    (OUT / "proof.json").write_text(json.dumps(proof, indent=2,
                                               default=str))
    assert 60.0 <= duration <= 120.0, duration
    print("video", OUT / "swarm_proof.mp4", "duration", duration)


if __name__ == "__main__":
    main()

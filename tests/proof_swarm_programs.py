#!/usr/bin/env python3
"""Live VM proof: seven swarm agents, seven different programs.

Each reserve worker gets a different program and a different job in
its own isolated environment: browser, notepad, document editor,
spreadsheet, terminal, files and media. Own display, home, focus,
clipboard, observation and reserved cursor colour. Main Phoenix
coordinates; no worker shares the user pointer.

Honest scope: the seven program surfaces run as real separate
applications in the VM. Third party Windows programs such as Word
and Chrome still need the Windows PC qualification run.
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

from phoenixcursor import RESERVED_CURSOR_COLORS, hotspot_offset, \
    render_cursor
from phoenixswarm import PhoenixSwarm

BASE = Path("/tmp/phoenix_swarm_programs_proof")
OUT = ROOT / "proof_swarm_programs_20261218"
COLOURS = ["#%02x%02x%02x" % rgb for name, rgb in
           RESERVED_CURSOR_COLORS[:7]]
COLOR_NAMES = [name for name, rgb in RESERVED_CURSOR_COLORS[:7]]
ROUNDS = 10
PROGRAMS = ["Browser", "Notepad", "Document", "Spreadsheet",
            "Terminal", "Files", "Media"]
JOBS = {
    "Browser": "research pages and bookmarks",
    "Notepad": "write and save plain notes",
    "Document": "write a formatted report",
    "Spreadsheet": "enter numbers and totals",
    "Terminal": "run shell commands",
    "Files": "create and organise files",
    "Media": "play and caption media frames",
}
PANEL_W, PANEL_H, HEAD = 360, 248, 28
CANVAS_W = 4 * PANEL_W
CANVAS_H = 54 + 2 * (PANEL_H + HEAD)
VIDEO_FPS = 30.0

APP = r'''
import json, os, subprocess, sys
import tkinter as tk
program, colour, worker, color_name = sys.argv[1:5]
home = os.environ["HOME"]
root = tk.Tk(); root.title(program + " - " + worker)
root.geometry("840x540+30+30"); root.configure(bg="#0f172a")
tk.Frame(root, bg=colour, height=16).place(x=0, y=0, width=840)
tk.Label(root, text=program.upper(), font=("DejaVu Sans", 30, "bold"),
         bg="#0f172a", fg="white").place(x=36, y=30)
tk.Label(root, text=worker.upper() + "  " + color_name.upper() +
         " CURSOR  isolated job", font=("DejaVu Sans", 16, "bold"),
         bg="#0f172a", fg=colour).place(x=36, y=86)
entry = tk.Entry(root, font=("DejaVu Sans", 19), width=38)
entry.place(x=36, y=150, height=52)
status = tk.Label(root, text="ready", font=("DejaVu Sans", 16),
                  bg="#0f172a", fg="white")
status.place(x=36, y=400)
log = tk.Text(root, font=("DejaVu Sans", 13), width=44, height=12,
              bg="#1e293b", fg="white")
log.place(x=430, y=150, width=370, height=300)
canvas = tk.Canvas(root, width=200, height=90, bg="#020617",
                   highlightthickness=0)
canvas.place(x=36, y=440)
state = {"program": program, "worker": worker,
         "color_name": color_name, "actions": 0, "history": [],
         "home": home, "display": os.environ.get("DISPLAY", ""),
         "artifact": ""}

def persist():
    with open(os.path.join(home, "state.json"), "w") as fh:
        json.dump(state, fh)

def show(line):
    log.insert("end", line + "\n"); log.see("end")

PAGES = {"phoenix.example/research": "Phoenix research page: swarm "
         "agents work in parallel.",
         "phoenix.example/news": "Phoenix news: seven programs, "
         "seven isolated agents."}

def act():
    text = entry.get().strip()
    if not text:
        return
    state["actions"] += 1
    state["history"].append(text)
    n = state["actions"]
    if program == "Browser":
        page = PAGES.get(text, "Loaded " + text +
                         " : page rendered in isolated browser.")
        show("GO " + text); show(page)
        with open(os.path.join(home, "bookmarks.txt"), "a") as fh:
            fh.write(text + "\n")
        state["artifact"] = "bookmarks.txt"
        status.configure(text="page %d loaded" % n)
    elif program == "Notepad":
        with open(os.path.join(home, "notes.txt"), "a") as fh:
            fh.write(text + "\n")
        show("note: " + text); state["artifact"] = "notes.txt"
        status.configure(text="notes saved %d" % n)
    elif program == "Document":
        with open(os.path.join(home, "report.txt"), "a") as fh:
            fh.write("HEADING %d: %s\n" % (n, text))
        show("Heading %d" % n); show(text)
        state["artifact"] = "report.txt"
        status.configure(text="report section %d" % n)
    elif program == "Spreadsheet":
        nums = [float(x) for x in text.replace(",", " ").split()]
        total = sum(nums)
        with open(os.path.join(home, "sheet.csv"), "a") as fh:
            fh.write(",".join(str(x) for x in nums) +
                     ",TOTAL," + str(total) + "\n")
        show("row %d  %s" % (n, nums)); show("TOTAL = %s" % total)
        state["artifact"] = "sheet.csv"
        state["last_total"] = total
        status.configure(text="total %s" % total)
    elif program == "Terminal":
        out = subprocess.run(text, shell=True, cwd=home,
                             capture_output=True, text=True,
                             timeout=10)
        show("$ " + text)
        show((out.stdout or out.stderr).strip()[:300])
        with open(os.path.join(home, "terminal.log"), "a") as fh:
            fh.write("$ " + text + "\n" + out.stdout)
        state["artifact"] = "terminal.log"
        status.configure(text="command %d exit %d" %
                         (n, out.returncode))
    elif program == "Files":
        path = os.path.join(home, "organised", text)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write("created by " + worker + " round %d\n" % n)
        show("created organised/" + text)
        show("files: " + ", ".join(sorted(
            os.listdir(os.path.join(home, "organised")))))
        state["artifact"] = "organised"
        status.configure(text="file %d created" % n)
    elif program == "Media":
        canvas.delete("all")
        for i in range(6):
            x = 12 + i * 30
            canvas.create_oval(x, 18 + (i * n) % 40, x + 24,
                               42 + (i * n) % 40, fill=colour)
        with open(os.path.join(home, "media.txt"), "a") as fh:
            fh.write("frame %d caption %s\n" % (n, text))
        show("playing frame %d" % n); show("caption: " + text)
        state["artifact"] = "media.txt"
        status.configure(text="media frame %d" % n)
    entry.delete(0, "end")
    persist()

LABELS = {"Browser": "Go", "Notepad": "Save note",
          "Document": "Add section", "Spreadsheet": "Calculate",
          "Terminal": "Run", "Files": "Create file",
          "Media": "Play frame"}
tk.Button(root, text=LABELS[program],
          font=("DejaVu Sans", 19, "bold"), command=act).place(
              x=36, y=250, width=220, height=64)
persist()
root.mainloop()
'''

INPUTS = {
    "Browser": ["phoenix.example/research", "phoenix.example/news"],
    "Notepad": ["call supplier about stock", "meeting notes ready"],
    "Document": ["Swarm report opening", "Results and next steps"],
    "Spreadsheet": ["12 30 8", "100 250 50"],
    "Terminal": ["echo swarm terminal works", "pwd; ls"],
    "Files": ["invoice_a.txt", "photo_list.txt"],
    "Media": ["opening scene caption", "product close up caption"],
}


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
    canvas = Image.new("RGB", (CANVAS_W, CANVAS_H), (10, 12, 20))
    draw = ImageDraw.Draw(canvas)
    draw.text((18, 12), "PHOENIX SWARM  7 agents  7 different "
              "programs  isolated jobs", font=font(24),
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
                                  PROGRAMS[index].upper(),
                                  worker.cursor.color_name.upper()),
                  font=font(18), fill=(255, 255, 255))
    x0, y0 = 3 * PANEL_W, 54 + (PANEL_H + HEAD)
    draw.rectangle([x0, y0, x0 + PANEL_W, y0 + HEAD + PANEL_H],
                   fill=(17, 24, 39))
    draw.text((x0 + 24, y0 + 16), "MAIN PHOENIX", font=font(24),
              fill=(250, 204, 21))
    draw.text((x0 + 24, y0 + 52), "coordinator  reserve pool",
              font=font(16), fill=(255, 255, 255))
    for i, worker in enumerate(workers):
        yy = y0 + 84 + i * 26
        sprite = render_cursor(40, "working",
                               color=worker.cursor.color_name,
                               badge_text=worker.cursor.badge_text)
        canvas.paste(sprite, (x0 + 24, yy - 6), sprite)
        draw.text((x0 + 76, yy + 2),
                  "%s  %s" % (worker.worker_id.upper(),
                              PROGRAMS[i]),
                  font=font(19), fill=worker.cursor.color)
    return canvas


SPRITES = [render_cursor(54, "working", color=name,
                         badge_text=name[0].upper())
           for name in COLOR_NAMES]


def composite(swarm, background, panels):
    canvas = background.copy()
    workers = list(swarm.workers.values())
    positions = []
    for index, worker in enumerate(workers):
        col, row = index % 4, index // 4
        x0, y0 = col * PANEL_W, 54 + row * (PANEL_H + HEAD)
        if panels[index] is not None:
            canvas.paste(panels[index], (x0, y0 + HEAD))
        px, py = worker.cursor.advance()
        cx = x0 + int(px / swarm.width * PANEL_W)
        cy = y0 + HEAD + int(py / swarm.height * PANEL_H)
        positions.append((cx, cy))
        sprite = SPRITES[index]
        hx, hy = hotspot_offset(54, 0.16)
        canvas.paste(sprite, (cx - hx, cy - hy), sprite)
    return canvas, positions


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

    swarm = PhoenixSwarm(str(BASE), size=7, width=900, height=620)
    started = time.time()
    try:
        state = swarm.start()
        assert state["reserve"] == 7, state
        for worker in swarm.workers.values():
            (worker.environment.home / "app.py").write_text(APP)

        def make_task(index):
            def run(worker):
                env = worker.environment
                order = list(swarm.workers).index(worker.worker_id)
                program = PROGRAMS[order]
                inputs = INPUTS[program]
                env.launch(["python3", str(env.home / "app.py"),
                            program, COLOURS[order], worker.worker_id,
                            worker.cursor.color_name])
                wait_window(env, program)
                env.focus_window(program)
                for round_no in range(1, ROUNDS + 1):
                    waypoints = [(80 + ((s + round_no) % 8) * 92,
                                  110 + ((s + round_no) % 3) * 92)
                                 for s in range(8)]
                    worker.cursor.move_through(waypoints,
                                               duration=4.2)
                    time.sleep(4.25)
                    worker.cursor.move_to(300, 206, duration=0.6)
                    time.sleep(0.63)
                    env.click(300, 206)
                    worker.cursor.click(300, 206)
                    time.sleep(0.18)
                    text = inputs[(round_no - 1) % len(inputs)]
                    if program == "Files":
                        text = "round_%02d_%s" % (round_no, text)
                    elif program not in ("Browser", "Spreadsheet",
                                         "Terminal"):
                        text = "%s %d" % (text, round_no)
                    env.type_text(text)
                    time.sleep(0.18)
                    env.clipboard_set(worker.worker_id + " " +
                                      program + " clipboard only")
                    worker.cursor.move_to(146, 342, duration=0.6)
                    time.sleep(0.63)
                    env.click(146, 342)
                    worker.cursor.click(146, 342)
                    time.sleep(0.3)
                deadline = time.time() + 20
                data = {}
                while time.time() < deadline:
                    path = env.home / "state.json"
                    if path.exists():
                        data = json.loads(path.read_text())
                        if data.get("actions", 0) >= ROUNDS:
                            break
                    time.sleep(0.15)
                else:
                    raise RuntimeError("actions never landed " +
                                       program)
                artifact = env.home / data["artifact"]
                assert artifact.exists(), artifact
                if artifact.is_dir():
                    artifact_files = sorted(
                        p.name for p in artifact.iterdir())
                    assert len(artifact_files) == ROUNDS
                else:
                    artifact_files = [artifact.name]
                    assert artifact.stat().st_size > 0
                shot = env.observe()
                return {"program": program, "job": JOBS[program],
                        "state": data,
                        "clipboard": env.clipboard_get(),
                        "artifact_files": artifact_files,
                        "windows": [w.get("title", "")
                                    for w in shot["windows"]],
                        "display": env.display_name}
            return run

        background = static_background(swarm)
        panels = [None] * 7
        recording = {"on": True, "count": 0, "stamps": [],
                     "positions": [], "started_at": 0.0,
                     "ended_at": 0.0}

        def refresh_panels():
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
                time.sleep(0.35)

        encoder = subprocess.Popen(
            ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo",
             "-pix_fmt", "rgb24", "-s",
             "%dx%d" % (CANVAS_W, CANVAS_H), "-r", str(VIDEO_FPS),
             "-i", "-", "-c:v", "libx264", "-pix_fmt", "yuv420p",
             "-preset", "ultrafast", "-crf", "27",
             "-vf", "scale=1280:-2",
             str(OUT / "swarm_programs_proof.mp4")],
            stdin=subprocess.PIPE)

        def record():
            recording["started_at"] = time.monotonic()
            deadline = time.monotonic()
            interval = 1.0 / VIDEO_FPS
            while recording["on"]:
                frame, positions = composite(swarm, background,
                                             panels)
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
        tasks = [swarm.submit(PROGRAMS[i] + " job", make_task(i))
                 for i in range(7)]
        idle = swarm.wait_idle(timeout=240)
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
        assert [results[w]["program"] for w in
                ("atlas", "beacon", "comet", "delta", "ember",
                 "flare", "glint")] == PROGRAMS
        clips = {w: r["clipboard"] for w, r in results.items()}
        assert len(set(clips.values())) == 7, clips
        assert len({r["display"] for r in results.values()}) == 7
        assert len({r["state"]["home"]
                    for r in results.values()}) == 7
        for wid, result in results.items():
            assert result["state"]["actions"] == ROUNDS
            assert result["state"]["worker"] == wid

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
        final.save(OUT / "swarm_programs_screenshot.png")
        user_after = user_backend.cursor()
        stamps = recording["stamps"]
        intervals = [(b - a) * 1000.0
                     for a, b in zip(stamps, stamps[1:])]
        proof = {
            "workers": 7,
            "programs": {w: results[w]["program"] for w in results},
            "jobs": {w: results[w]["job"] for w in results},
            "actions_per_worker": ROUNDS,
            "artifacts": {w: results[w]["artifact_files"]
                          for w in results},
            "displays": sorted(r["display"]
                               for r in results.values()),
            "clipboards_distinct": len(set(clips.values())),
            "homes_distinct": len({r["state"]["home"]
                                   for r in results.values()}),
            "reserve_before": 7,
            "reserve_after": swarm.reserve_count(),
            "user_cursor_before": user_before,
            "user_cursor_after": user_after,
            "user_cursor_untouched": user_before == user_after,
            "elapsed_seconds": round(time.time() - started, 3),
            "video_frames": recording["count"],
            "video_fps_measured": round(
                (len(stamps) - 1) / (stamps[-1] - stamps[0]), 3),
            "frame_interval_ms_median": round(
                statistics.median(intervals), 3),
            "windows_proven": False,
            "windows_reason": "Windows PC qualification pending, "
                              "third party Windows programs unproven",
            "scope": "seven distinct program surfaces as real "
                     "separate applications in isolated VM "
                     "environments",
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
         str(OUT / "swarm_programs_proof.mp4")], text=True).strip())
    proof["video_duration_seconds"] = round(duration, 3)
    (OUT / "proof.json").write_text(json.dumps(proof, indent=2,
                                               default=str))
    assert proof["video_fps_measured"] >= 20.0, proof
    assert 45.0 <= duration <= 120.0, duration
    print("video", OUT / "swarm_programs_proof.mp4",
          "duration", duration)


if __name__ == "__main__":
    main()

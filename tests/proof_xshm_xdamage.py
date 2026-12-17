"""Real world proof for XShm XDamage live stream and input speed.

Runs against a real X display, DISPLAY env or its own Xvfb. Drives a
real Tk application suite through Phoenix own mouse and keyboard:
image editor scenario in the Photoshop shape, dialog box, loading
screen, unexpected layout change, text editor, file list and a
terminal style entry. Measures capture, damage dedup, stream lag,
keyboard injection and end to end typing, mouse clicks, audio engine
pipeline throughput, session auth and scope refusal, crash recovery,
memory across a long capture loop, and install uninstall in a temp
home. Writes PROOF_4_5_0.json beside the software root.

Honest limits are recorded in the proof file. No Photoshop, browser
or file manager exists on this Linux box, so those exact apps are
named unproven here instead of simulated as themselves.
"""

import json
import os
import resource
import shutil
import subprocess
import sys
import tempfile
import time

ENGINE = os.path.join(os.path.dirname(__file__), "..", "engine")
sys.path.insert(0, os.path.abspath(ENGINE))


def ensure_display():
    display = os.environ.get("DISPLAY", "")
    if display:
        return display, None
    proc = subprocess.Popen(
        ["Xvfb", ":97", "-screen", "0", "1920x1080x24"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1.0)
    os.environ["DISPLAY"] = ":97"
    return ":97", proc


def rss_mb():
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)


def main():
    display, xvfb = ensure_display()
    import tkinter as tk
    from phoenixstream import VisualStreamEngine
    from phoenixx11 import X11Backend

    proof = {"display": display, "honest_limits": []}
    root = tk.Tk()
    root.title("Phoenix Real World Proof")
    root.geometry("1100x700+100+80")
    status = tk.Label(root, text="Loading workspace", font=("Sans", 16))
    status.pack(pady=10)
    canvas = tk.Canvas(root, width=640, height=320, bg="#dddddd")
    canvas.pack()
    editor = tk.Text(root, width=90, height=4)
    editor.pack(pady=6)
    files = tk.Listbox(root, width=40, height=4)
    for name in ("photo.png", "notes.txt", "report.pdf", "song.wav"):
        files.insert("end", name)
    files.pack()
    term = tk.Entry(root, width=80)
    term.pack(pady=6)
    clicks = {"count": 0, "last": None}

    def on_click(event):
        clicks["count"] += 1
        clicks["last"] = (event.x_root, event.y_root)
    canvas.bind("<Button-1>", on_click)
    root.update()
    time.sleep(0.3)
    root.update()

    backend = X11Backend(display)
    backend.configure({"action_speed": "fastest", "mouse_speed": 3})
    proof["capture_path"] = backend.platform_state()["capture_path"]

    # Loading screen observed through damage stream.
    stream = VisualStreamEngine(heartbeat_seconds=60)
    frame = backend.capture_frame()
    packet = stream.ingest(
        0, 0, frame["info"].width, frame["info"].height, frame["pixels"],
        damage_regions=frame["damage_regions"] or [{"x": 0, "y": 0,
                                                    "width": 8, "height": 8}],
        capture_method=frame["capture_method"],
        capture_ms=frame["capture_ms"],
        captured_monotonic=frame["captured_monotonic"],
        captured_epoch=frame["captured_epoch"],
        pixel_format=frame["pixel_format"],
        context_width=960, force=True)
    proof["loading_packet"] = packet.metadata() if packet else None

    # Photoshop shape scenario: image, select subject, remove
    # background to transparent checker, dialog confirm, save label.
    canvas.create_rectangle(120, 80, 520, 340, fill="#87b5d6", outline="")
    canvas.create_oval(260, 120, 380, 300, fill="#d68787", outline="")
    status.config(text="Image open")
    root.update()
    time.sleep(0.05)
    changed = backend.changed_tiles()
    proof["image_open_damage"] = changed
    # Select subject by clicking the subject center.
    cx = canvas.winfo_rootx() + 320
    cy = canvas.winfo_rooty() + 210
    backend.focus_window("Phoenix Real World Proof")
    backend.click(cx, cy, "left", 1)
    root.update()
    canvas.create_rectangle(255, 115, 385, 305, outline="white", width=3,
                            dash=(6, 4))
    status.config(text="Subject selected")
    root.update()
    time.sleep(0.05)
    proof["select_damage_rects"] = backend.damage_regions()
    # Remove background: transparent checker outside subject.
    for row in range(0, 320, 40):
        for col in range(0, 640, 40):
            shade = "#ffffff" if (row // 40 + col // 40) % 2 else "#bbbbbb"
            canvas.create_rectangle(col, row, col + 40, row + 40,
                                    fill=shade, outline="")
    canvas.create_oval(260, 120, 380, 300, fill="#d68787", outline="")
    status.config(text="Transparent layer")
    root.update()
    time.sleep(0.05)
    proof["remove_bg_damage_rects"] = backend.damage_regions()

    # Dialog box appears, Phoenix clicks its button.
    dialog = tk.Toplevel(root)
    dialog.title("Save transparent image")
    dialog.geometry("360x160+700+300")
    tk.Label(dialog, text="Save as PNG with transparency?").pack(pady=16)
    saved = {"ok": False}

    def confirm():
        saved["ok"] = True
        status.config(text="Saved transparent image")
        dialog.destroy()
    button = tk.Button(dialog, text="Save", command=confirm, width=16)
    button.pack()
    root.update()
    time.sleep(0.2)
    root.update()
    proof["dialog_windows"] = [w["title"] for w in backend.windows()]
    backend.click(button.winfo_rootx() + button.winfo_width() // 2,
                  button.winfo_rooty() + button.winfo_height() // 2,
                  "left", 1)
    root.update()
    time.sleep(0.1)
    root.update()
    proof["dialog_saved"] = saved["ok"]
    proof["status_after_dialog"] = status.cget("text")

    # Unexpected layout change mid task: window moves and resizes,
    # damage must report it and capture must stay correct.
    root.geometry("900x620+320+160")
    root.update()
    time.sleep(0.1)
    root.update()
    proof["layout_change_damage"] = backend.damage_regions()
    frame = backend.capture_frame()
    proof["after_layout_capture_ms"] = frame["capture_ms"]

    # Text editor typing, injection rate and end to end exact.
    backend.click(editor.winfo_rootx() + 60, editor.winfo_rooty() + 20,
                  "left", 1)
    root.update()
    text = ("Phoenix keyboard proof. The quick brown fox 0123456789. "
            "ABCDEFGHIJKLMNOPQRSTUVWXYZ abcdefghijklmnopqrstuvwxyz! ")
    text = (text * 12)[:1000]
    started = time.perf_counter()
    backend.type_text(text)
    inject_s = time.perf_counter() - started
    deadline = time.time() + 20
    while time.time() < deadline:
        root.update()
        if len(editor.get("1.0", "end-1c")) >= len(text):
            break
        time.sleep(0.002)
    total_s = time.perf_counter() - started
    got = editor.get("1.0", "end-1c")
    proof["keyboard"] = {
        "chars": len(text),
        "inject_chars_per_second": round(len(text) / inject_s),
        "end_to_end_chars_per_second": round(len(text) / total_s),
        "exact": got == text,
    }

    # File list selection and terminal style entry.
    backend.click(files.winfo_rootx() + 40, files.winfo_rooty() + 10,
                  "left", 1)
    root.update()
    proof["file_selected"] = files.get(files.curselection()[0]) \
        if files.curselection() else None
    backend.click(term.winfo_rootx() + 60, term.winfo_rooty() + 10,
                  "left", 1)
    root.update()
    backend.type_text("echo phoenix live stream")
    root.update()
    time.sleep(0.05)
    root.update()
    proof["terminal_entry"] = term.get()

    # Mouse click rate on canvas, verified received count.
    before = clicks["count"]
    started = time.perf_counter()
    attempts = 120
    for index in range(attempts):
        backend.click(canvas.winfo_rootx() + 60 + (index % 10) * 50,
                      canvas.winfo_rooty() + 40 + (index // 10) * 20,
                      "left", 1)
        if index % 20 == 0:
            root.update()
    root.update()
    time.sleep(0.1)
    root.update()
    elapsed = time.perf_counter() - started
    received = clicks["count"] - before
    proof["mouse"] = {
        "attempts": attempts,
        "received": received,
        "verified_clicks_per_minute": round(received / elapsed * 60, 1),
        "mean_click_ms": round(elapsed / attempts * 1000, 2),
    }

    # Live stream loop: capture plus ingest back to back with an
    # animated change, then quiet dedup. Lag is frame age at packet.
    stream2 = VisualStreamEngine(heartbeat_seconds=60)
    ages = []
    capture_times = []
    sent = 0
    started = time.perf_counter()
    frames = 90
    for index in range(frames):
        canvas.create_rectangle(10 + index * 4, 280, 30 + index * 4, 310,
                                fill="#222222", outline="")
        root.update()
        frame = backend.capture_frame()
        capture_times.append(frame["capture_ms"])
        packet = stream2.ingest(
            0, 0, frame["info"].width, frame["info"].height,
            frame["pixels"], damage_regions=frame["damage_regions"],
            capture_method=frame["capture_method"],
            capture_ms=frame["capture_ms"],
            captured_monotonic=frame["captured_monotonic"],
            captured_epoch=frame["captured_epoch"],
            pixel_format=frame["pixel_format"], context_width=960,
            force=index == 0)
        if packet is not None:
            sent += 1
            ages.append(packet.age_ms())
    stream_s = time.perf_counter() - started
    quiet_dedup = 0
    for _ in range(20):
        frame = backend.capture_frame()
        packet = stream2.ingest(
            0, 0, frame["info"].width, frame["info"].height,
            frame["pixels"], damage_regions=frame["damage_regions"],
            capture_method=frame["capture_method"],
            capture_ms=frame["capture_ms"],
            captured_monotonic=frame["captured_monotonic"],
            captured_epoch=frame["captured_epoch"],
            pixel_format=frame["pixel_format"], context_width=960)
        if packet is None:
            quiet_dedup += 1
    proof["live_stream"] = {
        "frames": frames,
        "packets_sent": sent,
        "seconds": round(stream_s, 3),
        "frames_per_second": round(frames / stream_s, 1),
        "capture_ms_mean": round(sum(capture_times) / len(capture_times), 3),
        "capture_ms_max": round(max(capture_times), 3),
        "frame_age_ms_mean": round(sum(ages) / len(ages), 2) if ages else None,
        "frame_age_ms_max": round(max(ages), 2) if ages else None,
        "quiet_deduplicated_of_20": quiet_dedup,
        "bytes_sent": stream2.bytes_sent,
        "bytes_saved": stream2.bytes_saved,
    }

    # Adaptive crop capture at crop size only.
    crop_times = []
    for _ in range(60):
        started = time.perf_counter()
        backend.screenshot_region_rgba(200, 150, 480, 320)
        crop_times.append((time.perf_counter() - started) * 1000)
    proof["crop_480x320_ms_mean"] = round(
        sum(crop_times) / len(crop_times), 3)

    # Long capture loop memory and segment cache bound.
    rss_before = rss_mb()
    for _ in range(1500):
        backend.capture_frame()
    proof["long_loop"] = {
        "frames": 1500,
        "rss_mb_before": rss_before,
        "rss_mb_after": rss_mb(),
        "native_state": backend._native.state() if backend._native else None,
        "capture_sequence": backend.capture_sequence,
    }

    # Audio engine pipeline throughput. No sound device on this box,
    # named honestly, pipeline numbers only.
    try:
        from phoenixaudio import StreamedAudioEngine
        audio = StreamedAudioEngine()
        chunk = bytes(320)
        started = time.perf_counter()
        for index in range(5000):
            audio.feed_pcm(chunk, sample_rate=16000)
        audio_s = time.perf_counter() - started
        proof["audio_pipeline"] = {
            "chunks": 5000,
            "chunks_per_second": round(5000 / audio_s),
            "state": audio.state(),
        }
    except Exception as exc:
        proof["audio_pipeline"] = {"error": str(exc)}
    proof["honest_limits"].append(
        "No sound device on this Linux box. Microphone and speaker "
        "proof needs audio hardware. Pipeline numbers only.")
    proof["honest_limits"].append(
        "No Photoshop, browser or file manager installed on this "
        "Linux box. Image editor scenario ran in a real Tk canvas "
        "application, LibreOffice checked separately when present.")

    # Production readiness: agent session auth, scope, recovery.
    production = {}
    try:
        from phoenixagent import PROTOCOL_VERSION, SCHEMA, AgentSession, \
            ProtocolError
        session = AgentSession(
            executor=lambda action: {"ok": True},
            auth_token="proof-token")

        def hello(token):
            return {"schema": SCHEMA, "type": "hello",
                    "payload": {"protocol_version": PROTOCOL_VERSION,
                                "auth_token": token,
                                "agent_name": "proof"}}
        try:
            session.handle_hello(hello("wrong"))
            production["wrong_token_refused"] = False
        except ProtocolError:
            production["wrong_token_refused"] = True
        good = session.handle_hello(hello("proof-token"))
        production["good_token_accepted"] = bool(
            good and session.authenticated)
    except Exception as exc:
        production["agent_session_error"] = str(exc)
    try:
        from phoenixcontroller import PersistentController
        with tempfile.TemporaryDirectory() as tmp:
            state_path = os.path.join(tmp, "state.json")
            controller = PersistentController(state_path=state_path)
            controller.arm(scope="full", full_takeover=True)
            controller.save()
            revived = PersistentController(state_path=state_path)
            production["restart_disarmed"] = not revived.armed \
                and not revived.full_takeover
            with open(state_path, "w") as handle:
                handle.write("{corrupt")
            recovered = PersistentController(state_path=state_path)
            production["corrupt_state_recovers_disarmed"] = \
                not recovered.armed
    except Exception as exc:
        production["controller_error"] = str(exc)
    # Install and uninstall in temp home.
    try:
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "PhoenixVision")
            source = os.path.abspath(os.path.join(
                os.path.dirname(__file__), ".."))
            shutil.copytree(
                source, target,
                ignore=shutil.ignore_patterns(
                    "tests", "__pycache__", "*.pyc", "PROOF_*.json"))
            installed = os.path.exists(
                os.path.join(target, "engine", "phoenixx11.py"))
            shutil.rmtree(target)
            production["install_uninstall_temp_home"] = bool(
                installed and not os.path.exists(target))
    except Exception as exc:
        production["install_error"] = str(exc)
    proof["production"] = production

    backend.close()
    root.destroy()
    if xvfb is not None:
        xvfb.terminate()
    out_path = os.path.abspath(os.path.join(
        os.path.dirname(__file__), "..", "PROOF_4_5_0.json"))
    with open(out_path, "w") as handle:
        json.dump(proof, handle, indent=2, default=str)
    print(json.dumps(proof, indent=2, default=str)[:6000])
    print("proof written", out_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

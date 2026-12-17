"""Direct transport and integrated loop proof, version 4.6.0.

Real Tk application suite on a real X display, driven only through
the direct binary Muse session transport. No HTTP polling, no tool
file exchange, no base64 image turns. Measures, separately and
honestly: capture, encode, transport push frame age, live visual
frames a second, decision function time in this proof, action round
trip, executor elapsed, settle verification wait, audio observation
push, interrupt, stale generation refusal, OSWorld style task
completion, mouse clicks a minute through the full loop, keyboard
through the full loop.

The decision function here is a small deterministic chooser standing
in for Muse reasoning so transport and body speed can be isolated.
Model inference time is not measured in this box and is never
claimed. What changed is that observations and actions now travel
on one persistent binary connection, so model decision is the only
remaining term instead of tool file delay.
"""

import json
import os
import statistics
import subprocess
import sys
import threading
import time

ENGINE = os.path.join(os.path.dirname(__file__), "..", "engine")
sys.path.insert(0, os.path.abspath(ENGINE))
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def ensure_display():
    display = os.environ.get("DISPLAY", "")
    if display:
        return display, None
    proc = subprocess.Popen(
        ["Xvfb", ":96", "-screen", "0", "1920x1080x24"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1.0)
    os.environ["DISPLAY"] = ":96"
    return ":96", proc


def stats(values):
    if not values:
        return {"count": 0}
    ordered = sorted(values)
    return {
        "count": len(values),
        "mean_ms": round(statistics.mean(values), 3),
        "median_ms": round(statistics.median(values), 3),
        "p95_ms": round(ordered[min(len(ordered) - 1,
                                     int(len(ordered) * 0.95))], 3),
        "max_ms": round(max(values), 3),
    }


def main():
    display, xvfb = ensure_display()
    import tkinter as tk
    from phoenixvision import BridgeState
    from phoenixx11 import X11Backend
    from phoenixtransport import DirectTransportClient

    proof = {"version": "4.6.0", "display": display,
             "honest_limits": [
                 "Decision function in this proof is deterministic and "
                 "stands in for Muse reasoning to isolate transport "
                 "and body speed. Model inference time is not "
                 "measured in this box.",
                 "No sound device on this Linux box. Audio observation "
                 "push is measured with PCM chunks through the "
                 "transport. Microphone and speaker hardware remain "
                 "unproven here.",
                 "No Photoshop, browser or file manager installed "
                 "here. The Tk suite is the Photoshop shape scenario, "
                 "named as such.",
                 "Windows PC unproven until Zenas gives the go.",
             ]}

    root = tk.Tk()
    root.title("Loading workspace")
    root.geometry("1100x760+100+80")
    status = tk.Label(root, text="Loading workspace", font=("Sans", 16))
    status.pack(pady=8)
    canvas = tk.Canvas(root, width=640, height=300, bg="#dddddd")
    canvas.pack()
    canvas.create_rectangle(120, 60, 520, 280, fill="#87b5d6", outline="")
    canvas.create_oval(260, 90, 380, 260, fill="#d68787", outline="")
    mover = canvas.create_rectangle(10, 10, 60, 40, fill="#222222")

    def set_status(text):
        status.config(text=text)
        root.title(text)

    buttons = {}

    def make_button(text, command):
        button = tk.Button(root, text=text, command=command, width=22)
        button.pack(side="left", padx=6, pady=6)
        buttons[text] = button
        return button

    def do_select():
        set_status("Subject selected")

    def do_remove():
        set_status("Loading remove background")
        root.after(800, lambda: set_status("Transparent layer"))

    def do_save():
        dialog = tk.Toplevel(root)
        dialog.title("Save transparent image")
        dialog.geometry("360x160+720+320")
        tk.Label(dialog, text="Save as PNG with transparency?").pack(pady=14)

        def confirm():
            set_status("Saved transparent image")
            dialog.destroy()
        save_button = tk.Button(dialog, text="Save", command=confirm,
                                width=16)
        save_button.pack()
        buttons["SaveConfirm"] = save_button

    make_button("Select subject", do_select)
    make_button("Remove background", do_remove)
    make_button("Save image", do_save)
    editor = tk.Text(root, width=90, height=4)
    editor.pack(pady=6)
    files = tk.Listbox(root, width=40, height=4)
    for name in ("photo.png", "notes.txt", "report.pdf", "song.wav"):
        files.insert("end", name)
    files.pack()
    term = tk.Entry(root, width=80)
    term.pack(pady=6)
    clicks = {"count": 0}
    canvas.bind("<Button-1>",
                lambda event: clicks.__setitem__(
                    "count", clicks["count"] + 1))
    root.update()
    time.sleep(0.3)
    root.update()
    set_status("Image open")
    root.update()

    backend = X11Backend(display)
    backend.configure({"action_speed": "fastest", "mouse_speed": 3})
    state = BridgeState(backend=backend, token="proof-token")
    state.arm(15, "direct transport proof", scope="full")
    state.update_settings({"stream_fps": 30, "context_width": 960,
                           "stream_quality": 62,
                           "action_speed": "fastest", "mouse_speed": 3,
                           "typing_speed": 4})
    transport = state.start_transport(port=0)
    proof["transport_start"] = transport
    client = DirectTransportClient(port=state.transport_server.port,
                                   auth_token="proof-token")
    results = {}
    errors = []

    geometry = {}

    def refresh_geometry():
        widgets = dict(buttons)
        widgets.update({"editor": editor, "files": files,
                        "term": term, "canvas": canvas})
        for name, widget in widgets.items():
            try:
                geometry[name] = (
                    widget.winfo_rootx() + widget.winfo_width() // 2,
                    widget.winfo_rooty() + widget.winfo_height() // 2,
                    widget.winfo_rootx(), widget.winfo_rooty())
            except Exception:
                pass

    def center(name):
        entry = geometry[name]
        return entry[0], entry[1]

    def worker():
        try:
            run_tasks()
        except Exception as exc:  # recorded, never hidden
            import traceback
            errors.append(traceback.format_exc())
            results["error"] = str(exc)

    def run_tasks():
        welcome = client.connect()
        results["welcome_error"] = welcome.get("error")
        results["ping_rtt_ms"] = [client.ping() for _ in range(20)]

        # Live visual stream: animation runs on the Tk side while
        # this thread records pushed frame age and rate.
        results["stream_ready"] = True
        frame_ages = []
        capture_ms = []
        encode_ms = []
        phases = {}
        last_sequence = 0
        stream_started = time.perf_counter()
        while time.perf_counter() - stream_started < 5.0:
            frame = client.wait_screen(after_sequence=last_sequence,
                                       timeout=2.0)
            if frame is None:
                continue
            header = frame["header"]
            last_sequence = int(header.get("sequence", last_sequence))
            frame_ages.append(frame["frame_age_ms"])
            capture_ms.append(float(header.get("capture_ms", 0)))
            encode_ms.append(float(header.get("encode_ms", 0)))
            phases[header.get("phase", "?")] = \
                phases.get(header.get("phase", "?"), 0) + 1
        stream_s = time.perf_counter() - stream_started
        results["live_visual"] = {
            "seconds": round(stream_s, 3),
            "frames_received": len(frame_ages),
            "frames_per_second": round(len(frame_ages) / stream_s, 2),
            "frame_age": stats(frame_ages),
            "frame_age_under_50ms_share": round(
                sum(1 for age in frame_ages if age < 50)
                / max(1, len(frame_ages)), 3),
            "capture": stats(capture_ms),
            "encode": stats(encode_ms),
            "phases": phases,
        }

        # Integrated loop tasks. Decision function chooses the next
        # action from the latest observation, timed separately.
        steps = []

        def decide_and_act(name, action, expect_label=""):
            frame = client.latest_screen
            decision_started = time.perf_counter()
            chosen = dict(action)
            if expect_label:
                chosen["expect_label"] = expect_label
            decision_ms = (time.perf_counter() - decision_started) * 1000
            outcome = client.submit_action(chosen, task_id=name)
            payload = outcome["result"].get("payload", {})
            verification = payload.get("verification", {})
            steps.append({
                "task": name, "action": action["type"],
                "decision_ms": round(decision_ms, 3),
                "transport_round_trip_ms": outcome["round_trip_ms"],
                "executor_elapsed_ms": payload.get("elapsed_ms"),
                "verified": verification.get("verified"),
                "settle_waited_ms": verification.get("waited_ms"),
                "settle_polls": verification.get("polls"),
                "observed_frame_age_ms":
                    frame["frame_age_ms"] if frame else None,
            })
            return verification

        tasks_started = time.perf_counter()
        x, y = center("Select subject")
        decide_and_act("photoshop_select",
                       {"type": "click", "x": x, "y": y},
                       expect_label="Subject selected")
        x, y = center("Remove background")
        decide_and_act("photoshop_remove_loading_settle",
                       {"type": "click", "x": x, "y": y},
                       expect_label="Transparent layer")
        results["layout_move_requested"] = True
        time.sleep(0.4)  # main thread moves the window
        x, y = center("Save image")
        decide_and_act("photoshop_save_after_layout_change",
                       {"type": "click", "x": x, "y": y},
                       expect_label="Save transparent image")
        time.sleep(0.3)
        x, y = center("SaveConfirm")
        decide_and_act("dialog_save_confirm",
                       {"type": "click", "x": x, "y": y},
                       expect_label="Saved transparent image")

        x, y = center("editor")
        decide_and_act("editor_focus", {"type": "click", "x": x, "y": y})
        text = ("Phoenix direct transport proof. "
                "The quick brown fox 0123456789. ")
        decide_and_act("editor_type",
                       {"type": "type_text", "text": text})
        results["editor_expected"] = text

        x = geometry["files"][2] + 40
        y = geometry["files"][3] + 10
        decide_and_act("file_list_select",
                       {"type": "click", "x": x, "y": y})

        x, y = center("term")
        decide_and_act("terminal_focus", {"type": "click", "x": x, "y": y})
        decide_and_act("terminal_type",
                       {"type": "type_text",
                        "text": "echo phoenix direct"})

        # Interrupt and supersede, then stale generation refusal.
        client.interrupt("direction change", supersede=True,
                         new_task_id="superseded_task")
        time.sleep(0.1)
        x, y = center("canvas")
        decide_and_act("superseded_task",
                       {"type": "click", "x": x, "y": y})
        stale_message = {
            "schema": "phoenix.agent/1", "type": "submit_action",
            "session_id": client.session_id,
            "sequence": client._next_sequence(),
            "task_id": "old_task",
            "generation": max(0, client.generation - 1),
            "payload": {"action_id": "stale_probe",
                        "action": {"type": "click", "x": 5, "y": 5}},
        }
        waiter = threading.Event()
        with client._lock:
            client._waiters["stale_probe"] = waiter
        client._send("submit_action", stale_message)
        waiter.wait(3)
        with client._lock:
            stale_result = client._results.pop("stale_probe", {})
        results["stale_generation_refused"] = (
            stale_result.get("payload", {}).get("code")
            == "stale_generation")

        # Audio observation push, binary PCM, no base64.
        pcm = b"\x00\x10" * 8000
        audio_started = time.perf_counter()
        state.transport_server.push_audio(
            {"sample_rate": 16000, "channels": 1, "format": "pcm16",
             "captured_monotonic_ns": time.monotonic_ns()}, pcm)
        deadline = time.monotonic() + 3
        while client.latest_audio is None and time.monotonic() < deadline:
            time.sleep(0.001)
        results["audio_observation"] = {
            "received": client.latest_audio is not None,
            "pcm_bytes": len(client.latest_audio["payload"])
            if client.latest_audio else 0,
            "push_to_receive_ms": round(
                (time.perf_counter() - audio_started) * 1000, 3),
        }
        # Transcript observation push.
        session = state.agent()
        message = session.publish_transcript(
            "open photoshop select the subject", partial=True,
            stable_text="open photoshop")
        state.transport_server.push_message(message)
        deadline = time.monotonic() + 3
        while not client.transcripts and time.monotonic() < deadline:
            time.sleep(0.001)
        results["transcript_observation_received"] = bool(client.transcripts)

        results["tasks"] = {
            "steps": steps,
            "task_wall_seconds": round(
                time.perf_counter() - tasks_started, 3),
            "verified_steps": sum(1 for s in steps if s["verified"]),
            "total_steps": len(steps),
            "round_trip": stats([s["transport_round_trip_ms"]
                                 for s in steps]),
            "decision": stats([s["decision_ms"] for s in steps]),
        }

        # Mouse clicks a minute through the full integrated loop.
        before = clicks["count"]
        attempts = 120
        started = time.perf_counter()
        cx, cy = center("canvas")
        for index in range(attempts):
            client.submit_action(
                {"type": "click",
                 "x": cx - 250 + (index % 10) * 50,
                 "y": cy - 100 + (index // 10) * 18},
                task_id="click_rate")
        elapsed = time.perf_counter() - started
        time.sleep(0.2)
        results["click_rate_integrated"] = {
            "attempted": attempts,
            "received": clicks["count"] - before,
            "seconds": round(elapsed, 3),
            "verified_clicks_per_minute": round(
                (clicks["count"] - before) / elapsed * 60, 1),
        }

        # Keyboard through the full loop, exact receipt checked by
        # the main thread after the worker finishes.
        x, y = center("editor")
        client.submit_action({"type": "click", "x": x, "y": y},
                             task_id="keyboard_rate")
        long_text = ("Phoenix keyboard direct transport 0123456789 "
                     "abcdefghijklmnopqrstuvwxyz. " * 20)[:1000]
        started = time.perf_counter()
        client.submit_action({"type": "type_text", "text": long_text},
                             task_id="keyboard_rate", timeout=60)
        results["keyboard_integrated"] = {
            "chars": len(long_text),
            "submit_seconds": round(time.perf_counter() - started, 3),
            "expected_suffix": long_text[-60:],
        }
        results["done"] = True

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()

    # Main thread pumps Tk and animates during the stream window so
    # damage flows continuously, then moves the window mid task.
    animation_started = time.time()
    layout_moved = False
    refresh_geometry()
    while not results.get("done") and not errors:
        root.update()
        refresh_geometry()
        if results.get("stream_ready") and \
                time.time() - animation_started < 8:
            offset = int((time.time() * 240) % 560)
            canvas.coords(mover, 10 + offset, 10, 60 + offset, 40)
        if results.get("layout_move_requested") and not layout_moved:
            root.geometry("1000x720+260+140")
            layout_moved = True
            root.update()
        time.sleep(0.004)
        if time.time() - animation_started > 90:
            errors.append("proof timeout")
            break
    root.update()
    time.sleep(0.3)
    root.update()

    # Context frame loop, large damage path: capture plus stride
    # downscale plus JPEG encode, measured end to end.
    from phoenixstream import VisualStreamEngine
    context_engine = VisualStreamEngine(heartbeat_seconds=60)
    context_ages = []
    context_encode = []
    context_started = time.perf_counter()
    for _ in range(30):
        frame = backend.capture_frame()
        info = frame["info"]
        packet = context_engine.ingest(
            info.origin_x, info.origin_y, info.width, info.height,
            frame["pixels"], context_width=960, quality=62, force=True,
            damage_regions=[{"x": 0, "y": 0, "width": info.width,
                             "height": info.height}],
            capture_method=frame["capture_method"],
            capture_ms=frame["capture_ms"],
            captured_monotonic=frame["captured_monotonic"],
            captured_epoch=frame["captured_epoch"],
            pixel_format=frame["pixel_format"])
        if packet is not None:
            context_ages.append(packet.age_ms())
            context_encode.append(packet.encode_ms)
    context_s = time.perf_counter() - context_started
    results["context_frame_loop"] = {
        "frames": len(context_ages),
        "frames_per_second": round(len(context_ages) / context_s, 2),
        "frame_age": stats(context_ages),
        "encode": stats(context_encode),
        "width": 960,
    }
    proof["results"] = results
    proof["errors"] = errors
    proof["editor_text_exact_suffix"] = editor.get(
        "1.0", "end-1c").endswith(
        results.get("keyboard_integrated", {}).get("expected_suffix", "?"))
    proof["editor_contains_task_text"] = \
        results.get("editor_expected", "?") in editor.get("1.0", "end-1c")
    proof["file_selected"] = files.get(files.curselection()[0]) \
        if files.curselection() else None
    proof["terminal_entry"] = term.get()
    proof["final_status"] = status.cget("text")
    proof["transport_state"] = state.transport_server.state()
    proof["visual_stream_state"] = state.visual_engine.state()
    client.close()
    state.transport_server.stop()
    root.destroy()
    if xvfb is not None:
        xvfb.terminate()

    out_path = os.path.join(ROOT, "PROOF_4_6_0.json")
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(proof, handle, indent=2, default=str)
    print(json.dumps({
        "live_visual": results.get("live_visual"),
        "context_frame_loop": results.get("context_frame_loop"),
        "ping_rtt": stats(results.get("ping_rtt_ms", [])),
        "tasks": {k: v for k, v in results.get("tasks", {}).items()
                  if k != "steps"},
        "steps": results.get("tasks", {}).get("steps"),
        "click_rate_integrated": results.get("click_rate_integrated"),
        "keyboard_integrated": results.get("keyboard_integrated"),
        "audio_observation": results.get("audio_observation"),
        "stale_generation_refused":
            results.get("stale_generation_refused"),
        "file_selected": proof["file_selected"],
        "terminal_entry": proof["terminal_entry"],
        "editor_exact_suffix": proof["editor_text_exact_suffix"],
        "errors": errors,
    }, indent=2, default=str))
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Wake command proof against an installed Phoenix Vision DEB.

The caller starts the installed app under a real X11 display with an
isolated PHOENIX_HOME. This script holds a PersistentPhoenixSession
connection to the engine direct transport, arms locally through the
console exactly as Zenas taps Give full access, feeds real PCM plus
a final browser transcript wake command into the engine, and proves
the session decision provider receives it on the held connection,
the mouse clicks a real target window, verification lands, and a
stop phrase disarms. No chat turn sits between speech and action.
The decision provider here stands in for Phoenix reasoning in the
VM proof and returns the click Phoenix would choose for the target
button. No keyword planning ships in the product.
"""
import argparse
import base64
import json
import math
import os
import re
import struct
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

TARGET_SOURCE = r"""
import json, sys, tkinter as tk
events_path, ready_path = sys.argv[1], sys.argv[2]
root = tk.Tk()
root.title("Phoenix Session Proof Target")
root.geometry("640x420+80+60")
root.configure(bg="#101820")
state = {"clicks": 0}
def record(kind):
    with open(events_path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"kind": kind, **state}) + "\n")
def click():
    state["clicks"] += 1
    label.configure(text="WAKE COMMAND CLICKED %d" % state["clicks"],
                    bg="#16a34a", fg="white")
    record("click")
label = tk.Label(root, text="WAITING FOR PHOENIX WAKE COMMAND",
                 font=("Sans", 20, "bold"), bg="#101820", fg="white")
label.place(x=40, y=40, width=560, height=60)
button = tk.Button(root, text="Proof Button", font=("Sans", 18, "bold"),
                   command=click)
button.place(x=40, y=140, width=260, height=64)
root.update_idletasks(); root.update()
with open(ready_path, "w", encoding="utf-8") as handle:
    json.dump({"button": {
        "x": button.winfo_rootx() + button.winfo_width() // 2,
        "y": button.winfo_rooty() + button.winfo_height() // 2}}, handle)
root.lift(); root.focus_force(); record("ready")
root.mainloop()
"""


def require(condition, message):
    if not condition:
        raise SystemExit("FAIL " + message)


def wait_for(predicate, label, timeout=20.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise SystemExit("FAIL timeout waiting for " + label)


def http_json(url, payload=None, token="", csrf=""):
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    if csrf:
        headers["X-Phoenix-CSRF"] = csrf
    request = urllib.request.Request(url, data=data, headers=headers,
                                     method="POST" if data else "GET")
    with urllib.request.urlopen(request, timeout=20) as reply:
        return json.loads(reply.read())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--home", required=True)
    parser.add_argument("--installed", default="/usr/lib/phoenix-vision")
    parser.add_argument("--screenshot", default="")
    parser.add_argument("--proof-json", default="")
    parser.add_argument("--work-dir", default="/tmp/phoenix-session-proof")
    args = parser.parse_args()
    work = Path(args.work_dir)
    work.mkdir(parents=True, exist_ok=True)
    events_path = work / "target-events.jsonl"
    ready_path = work / "target-ready.json"
    for path in (events_path, ready_path):
        if path.exists():
            path.unlink()
    target = subprocess.Popen(
        [sys.executable, "-c", TARGET_SOURCE,
         str(events_path), str(ready_path)], env=dict(os.environ))
    try:
        wait_for(lambda: ready_path.exists(), "target ready")
        button = json.loads(ready_path.read_text())["button"]
        token = (Path(args.home) / "data" / "token.txt").read_text(
            encoding="utf-8-sig").strip()
        engine = "http://127.0.0.1:8765"
        console = "http://127.0.0.1:8766"
        state = http_json(engine + "/state", token=token)
        require(state.get("version") == "5.0.8",
                "engine version %r" % state.get("version"))
        require(not state.get("armed"), "engine must start disarmed")
        with urllib.request.urlopen(console + "/", timeout=15) as reply:
            html = reply.read().decode("utf-8", "replace")
        csrf = re.search(r'name="csrf"\s+content="([^"]+)"', html).group(1)
        armed = http_json(console + "/api/arm",
                          {"minutes": 30, "scope": "full",
                           "full_takeover": True,
                           "reason": "VM session proof"}, csrf=csrf)
        require(armed.get("armed"), "local arm failed %r" % armed)

        sys.path.insert(0, str(Path(args.installed) / "engine"))
        sys.path.insert(0, str(Path(args.installed) / "vendor"))
        from phoenixsession import PersistentPhoenixSession

        decisions = []

        def provider(event):
            decisions.append({
                "command": event["command"],
                "frame_sequence": event["frame"]["sequence"],
                "frame_age_ms": event["frame"]["age_ms"],
                "audio_bytes": len(event["audio"]["pcm"])})
            return [{"type": "click", "x": button["x"], "y": button["y"]}]

        session = PersistentPhoenixSession(
            provider, port=8767, auth_token=token,
            heartbeat_seconds=0.5,
            journal_path=str(work / "session-journal.jsonl"))
        thread = session.start_background()
        try:
            wait_for(lambda: session.state()["connected"],
                     "session connected")
            wait_for(lambda: session.state()["metrics"]["frames"] >= 1,
                     "frame lane")
            samples = [int(9000 * math.sin(i / 8.0)) for i in range(3200)]
            pcm = struct.pack("<%dh" % len(samples), *samples)
            http_json(engine + "/microphone/browser", {
                "pcm_base64": base64.b64encode(pcm).decode(),
                "sample_rate": 16000, "channels": 1,
                "permission": "granted",
                "device_label": "VM proof microphone"}, token=token)
            spoken_at = time.time()
            http_json(engine + "/microphone/transcript", {
                "available": True, "status": "listening",
                "final_text": "Phoenix open the browser please",
                "device_label": "VM proof microphone"}, token=token)
            wait_for(lambda: session.state()["metrics"]
                     ["actions_verified"] >= 1, "wake action verified")
            wait_for(lambda: session.state()["metrics"]
                     ["verifications"] >= 1, "verification lane")
            wait_for(lambda: events_path.exists()
                     and '"clicks": 1' in events_path.read_text(),
                     "target click")
            action_ms = round((time.time() - spoken_at) * 1000, 1)
            screenshot_bytes = 0
            if args.screenshot:
                request = urllib.request.Request(
                    engine + "/frame?format=png&max_width=1280",
                    headers={"Authorization": "Bearer " + token})
                with urllib.request.urlopen(request, timeout=20) as reply:
                    image = reply.read()
                require(image[:8] == b"\x89PNG\r\n\x1a\n"
                        and len(image) > 8000,
                        "screenshot is not a real desktop frame")
                Path(args.screenshot).write_bytes(image)
                screenshot_bytes = len(image)
            http_json(engine + "/microphone/transcript", {
                "available": True, "status": "listening",
                "final_text": "phoenix stop",
                "device_label": "VM proof microphone"}, token=token)
            wait_for(lambda: session.state()["metrics"]
                     ["stop_commands"] >= 1, "stop command")
            wait_for(lambda: not http_json(engine + "/state", token=token)
                     .get("armed"), "disarmed after stop")
            wait_for(lambda: session.state()["metrics"]["heartbeats"] >= 1,
                     "heartbeat")
            final = session.state()
            proof = {
                "version": "5.0.8",
                "environment": "Linux VM installed DEB Xvfb desktop",
                "connected": final["connected"],
                "chat_turn_dependency": final["chat_turn_dependency"],
                "lanes": {k: v["state"]
                          for k, v in final["lanes"].items()},
                "metrics": final["metrics"],
                "decisions": decisions,
                "spoken_to_verified_ms": action_ms,
                "target_clicks": 1,
                "screenshot_bytes": screenshot_bytes,
                "final_armed": False,
            }
            if args.proof_json:
                Path(args.proof_json).write_text(
                    json.dumps(proof, indent=2), encoding="utf-8")
            print(json.dumps(proof, indent=2))
            print("PASS installed persistent session wake command proof")
        finally:
            session.stop()
            thread.join(timeout=5)
    finally:
        target.terminate()
        try:
            target.wait(timeout=5)
        except subprocess.TimeoutExpired:
            target.kill()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

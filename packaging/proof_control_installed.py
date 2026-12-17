#!/usr/bin/env python3
"""End to end control proof against an installed Phoenix Vision DEB.

The caller starts the installed app under a real X11 display (Xvfb in
the VM) with an isolated PHOENIX_HOME. This script then drives the
exact relay path Phoenix uses: it imports the installed relay agent,
hands it worker shaped requests, and reads the acknowledgement the
agent sends back for every command. No request bypasses the relay
agent, the local console CSRF handshake, or the engine safety gate.

Sequence proved, in order:
  disarmed action refused, relay arm refused, relay settings
  refused, local arm in guide holds control, local full access
  aligns mode, stale sight refused, fresh frame, controller
  instruction acknowledgement, decision, mouse move, screenshot,
  click on a real target window, duplicate click returns its
  executed record without clicking again, keyboard navigation
  with Tab and typing, emergency stop chord disarms, local rearm,
  relay disarm acknowledgement, and a final disarmed state. The
  target window records its own click, focus and entry events,
  so success is read from the target, never from the action
  reply alone.
"""

import argparse
import asyncio
import base64
import importlib.util
import itertools
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path


TARGET_SOURCE = r"""
import json, sys, tkinter as tk
events_path, ready_path = sys.argv[1], sys.argv[2]
root = tk.Tk()
root.title("Phoenix Control Proof Target")
root.geometry("640x420+80+60")
root.configure(bg="#101820")
state = {"clicks": 0, "second_clicks": 0, "entry": "", "focus": []}

def record(kind):
    state["entry"] = entry.get()
    with open(events_path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"kind": kind, **state}) + "\n")

def first_click():
    state["clicks"] += 1
    label.configure(text="BUTTON CLICKED %d" % state["clicks"],
                    bg="#16a34a", fg="white")
    record("click")

def second_click():
    state["second_clicks"] += 1
    label.configure(text="KEYBOARD BUTTON %d" % state["second_clicks"],
                    bg="#2563eb", fg="white")
    record("second_click")

label = tk.Label(root, text="WAITING FOR PHOENIX", font=("Sans", 22, "bold"),
                 bg="#101820", fg="white")
label.place(x=40, y=30, width=560, height=50)
button = tk.Button(root, text="Proof Button", font=("Sans", 18, "bold"),
                   command=first_click)
button.place(x=40, y=110, width=260, height=64)
entry = tk.Entry(root, font=("Sans", 18))
entry.place(x=40, y=210, width=360, height=52)
second = tk.Button(root, text="Keyboard Button", font=("Sans", 16, "bold"),
                   command=second_click)
second.place(x=40, y=300, width=260, height=56)
for name, widget in (("button", button), ("entry", entry),
                     ("second", second)):
    widget.bind("<FocusIn>",
                lambda _e, n=name: (state["focus"].append(n),
                                    record("focus_" + n)))
entry.bind("<KeyRelease>", lambda _e: record("entry_key"))
root.update_idletasks()
root.update()
def centre(widget):
    return {"x": widget.winfo_rootx() + widget.winfo_width() // 2,
            "y": widget.winfo_rooty() + widget.winfo_height() // 2,
            "width": widget.winfo_width(),
            "height": widget.winfo_height()}
with open(ready_path, "w", encoding="utf-8") as handle:
    json.dump({"button": centre(button), "entry": centre(entry),
               "second": centre(second)}, handle)
root.lift()
root.focus_force()
button.focus_set()
record("ready")
root.mainloop()
"""


class ProofFailure(Exception):
    pass


def require(condition, message):
    if not condition:
        raise ProofFailure(message)


class RelayClient:
    """Worker shaped requests through the installed relay agent."""

    def __init__(self, agent_path, local_base):
        spec = importlib.util.spec_from_file_location(
            "installed_relay_agent", agent_path)
        self.agent = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.agent)
        self.local_base = local_base
        self.ids = itertools.count(1)
        self.acks = []

    def request(self, method, path, payload=None):
        request_id = "proof-%d" % next(self.ids)
        sent = []

        class Sender:
            CONTROL = 0

            async def send_json(self, item, priority=None):
                sent.append(item)

        message = {"id": request_id, "method": method, "path": path,
                   "content_type": "application/json"}
        if payload is not None:
            message["body"] = json.dumps(payload)
        asyncio.run(self.agent.handle_request(
            Sender(), self.local_base, message, asyncio.Semaphore(1)))
        require(len(sent) == 1,
                "%s %s produced %d acknowledgements" % (
                    method, path, len(sent)))
        ack = sent[0]
        require(ack.get("id") == request_id,
                "%s %s acknowledgement id %r is not %r" % (
                    method, path, ack.get("id"), request_id))
        body = ack.get("body") or ""
        parsed = None
        if ack.get("body_encoding") != "base64":
            try:
                parsed = json.loads(body)
            except ValueError:
                parsed = None
        summary = None
        if isinstance(parsed, dict):
            summary = {key: parsed.get(key) for key in (
                "ok", "error", "version", "backend", "armed",
                "armed_scope", "full_takeover", "action_count",
                "cursor", "elapsed_ms") if key in parsed}
        record = {"id": request_id, "method": method, "path": path,
                  "status": ack.get("status"), "body": summary}
        self.acks.append(record)
        return ack, parsed



class LocalConsole:
    """The local window authority Zenas taps on the computer."""

    def __init__(self, base_url):
        self.base_url = base_url.rstrip("/")
        with urllib.request.urlopen(
                self.base_url + "/", timeout=15) as reply:
            html = reply.read().decode("utf-8", "replace")
        match = re.search(r'name="csrf"\s+content="([^"]+)"', html)
        require(match is not None, "local console CSRF missing")
        self.csrf = match.group(1)

    def post(self, path, payload):
        request = urllib.request.Request(
            self.base_url + path,
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json",
                     "X-Phoenix-CSRF": self.csrf})
        try:
            with urllib.request.urlopen(request, timeout=20) as reply:
                return reply.status, json.loads(reply.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")


def fetch_screenshot(relay, label):
    """Re-observe a bad frame like the decision loop must.

    A single capture can land while the desktop repaints and return
    a mostly black image. That frame is never accepted as proof:
    fetch again, bounded, and record how many attempts it took.
    """
    image = b""
    for attempt in range(1, 7):
        ack, _body = relay.request(
            "GET", "/api/frame?format=png&max_width=1280")
        require(ack["status"] == 200
                and ack.get("body_encoding") == "base64",
                "%s acknowledgement failed: status %r" % (
                    label, ack["status"]))
        image = base64.b64decode(ack["body"])
        if image[:8] == b"\x89PNG\r\n\x1a\n" and len(image) > 12000:
            return image, attempt
        time.sleep(0.4)
    raise ProofFailure(
        "%s never returned a real desktop screenshot; last frame "
        "was %d bytes" % (label, len(image)))

def read_events(path):
    if not path.exists():
        return []
    events = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            events.append(json.loads(line))
    return events


def wait_event(path, predicate, label, timeout=10):
    deadline = time.time() + timeout
    events = []
    while time.time() < deadline:
        events = read_events(path)
        if events and predicate(events[-1], events):
            return events
        time.sleep(0.1)
    raise ProofFailure("target never reported %s; events=%r" % (
        label, events[-5:]))


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8766")
    parser.add_argument(
        "--relay-agent",
        default="/usr/lib/phoenix-vision/cloudflare/agent.py")
    parser.add_argument("--expected-version", default="")
    parser.add_argument("--screenshot", default="")
    parser.add_argument("--screenshot-after", default="")
    parser.add_argument("--proof-json", default="")
    parser.add_argument("--work-dir", default="/tmp/phoenix-control-proof")
    args = parser.parse_args(argv)

    work = Path(args.work_dir)
    work.mkdir(parents=True, exist_ok=True)
    events_path = work / "target-events.jsonl"
    ready_path = work / "target-ready.json"
    for path in (events_path, ready_path):
        if path.exists():
            path.unlink()
    target = subprocess.Popen(
        [sys.executable, "-c", TARGET_SOURCE,
         str(events_path), str(ready_path)],
        env=dict(os.environ))
    proof = {"relay_agent": args.relay_agent, "base_url": args.base_url,
             "steps": []}
    relay = RelayClient(args.relay_agent, args.base_url)
    try:
        deadline = time.time() + 15
        while not ready_path.exists():
            require(time.time() < deadline, "target window never appeared")
            require(target.poll() is None, "target window exited early")
            time.sleep(0.1)
        geometry = json.loads(ready_path.read_text(encoding="utf-8"))
        proof["target_geometry"] = geometry
        button = geometry["button"]

        def step(name, detail):
            proof["steps"].append({"name": name, **detail})
            print("PASS %s %s" % (name, json.dumps(detail, sort_keys=True)))

        # 1. Starts disarmed and refuses control.
        _ack, state = relay.request("GET", "/api/state")
        require(state and state.get("ok") is True,
                "state failed: %r" % (state,))
        if args.expected_version:
            require(state.get("version") == args.expected_version,
                    "version %r is not %r" % (
                        state.get("version"), args.expected_version))
        require(state.get("armed") is False,
                "installed app did not start disarmed")
        baseline_actions = int(state.get("action_count") or 0)
        proof["version"] = state.get("version")
        proof["backend"] = state.get("backend")
        step("starts_disarmed", {"version": state.get("version"),
                                 "backend": state.get("backend"),
                                 "cursor": state.get("cursor"),
                                 "action_count": baseline_actions})
        ack, refused = relay.request("POST", "/api/action", {
            "type": "move", "x": button["x"], "y": button["y"]})
        require(ack["status"] == 403 and refused
                and refused.get("ok") is False
                and "not armed" in str(refused.get("error", "")),
                "disarmed move was not refused by the arm gate: "
                "%r %r" % (ack, refused))
        step("disarmed_move_refused", {"status": ack["status"],
                                       "error": refused.get("error")})

        # 2. Relay arm and settings authority stay local.
        ack, refused = relay.request("POST", "/api/arm", {
            "minutes": 5, "scope": "full", "full_takeover": True,
            "reason": "relay must not arm itself"})
        require(ack["status"] in (400, 403, 404, 405),
                "relay arm was not refused: %r %r" % (ack, refused))
        step("relay_arm_refused", {"status": ack["status"]})
        ack, refused = relay.request("POST", "/api/settings", {
            "audio_mode": "drive"})
        require(ack["status"] in (400, 403, 404, 405),
                "relay settings was not refused: %r %r" % (
                    ack, refused))
        step("relay_settings_refused", {"status": ack["status"]})
        _ack, state = relay.request("GET", "/api/state")
        require(state and state.get("armed") is False,
                "relay arm attempt armed the app: %r" % (state,))

        # 3. Local arm in guide holds every mutating relay action.
        local = LocalConsole(args.base_url)
        status, armed = local.post("/api/arm", {
            "minutes": 5, "scope": "control",
            "reason": "installed DEB local guide proof"})
        require(status == 200 and armed.get("armed") is True
                and armed.get("effective_mode") == "guide",
                "local guide arm wrong: %r %r" % (status, armed))
        fetch_screenshot(relay, "guide frame")
        ack, held = relay.request("POST", "/api/action", {
            "type": "click", "x": button["x"], "y": button["y"],
            "frame_age_ms": 1})
        require(ack["status"] == 403 and held
                and "guide" in str(held.get("error", "")).lower(),
                "guide click was not held: %r %r" % (ack, held))
        step("guide_holds_relay_click",
             {"status": ack["status"], "error": held.get("error")})

        # 4. Local full access aligns mode. Stale measured sight
        # refuses even when the caller claims a fresh frame.
        status, armed = local.post("/api/arm", {
            "minutes": 5, "scope": "full", "full_takeover": True,
            "reason": "installed DEB local full access proof"})
        require(status == 200 and armed.get("armed") is True
                and armed.get("armed_scope") == "full"
                and armed.get("full_takeover") is True
                and armed.get("effective_mode") == "full_takeover",
                "local full arm wrong: %r %r" % (status, armed))
        step("local_full_access_aligned",
             {"status": status, "armed": True, "scope": "full",
              "effective_mode": armed.get("effective_mode")})
        relay.request("POST", "/api/concurrent/stop", {})
        relay.request("POST", "/api/frame_pump/stop", {})
        time.sleep(1.2)
        ack, stale = relay.request("POST", "/api/action", {
            "type": "click", "x": button["x"], "y": button["y"],
            "frame_age_ms": 1})
        require(ack["status"] == 403 and stale
                and "stale frame" in str(stale.get("error", "")),
                "stale click was not refused: %r %r" % (ack, stale))
        step("stale_frame_click_refused",
             {"status": ack["status"], "error": stale.get("error")})
        fetch_screenshot(relay, "fresh frame")
        step("fresh_frame_fetched", {"ok": True})

        # 5. Command in, decision recorded from the observed target.
        command = ("Move to the Proof Button, click it, then use "
                   "keyboard navigation")
        ack, instruction = relay.request(
            "POST", "/api/controller/instruction", {"text": command})
        require(ack["status"] == 200 and instruction
                and instruction.get("ok") is True,
                "instruction acknowledgement failed: %r %r" % (
                    ack["status"], instruction))
        decision = {"command": command,
                    "observed_target": "Proof Button",
                    "target_centre": {"x": button["x"], "y": button["y"]},
                    "plan": ["move", "screenshot", "click", "tab",
                             "type", "tab", "space"]}
        proof["decision"] = decision
        step("command_decision", decision)

        # 6. Mouse move lands exactly on the decided point.
        ack, moved = relay.request("POST", "/api/action", {
            "type": "move", "x": button["x"], "y": button["y"]})
        require(ack["status"] == 200 and moved
                and moved.get("ok") is True,
                "move failed: %r %r" % (ack["status"], moved))
        cursor = moved.get("cursor") or {}
        require(abs(cursor.get("x", -999) - button["x"]) <= 2
                and abs(cursor.get("y", -999) - button["y"]) <= 2,
                "cursor %r did not land on %r" % (cursor, button))
        require(int(moved.get("action_count") or 0) > baseline_actions,
                "action_count did not rise after move")
        step("mouse_move", {"cursor": cursor,
                            "action_count": moved.get("action_count"),
                            "elapsed_ms": moved.get("elapsed_ms")})
        _ack, state = relay.request("GET", "/api/state")
        companion = (((state or {}).get("published_controller") or {})
                     .get("health") or {}).get("cursor") or {}
        require(abs(companion.get("x", -999) - button["x"]) <= 2
                and abs(companion.get("y", -999) - button["y"]) <= 2,
                "companion cursor %r did not land on %r" % (
                    {k: companion.get(k) for k in ("state", "x", "y")},
                    button))
        step("companion_cursor_on_target",
             {"state": companion.get("state"),
              "x": companion.get("x"), "y": companion.get("y")})
        time.sleep(0.4)

        # 7. Screenshot through the relay shows the desktop after move.
        image, attempts = fetch_screenshot(relay, "frame")
        if args.screenshot:
            Path(args.screenshot).parent.mkdir(parents=True, exist_ok=True)
            Path(args.screenshot).write_bytes(image)
        step("screenshot", {"bytes": len(image), "attempts": attempts,
                            "path": args.screenshot or None})

        # 8. Click reaches the real target window.
        ack, clicked = relay.request("POST", "/api/action", {
            "type": "click", "x": button["x"], "y": button["y"],
            "button": "left", "count": 1})
        require(ack["status"] == 200 and clicked
                and clicked.get("ok") is True,
                "click failed: %r %r" % (ack["status"], clicked))
        events = wait_event(
            events_path, lambda last, _all: last.get("clicks", 0) >= 1,
            "button click")
        step("click", {"target_clicks": events[-1]["clicks"],
                       "cursor": clicked.get("cursor")})
        fetch_screenshot(relay, "duplicate frame")
        duplicate_command = {
            "type": "click", "x": button["x"], "y": button["y"],
            "button": "left", "count": 1,
            "command_id": "installed proof click one"}
        ack, first = relay.request(
            "POST", "/api/action", duplicate_command)
        require(ack["status"] == 200 and first
                and first.get("ok") is True
                and first.get("duplicate") is False,
                "command click failed: %r %r" % (ack["status"], first))
        events = wait_event(
            events_path, lambda last, _all: last.get("clicks", 0) >= 2,
            "command button click")
        clicks_before_replay = events[-1]["clicks"]
        fetch_screenshot(relay, "replay frame")
        ack, replay = relay.request(
            "POST", "/api/action", duplicate_command)
        require(ack["status"] == 200 and replay
                and replay.get("duplicate") is True
                and (replay.get("executed_record") or {}).get(
                    "status") == "executed",
                "duplicate click did not return record: %r %r" % (
                    ack["status"], replay))
        time.sleep(0.5)
        events = read_events(events_path)
        require(events[-1]["clicks"] == clicks_before_replay,
                "duplicate click clicked again: %r" % (events[-1],))
        step("duplicate_click_record_only",
             {"target_clicks": events[-1]["clicks"],
              "duplicate": True})

        # 9. Keyboard navigation: Tab to the entry, type, correct with
        # Left and Backspace, Tab to the second button, Space presses it.
        fetch_screenshot(relay, "keyboard frame")
        for keys in (["tab"],):
            ack, result = relay.request("POST", "/api/action", {
                "type": "key", "keys": keys})
            require(ack["status"] == 200 and result
                    and result.get("ok") is True,
                    "key %r failed: %r %r" % (keys, ack["status"], result))
        events = wait_event(
            events_path,
            lambda last, _all: "entry" in (last.get("focus") or []),
            "entry focus after Tab")
        step("keyboard_tab_to_entry",
             {"focus": events[-1].get("focus")})
        fetch_screenshot(relay, "typing frame")
        ack, typed = relay.request("POST", "/api/action", {
            "type": "type", "text": "phoenixx"})
        require(ack["status"] == 200 and typed
                and typed.get("ok") is True,
                "type failed: %r %r" % (ack["status"], typed))
        fetch_screenshot(relay, "correction frame")
        for keys in (["left"], ["backspace"]):
            ack, result = relay.request("POST", "/api/action", {
                "type": "key", "keys": keys})
            require(ack["status"] == 200 and result
                    and result.get("ok") is True,
                    "key %r failed: %r %r" % (keys, ack["status"], result))
        events = wait_event(
            events_path,
            lambda last, _all: last.get("entry") == "phoenix",
            "entry text phoenix after correction")
        step("keyboard_type_and_correct",
             {"entry": events[-1].get("entry")})
        fetch_screenshot(relay, "space frame")
        for keys in (["tab"], ["space"]):
            ack, result = relay.request("POST", "/api/action", {
                "type": "key", "keys": keys})
            require(ack["status"] == 200 and result
                    and result.get("ok") is True,
                    "key %r failed: %r %r" % (keys, ack["status"], result))
        events = wait_event(
            events_path,
            lambda last, _all: last.get("second_clicks", 0) >= 1,
            "second button pressed from keyboard")
        step("keyboard_tab_and_space",
             {"focus": events[-1].get("focus"),
              "second_clicks": events[-1].get("second_clicks")})
        image, attempts = fetch_screenshot(relay, "after frame")
        if args.screenshot_after:
            Path(args.screenshot_after).parent.mkdir(
                parents=True, exist_ok=True)
            Path(args.screenshot_after).write_bytes(image)
        step("screenshot_after_actions",
             {"bytes": len(image), "attempts": attempts,
              "path": args.screenshot_after or None})

        # 10. Emergency stop chord held by the user disarms the session.
        subprocess.run(
            ["xdotool", "keydown", "ctrl+alt+shift+Escape"],
            check=True, env=dict(os.environ), timeout=10)
        try:
            deadline = time.time() + 10
            state = {}
            while time.time() < deadline:
                _ack, state = relay.request("GET", "/api/state")
                if state and state.get("armed") is False:
                    break
                time.sleep(0.25)
            require(state and state.get("armed") is False,
                    "emergency stop chord did not disarm: armed=%r" % (
                        (state or {}).get("armed"),))
        finally:
            subprocess.run(
                ["xdotool", "keyup", "ctrl+alt+shift+Escape"],
                check=False, env=dict(os.environ), timeout=10)
        step("emergency_stop_disarmed", {"armed": False})
        ack, refused = relay.request("POST", "/api/action", {
            "type": "move", "x": button["x"], "y": button["y"]})
        require(ack["status"] == 403,
                "move after emergency stop was not refused: %r" % ack)
        step("post_emergency_move_refused", {"status": ack["status"]})

        # 11. Local rearm, then explicit disarm acknowledgement.
        status, armed = local.post("/api/arm", {
            "minutes": 5, "scope": "control",
            "reason": "installed DEB disarm proof"})
        require(status == 200 and armed
                and armed.get("armed") is True,
                "local rearm failed: %r %r" % (status, armed))
        ack, disarmed = relay.request("POST", "/api/disarm", {
            "reason": "Emergency stop"})
        require(ack["status"] == 200 and disarmed
                and disarmed.get("armed") is False
                and disarmed.get("armed_scope") == "none",
                "disarm acknowledgement wrong: %r %r" % (
                    ack["status"],
                    {k: (disarmed or {}).get(k) for k in (
                        "armed", "armed_scope")}))
        step("disarm_acknowledged", {"status": ack["status"],
                                     "armed": False, "scope": "none"})
        _ack, state = relay.request("GET", "/api/state")
        require(state and state.get("armed") is False,
                "final state is not disarmed")
        proof["final_action_count"] = state.get("action_count")
        proof["acknowledgements"] = relay.acks
        proof["ok"] = True
    except ProofFailure as exc:
        proof["ok"] = False
        proof["error"] = str(exc)
        proof["acknowledgements"] = relay.acks
        print("FAIL %s" % exc, file=sys.stderr)
        if args.proof_json:
            Path(args.proof_json).parent.mkdir(
                parents=True, exist_ok=True)
            Path(args.proof_json).write_text(
                json.dumps(proof, indent=2), encoding="utf-8")
        return 1
    finally:
        try:
            relay.request("POST", "/api/disarm",
                          {"reason": "control proof cleanup"})
        except Exception:
            pass
        target.terminate()
        try:
            target.wait(timeout=5)
        except subprocess.TimeoutExpired:
            target.kill()
    if args.proof_json:
        Path(args.proof_json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.proof_json).write_text(
            json.dumps(proof, indent=2), encoding="utf-8")
    print("PASS installed control proof version %s" % proof.get("version"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Live proof: isolated execution environment per agent.

Three agents run different applications in parallel, each on its own
X server with its own session, profile, clipboard, focus and input.
Apps are sandboxed with network deny. Escape attempts, scope
refusals, crash recovery and user cursor untouched are measured.
"""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine"))
os.environ.setdefault(
    "PYTHONPATH", os.path.expanduser(
        "~/.local/lib/python3.12/site-packages"))
sys.path.insert(0, os.path.expanduser(
    "~/.local/lib/python3.12/site-packages"))

from phoenixisolation import (IsolationManager, IsolationRefusal,
                              IsolationSpec, PermissionScopes)

BASE = Path("/tmp/phoenix_isolation_proof")
SHOTS = ROOT / "proof_isolation"
APP = '''
import json, os, socket, sys
import tkinter as tk
title, colour, other_secret = sys.argv[1], sys.argv[2], sys.argv[3]
root = tk.Tk(); root.title(title); root.geometry("900x560+40+40")
root.configure(bg=colour)
tk.Label(root, text=title, font=("DejaVu Sans", 34, "bold"),
         bg=colour, fg="white").place(x=40, y=36)
entry = tk.Entry(root, font=("DejaVu Sans", 22), width=34)
entry.place(x=40, y=170, height=56)
status = tk.Label(root, text="ready", font=("DejaVu Sans", 18),
                  bg=colour, fg="white")
status.place(x=40, y=420)
clicks = [0]
def save():
    clicks[0] += 1
    net = "blocked"
    try:
        s = socket.socket(); s.settimeout(2)
        if s.connect_ex(("1.1.1.1", 53)) == 0:
            net = "reached"
        s.close()
    except Exception as exc:
        net = "blocked:" + type(exc).__name__
    try:
        other = open(other_secret).read().strip()
    except Exception as exc:
        other = "denied:" + type(exc).__name__
    payload = {"title": title, "text": entry.get(),
               "clicks": clicks[0], "network": net, "other_home": other,
               "home": os.environ.get("HOME", ""),
               "display": os.environ.get("DISPLAY", "")}
    with open(os.path.join(os.environ["HOME"], "state.json"), "w") as fh:
        json.dump(payload, fh)
    status.configure(text="saved %d" % clicks[0])
tk.Button(root, text="Save", font=("DejaVu Sans", 22, "bold"),
          command=save).place(x=40, y=290, width=220, height=70)
root.mainloop()
'''


def wait_window(env, title, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        for win in env.windows():
            if title in str(win.get("title", "")):
                return win
        time.sleep(0.2)
    raise RuntimeError("window never appeared: %s" % title)


def wait_state(home, timeout=20):
    path = Path(home) / "state.json"
    deadline = time.time() + timeout
    while time.time() < deadline:
        if path.exists():
            try:
                return json.loads(path.read_text())
            except Exception:
                pass
        time.sleep(0.2)
    raise RuntimeError("state never written: %s" % path)


def main():
    if BASE.exists():
        shutil.rmtree(BASE)
    SHOTS.mkdir(exist_ok=True)
    # A stand in user display, to prove its cursor never moves.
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
    user_cursor_before = user_backend.cursor()

    manager = IsolationManager(str(BASE))
    specs = [
        ("alpha", "Alpha Editor", "#0f766e"),
        ("beta", "Beta Notes", "#b45309"),
        ("gamma", "Gamma Board", "#6d28d9"),
    ]
    envs = {}
    secrets = {}
    for agent_id, title, colour in specs:
        spec = IsolationSpec(
            agent_id=agent_id, width=1000, height=680,
            scopes=PermissionScopes(applications=["python3"],
                                    network="deny"))
        envs[agent_id] = manager.create(spec)
        secrets[agent_id] = str(envs[agent_id].home / "secret.txt")
        Path(secrets[agent_id]).write_text("secret of " + agent_id)
        (envs[agent_id].home / "app.py").write_text(APP)

    results = {}
    for agent_id, title, colour in specs:
        other = [s for a, s in secrets.items() if a != agent_id][0]
        envs[agent_id].launch(
            ["python3", str(envs[agent_id].home / "app.py"),
             title, colour, other])
    for agent_id, title, colour in specs:
        wait_window(envs[agent_id], title)

    # Parallel work: type distinct text, click save, per agent.
    for agent_id, title, colour in specs:
        env = envs[agent_id]
        env.click(300, 238)          # entry
        time.sleep(0.3)
        env.type_text("hello from " + agent_id)
        time.sleep(0.3)
        env.click(190, 365)          # Save button
    for agent_id, title, colour in specs:
        results[agent_id] = wait_state(envs[agent_id].home)

    # Clipboard separation.
    envs["alpha"].clipboard_set("alpha clipboard only")
    time.sleep(0.5)
    clip_alpha = envs["alpha"].clipboard_get()
    try:
        clip_beta = envs["beta"].clipboard_get()
    except Exception as exc:
        clip_beta = "error:" + type(exc).__name__

    # Screenshots per agent display.
    shots = []
    for agent_id, title, colour in specs:
        path = str(SHOTS / (agent_id + ".png"))
        envs[agent_id].screenshot_png(path)
        shots.append(path)
    from PIL import Image
    images = [Image.open(p) for p in shots]
    sheet = Image.new("RGB", (images[0].width,
                              sum(i.height for i in images)), "white")
    y = 0
    for image in images:
        sheet.paste(image, (0, y))
        y += image.height
    sheet_path = str(SHOTS / "parallel_agents.png")
    sheet.save(sheet_path)

    # Scope refusals.
    refusals = {}
    try:
        envs["alpha"].launch(["curl", "https://example.com"])
        refusals["application"] = "not refused"
    except IsolationRefusal as exc:
        refusals["application"] = str(exc)
    try:
        envs["alpha"].spec.scopes.check_path(
            str(envs["beta"].home / "secret.txt"))
        refusals["path"] = "not refused"
    except IsolationRefusal as exc:
        refusals["path"] = str(exc)
    try:
        envs["alpha"].spec.scopes.check_path(
            str(envs["alpha"].home / ".." / ".." / "beta"
                / "home" / "secret.txt"))
        refusals["traversal"] = "not refused"
    except IsolationRefusal as exc:
        refusals["traversal"] = str(exc)

    # Crash recovery: kill alpha X server, recover disarmed.
    alpha = envs["alpha"]
    alpha.armed = True
    alpha.server.kill()
    alpha.server.wait(timeout=5)
    time.sleep(0.5)
    recovered = alpha.recover()
    profile_survived = (alpha.home / "state.json").exists()
    alpha.launch(["python3", str(alpha.home / "app.py"),
                  "Alpha Editor", "#0f766e", secrets["beta"]])
    wait_window(alpha, "Alpha Editor")

    user_cursor_after = user_backend.cursor()
    proof = {
        "version": "5.0.0",
        "agents": {aid: env.state() for aid, env in envs.items()},
        "results": results,
        "clipboard": {"alpha": clip_alpha, "beta": clip_beta},
        "refusals": refusals,
        "recovery": {"state": recovered,
                     "profile_survived": profile_survived,
                     "armed_after": alpha.armed},
        "user_cursor": {"before": user_cursor_before,
                        "after": user_cursor_after,
                        "untouched": user_cursor_before ==
                        user_cursor_after},
        "screenshots": shots + [sheet_path],
        "checks": {
            "distinct_displays": len({e.display_name
                                      for e in envs.values()}) == 3,
            "distinct_homes": len({str(e.home)
                                   for e in envs.values()}) == 3,
            "text_exact": all(
                results[a]["text"] == "hello from " + a
                for a, _t, _c in specs),
            "network_blocked": all(
                results[a]["network"].startswith("blocked")
                for a, _t, _c in specs),
            "other_home_denied": all(
                results[a]["other_home"].startswith("denied")
                for a, _t, _c in specs),
            "clipboard_isolated": clip_alpha ==
            "alpha clipboard only" and clip_beta != clip_alpha,
            "refusals_named": all(
                v != "not refused" for v in refusals.values()),
            "recovery_disarmed": recovered["alive"] and
            not alpha.armed and profile_survived,
            "user_cursor_untouched": user_cursor_before ==
            user_cursor_after,
        },
    }
    proof["passed"] = all(proof["checks"].values())
    out = ROOT / "PROOF_5_0_0.json"
    out.write_text(json.dumps(proof, indent=2, default=str))
    print(json.dumps({"passed": proof["passed"],
                      "checks": proof["checks"],
                      "results": results,
                      "clipboard": proof["clipboard"],
                      "refusals": refusals,
                      "user_cursor": proof["user_cursor"]},
                     indent=2, default=str))
    manager.stop_all()
    user_backend.close()
    user_server.terminate()
    return 0 if proof["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

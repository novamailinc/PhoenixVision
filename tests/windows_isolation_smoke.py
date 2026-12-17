#!/usr/bin/env python3
"""Windows runner smoke: real desktop object isolation.

Creates two agent environments, launches an application on each
agent desktop, enumerates windows there, checks clipboard per
station, profile separation and job assignment, and confirms the
foreground window of the user desktop never changes.
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine"))

if sys.platform != "win32":
    print(json.dumps({"skipped": True,
                      "reason": "not windows"}))
    raise SystemExit(0)

import ctypes

from phoenixisolation import IsolationRefusal, PermissionScopes
from phoenixwindows_isolation import WindowsIsolatedEnvironment

APP = '''
import os, sys, time
import tkinter as tk
title = sys.argv[1]
root = tk.Tk(); root.title(title); root.geometry("700x420+60+60")
tk.Label(root, text=title, font=("Segoe UI", 28, "bold")).pack(pady=40)
entry = tk.Entry(root, font=("Segoe UI", 18), width=30)
entry.pack(pady=20)
with open(os.path.join(os.environ["HOME"], "launched.txt"), "w") as fh:
    fh.write(title + "|" + os.environ.get("PHOENIX_AGENT_ID", ""))
root.mainloop()
'''


def foreground():
    return int(ctypes.windll.user32.GetForegroundWindow())


def main():
    base = tempfile.mkdtemp(prefix="phoenix_isolation_")
    before = foreground()
    envs = {}
    checks = {}
    deny_env = WindowsIsolatedEnvironment(
        "denyprobe", base,
        scopes=PermissionScopes(applications=[sys.executable],
                                network="deny"))
    try:
        deny_env.launch([sys.executable, "-c", "pass"])
        checks["network_deny_refused"] = False
    except IsolationRefusal:
        checks["network_deny_refused"] = True
    for agent_id, title in (("alpha", "Alpha Windows Agent"),
                            ("beta", "Beta Windows Agent")):
        env = WindowsIsolatedEnvironment(
            agent_id, base,
            scopes=PermissionScopes(applications=[sys.executable],
                                    network="allow"))
        state = env.start()
        checks[agent_id + "_alive"] = bool(state["alive"])
        checks[agent_id + "_station"] = bool(
            state["host_info"].get("station"))
        checks[agent_id + "_job"] = bool(
            state["host_info"].get("job"))
        app_path = env.profile.home / "app.py"
        app_path.write_text(APP)
        reply = env.launch([sys.executable, str(app_path), title])
        checks[agent_id + "_launched"] = bool(reply.get("ok"))
        checks[agent_id + "_job_assigned"] = bool(
            reply.get("job_assigned"))
        checks[agent_id + "_suspended_until_assigned"] = bool(
            reply.get("suspended_until_assigned"))
        envs[agent_id] = (env, title)
        checks[agent_id + "_launch_alive"] = bool(reply.get("alive"))
    deadline = time.time() + 20
    while time.time() < deadline:
        ready = True
        for agent_id, (env, title) in envs.items():
            titles = [w["title"] for w in
                      env.windows().get("windows", [])]
            if title not in titles:
                ready = False
        if ready:
            break
        time.sleep(1)
    results = {}
    for agent_id, (env, title) in envs.items():
        windows = env.windows()
        titles = [w["title"] for w in windows.get("windows", [])]
        results[agent_id] = {"titles": titles, "windows": windows}
        checks[agent_id + "_window_on_agent_desktop"] = title in titles
        launched = env.profile.home / "launched.txt"
        checks[agent_id + "_profile_write"] = launched.exists() and \
            agent_id in launched.read_text()
        other = "beta" if agent_id == "alpha" else "alpha"
        checks[agent_id + "_no_other_title"] = \
            envs[other][1] not in titles
    envs["alpha"][0].clipboard_set("alpha station clipboard")
    time.sleep(0.5)
    clip_alpha = envs["alpha"][0].clipboard_get()
    clip_beta = envs["beta"][0].clipboard_get()
    checks["clipboard_alpha"] = \
        clip_alpha.get("text") == "alpha station clipboard"
    checks["clipboard_isolated"] = \
        clip_beta.get("text") != "alpha station clipboard"
    shot = str(envs["alpha"][0].profile.home / "alpha_window.png")
    alpha_windows = results["alpha"]["windows"].get("windows", [])
    target = [w for w in alpha_windows
              if w["title"] == "Alpha Windows Agent"]
    if target:
        reply = envs["alpha"][0].screenshot_window(
            target[0]["hwnd"], shot)
        checks["screenshot"] = bool(reply.get("ok")) and \
            Path(shot).exists() and Path(shot).stat().st_size > 0
        results["screenshot"] = reply
    else:
        checks["screenshot"] = False
    beta_windows = results["beta"]["windows"].get("windows", [])
    beta_target = [w for w in beta_windows
                   if w["title"] == "Beta Windows Agent"]
    if target and beta_target:
        foreign = envs["alpha"][0].click(
            beta_target[0]["hwnd"], 5, 5)
        checks["foreign_hwnd_refused"] = not foreign.get("ok")
        bounds = envs["alpha"][0].click(
            target[0]["hwnd"], 7000, 5)
        checks["click_bounds_refused"] = not bounds.get("ok")
    else:
        checks["foreign_hwnd_refused"] = False
        checks["click_bounds_refused"] = False
    after = foreground()
    checks["user_foreground_untouched"] = before == after
    child_logs = {}
    for agent_id, (env, _title) in envs.items():
        log = env.profile.home / "child.log"
        child_logs[agent_id] = (
            log.read_text(errors="replace")[-2000:]
            if log.exists() else "no child log")
    proof = {"passed": all(checks.values()), "checks": checks,
             "results": results, "child_logs": child_logs,
             "clipboard": {"alpha": clip_alpha, "beta": clip_beta},
             "foreground": {"before": before, "after": after},
             "base": base}
    (ROOT / "PROOF_WINDOWS_ISOLATION_SMOKE.json").write_text(
        json.dumps(proof, indent=2, default=str))
    print(json.dumps(proof, indent=2, default=str))
    for env, _title in envs.values():
        env.stop()
    return 0 if proof["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

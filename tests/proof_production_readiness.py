"""Production readiness proof for Phoenix Vision 4.7.0.

Runs the real engine server on a private Xvfb display and checks
crash recovery with disarmed restart, resource limits, memory across
3000 captured frames, Linux install and uninstall in a temp home,
wrong token refusal and permission scopes. Writes
PROOF_PRODUCTION.json beside the software root.
"""

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "engine"))
USER_SITE = os.path.expanduser("~/.local/lib/python3.12/site-packages")
if os.path.isdir(USER_SITE) and USER_SITE not in sys.path:
    sys.path.insert(0, USER_SITE)
TOKEN = "production-proof-token-value"


def start_display():
    for number in range(88, 93):
        if os.path.exists("/tmp/.X11-unix/X%d" % number):
            continue
        proc = subprocess.Popen(
            ["Xvfb", ":%d" % number, "-screen", "0", "1920x1080x24"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1.0)
        if proc.poll() is None:
            os.environ["DISPLAY"] = ":%d" % number
            return ":%d" % number, proc
    raise RuntimeError("no free Xvfb display")


def free_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def rss_mb(pid=None):
    path = "/proc/%d/status" % (pid or os.getpid())
    with open(path) as fh:
        for line in fh:
            if line.startswith("VmRSS:"):
                return round(int(line.split()[1]) / 1024, 2)
    return 0.0


class Client:
    def __init__(self, port):
        self.base = "http://127.0.0.1:%d" % port

    def call(self, method, path, body=None, token=TOKEN, raw=None,
             read_bytes=0):
        data = raw
        if body is not None:
            data = json.dumps(body).encode()
        request = urllib.request.Request(
            self.base + path, data=data, method=method)
        if token:
            request.add_header("Authorization", "Bearer " + token)
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                payload = response.read(read_bytes) if read_bytes \
                    else response.read()
                return response.status, payload
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()
        except Exception as exc:
            return 0, str(exc).encode()

    def json(self, method, path, body=None, token=TOKEN):
        status, payload = self.call(method, path, body, token)
        try:
            return status, json.loads(payload.decode())
        except Exception:
            return status, {"raw": payload[:200].decode("utf-8", "replace")}


def start_engine(port, work, display):
    token_path = os.path.join(work, "token.txt")
    with open(token_path, "w") as fh:
        fh.write(TOKEN)
    env = dict(os.environ, DISPLAY=display,
               PYTHONPATH=USER_SITE + os.pathsep +
               os.path.join(ROOT, "engine"))
    log = open(os.path.join(work, "engine.log"), "ab")
    proc = subprocess.Popen(
        [sys.executable, os.path.join(ROOT, "engine", "phoenixvision.py"),
         "serve", "--backend", "x11", "--host", "127.0.0.1",
         "--port", str(port), "--transport-port", str(free_port()),
         "--token-file", token_path,
         "--audit", os.path.join(work, "audit.jsonl"),
         "--stop-file", os.path.join(work, "STOP"),
         "--pid-file", os.path.join(work, "engine.pid")],
        env=env, stdout=log, stderr=log)
    client = Client(port)
    deadline = time.time() + 30
    while time.time() < deadline:
        status, _ = client.call("GET", "/health", token=None)
        if status == 200:
            return proc, client
        if proc.poll() is not None:
            raise RuntimeError("engine exited during start")
        time.sleep(0.3)
    raise RuntimeError("engine did not become healthy")


def main():
    display, xvfb = start_display()
    work = tempfile.mkdtemp(prefix="phoenix_production_")
    port = free_port()
    checks = {}
    proof = {"version": "4.7.0", "display": display, "port": port,
             "checks": checks, "honest_limits": [
                 "Microphone and the Windows PC remain hardware gates",
                 "Linux install proof skips dependency download "
                 "because the packages are already present here",
             ]}
    engine = None
    try:
        engine, client = start_engine(port, work, display)

        # Auth.
        status, health = client.json("GET", "/health", token=None)
        checks["health_public"] = status == 200 and health.get("ok")
        proof["health"] = health
        status, _ = client.json("GET", "/state", token=None)
        checks["no_token_refused_401"] = status == 401
        status, _ = client.json("GET", "/state", token="wrong-token")
        checks["wrong_token_refused_401"] = status == 401
        status, state = client.json("GET", "/state")
        checks["correct_token_accepted"] = status == 200
        checks["starts_disarmed"] = (
            state.get("armed") is False and
            state.get("armed_scope") == "none" and
            state.get("full_takeover") is False)
        proof["initial_state"] = {key: state.get(key) for key in
                                  ("version", "armed", "armed_scope",
                                   "full_takeover", "backend")}

        # Permission scopes.
        move = {"type": "move", "x": 400, "y": 300}
        status, _ = client.json("POST", "/action", move)
        checks["disarmed_action_refused_403"] = status == 403
        status, _ = client.json("GET", "/stream?seconds=1&fps=5&width=640")
        checks["disarmed_stream_refused_403"] = status == 403
        client.json("POST", "/arm", {"minutes": 5, "scope": "view",
                                     "reason": "proof"})
        status, _ = client.json("POST", "/action", move)
        checks["view_scope_action_refused_403"] = status == 403
        status, payload = client.call(
            "GET", "/stream?seconds=1&fps=5&width=640", read_bytes=4096)
        checks["view_scope_stream_allowed"] = status == 200 and \
            len(payload) > 100
        client.json("POST", "/arm", {"minutes": 5, "scope": "voice",
                                     "reason": "proof"})
        status, _ = client.json("POST", "/action", move)
        checks["voice_scope_action_refused_403"] = status == 403
        client.json("POST", "/arm", {"minutes": 5, "scope": "control",
                                     "full_takeover": True,
                                     "reason": "proof"})
        status, state = client.json("GET", "/state")
        checks["full_takeover_needs_full_scope"] = (
            state.get("full_takeover") is False)
        status, result = client.json("POST", "/action", move)
        checks["control_scope_action_allowed"] = status == 200
        proof["control_action_result"] = result
        status, state = client.json(
            "POST", "/arm", {"minutes": 5, "scope": "full",
                             "full_takeover": True, "reason": "proof"})
        checks["full_scope_takeover_allowed"] = (
            status == 200 and state.get("full_takeover") is True)
        status, _ = client.json("POST", "/arm",
                                {"minutes": 5, "scope": "everything"})
        checks["invalid_scope_refused_400"] = status == 400
        status, _ = client.json("POST", "/arm",
                                {"minutes": 121, "scope": "full"})
        checks["arm_over_120_minutes_refused_400"] = status == 400
        status, _ = client.json("POST", "/arm",
                                {"minutes": 0, "scope": "full"})
        checks["arm_zero_minutes_refused_400"] = status == 400

        # Resource limits.
        status, _ = client.call("POST", "/action",
                                raw=b'{"type":"move","pad":"' +
                                b"x" * (1024 * 1024) + b'"}')
        checks["oversized_body_refused_400"] = status == 400
        status, _ = client.json("POST", "/batch",
                                {"actions": [move] * 51})
        checks["batch_over_50_refused_400"] = status == 400
        status, _ = client.json(
            "POST", "/action", {"type": "type", "text": "x" * 20001})
        checks["type_over_20000_chars_refused_400"] = status == 400
        status, _ = client.call("GET", "/frame?max_width=100")
        checks["frame_width_too_small_refused_400"] = status == 400
        status, _ = client.call("GET", "/frame?max_width=5000")
        checks["frame_width_too_large_refused_400"] = status == 400
        status, _ = client.call("GET", "/stream?seconds=1&fps=61&width=640")
        checks["stream_fps_over_60_refused_400"] = status == 400
        status, _ = client.call("GET", "/stream?seconds=1&fps=5&width=100")
        checks["stream_width_too_small_refused_400"] = status == 400
        status, _ = client.call(
            "GET", "/stream?seconds=3601&fps=5&width=640")
        checks["stream_seconds_over_3600_refused_400"] = status == 400
        proof["limits"] = {
            "max_body_bytes": 1024 * 1024,
            "max_batch_actions": 50,
            "max_text_chars": 20000,
            "max_arm_minutes": 120,
            "stream_fps": "1 to 60",
            "stream_width": "480 to 2560",
            "stream_seconds": "0 to 3600",
            "frame_max_width": "320 to 3840",
        }

        # Crash recovery. Armed full, hard kill, restart disarmed.
        client.json("POST", "/arm", {"minutes": 30, "scope": "full",
                                     "full_takeover": True,
                                     "reason": "crash proof"})
        status, state = client.json("GET", "/state")
        proof["before_kill"] = {key: state.get(key) for key in
                                ("armed", "armed_scope", "full_takeover")}
        engine_rss = rss_mb(engine.pid)
        engine.send_signal(signal.SIGKILL)
        engine.wait(timeout=10)
        engine, client = start_engine(port, work, display)
        status, health = client.json("GET", "/health", token=None)
        status2, state = client.json("GET", "/state")
        proof["after_restart"] = {key: state.get(key) for key in
                                  ("armed", "armed_scope",
                                   "full_takeover")}
        checks["crash_restart_disarmed"] = (
            health.get("armed") is False and
            state.get("armed") is False and
            state.get("armed_scope") == "none" and
            state.get("full_takeover") is False)
        status, _ = client.json("POST", "/action", move)
        checks["action_after_crash_refused_403"] = status == 403
        proof["engine_rss_mb_before_kill"] = engine_rss
        proof["engine_rss_mb_after_restart"] = rss_mb(engine.pid)

        # Memory across 3000 real captured frames.
        from phoenixx11 import X11Backend
        backend = X11Backend(display)
        samples = []
        started = time.time()
        total_bytes = 0
        for index in range(1, 3001):
            frame = backend.capture_frame()
            total_bytes += frame["bytes"]
            if index % 250 == 0 or index == 1:
                samples.append({"frame": index, "rss_mb": rss_mb()})
            del frame
        elapsed = time.time() - started
        first = samples[1]["rss_mb"] if len(samples) > 1 else samples[0]["rss_mb"]
        last = samples[-1]["rss_mb"]
        peak = max(sample["rss_mb"] for sample in samples)
        proof["memory_3000_frames"] = {
            "frames": 3000,
            "seconds": round(elapsed, 2),
            "frames_per_second": round(3000 / elapsed, 1),
            "captured_bytes_total": total_bytes,
            "capture_method": backend.capture_method,
            "samples": samples,
            "rss_first_sample_mb": first,
            "rss_last_mb": last,
            "rss_peak_mb": peak,
            "rss_growth_mb": round(last - first, 2),
            "rss_growth_mb_per_1000_frames": round(
                (last - first) / 3, 2),
        }
        checks["memory_3000_frames_bounded"] = (last - first) < 50

        # Linux install and uninstall in a temp home.
        home = os.path.join(work, "home")
        os.makedirs(home)
        env = dict(os.environ, HOME=home, PHOENIX_SKIP_DEPS="1")
        install = subprocess.run(
            ["bash", os.path.join(ROOT, "linux", "install.sh")],
            env=env, capture_output=True, text=True, timeout=120)
        installed = os.path.join(home, "PhoenixVision")
        has_tests = os.path.isdir(os.path.join(installed, "tests"))
        has_cache = any("__pycache__" in path for path, _, _ in
                        os.walk(installed))
        checks["linux_install_temp_home"] = (
            install.returncode == 0 and
            os.path.isfile(os.path.join(
                installed, "engine", "phoenixvision.py")) and
            os.path.isfile(os.path.join(installed, "linux",
                                        "uninstall.sh")) and
            not has_tests and not has_cache)
        os.makedirs(os.path.join(installed, "data"), exist_ok=True)
        marker = os.path.join(installed, "data", "marker.txt")
        with open(marker, "w") as fh:
            fh.write("keep me")
        uninstall = subprocess.run(
            ["bash", os.path.join(installed, "linux", "uninstall.sh")],
            env=env, capture_output=True, text=True, timeout=60)
        checks["linux_uninstall_keeps_data"] = (
            uninstall.returncode == 0 and os.path.isfile(marker) and
            not os.path.exists(os.path.join(installed, "engine")))
        subprocess.run(["bash", os.path.join(ROOT, "linux",
                                             "install.sh")],
                       env=env, capture_output=True, text=True,
                       timeout=120)
        env_full = dict(env, PHOENIX_REMOVE_DATA="1")
        uninstall_full = subprocess.run(
            ["bash", os.path.join(installed, "linux", "uninstall.sh")],
            env=env_full, capture_output=True, text=True, timeout=60)
        checks["linux_uninstall_full_removal"] = (
            uninstall_full.returncode == 0 and
            not os.path.exists(installed))
        proof["linux_install"] = {
            "install_stdout": install.stdout.strip().splitlines(),
            "uninstall_stdout": uninstall.stdout.strip().splitlines(),
            "has_tests_folder": has_tests,
            "has_pycache": has_cache,
        }
    finally:
        if engine is not None and engine.poll() is None:
            engine.terminate()
            try:
                engine.wait(timeout=5)
            except Exception:
                engine.kill()
        xvfb.terminate()
        shutil.rmtree(work, ignore_errors=True)
    proof["passed"] = all(checks.values()) and len(checks) >= 20
    proof["checks_passed"] = sum(1 for value in checks.values() if value)
    proof["checks_total"] = len(checks)
    out = os.path.join(ROOT, "PROOF_PRODUCTION.json")
    with open(out, "w") as fh:
        json.dump(proof, fh, indent=2)
    print(json.dumps(checks, indent=2))
    print("passed", proof["passed"], proof["checks_passed"], "/",
          proof["checks_total"], "proof", out)
    return 0 if proof["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

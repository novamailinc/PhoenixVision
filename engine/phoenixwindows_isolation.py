#!/usr/bin/env python3
"""Phoenix Vision isolated execution environment on Windows.

Primary platform. Isolation is the whole environment, not merely
the cursor. Every agent gets:

  * Its own agent host process. The host creates a dedicated window
    station and desktop object and binds itself to them. Windows,
    focus, input queue and clipboard live on that station and
    desktop, separate from the user desktop. SwitchDesktop is
    never called, so the user desktop is never taken away. If the
    station, desktop, clipboard owner window or job object cannot
    be created and limited, the host fails closed and no app runs
    in a weaker view.
  * Applications created suspended on the agent desktop, assigned
    to the job object, and only then resumed. Assignment failure
    terminates the suspended process. The job carries process and
    job CPU time limits, process and job memory limits, an active
    process limit, and kill on close.
  * Per agent profile directories with collision proof names, an
    allowlisted environment block with no inherited secrets, and a
    host config that carries only allowlisted values and is
    deleted once the host has read it.
  * Permission scopes checked in the parent and again in the host
    before launch: nonempty application allowlist matched on
    resolved paths, filesystem roots for working directory,
    screenshot path and absolute path arguments, and network mode.
    Network deny is refused until a real enforcement mechanism is
    wired and proven, because naming a limit while launching
    anyway would be pretending.
  * Observation through EnumDesktopWindows on the agent desktop
    plus PrintWindow capture per window. Input routing through
    window messages bound to window handles verified to belong to
    a tracked process on the agent desktop, with client bounds
    checked before any message is posted. Foreign window handles
    are refused.
  * Parent and host speak sequenced JSON lines. Every reply must
    carry the sequence of its command. Host stderr is drained on
    its own thread into a bounded tail so a noisy host can never
    deadlock the pipe. Timeout or sequence mismatch kills the
    host generation instead of letting replies drift.
  * Crash recovery: a dead host restarts disarmed only on an
    explicit recover or a command after a crash, never after an
    intentional stop. Profile data survives. Armed control and
    full takeover never survive restart.

Honest Windows limits, named plainly:
  * SendInput always targets the input desktop of the calling
    thread station. Background agents therefore use window
    messages and UIA patterns, which some applications ignore,
    especially games, elevated windows and custom rendered
    surfaces. Those targets need full takeover on the user
    desktop or a visible agent desktop session.
  * A non visible desktop has no compositor frame stream. Capture
    is PrintWindow per window, which some GPU surfaces return
    black for. Continuous video of an agent desktop needs a
    virtual display driver, a separate lane.
  * Clipboard is per window station, so agent clipboard separation
    holds only while the host keeps its own station. Creating a
    window station needs the interactive logon session; services
    in session 0 cannot show agent desktops to the user.
  * Filesystem scopes are launch and routing checks, not a
    kernel sandbox. A launched app running as the user can still
    reach paths outside its scope through its own code. Kernel
    grade filesystem confinement needs a restricted token or an
    app container lane, and that limit stays named.
  * PC qualification is pending Zenas approval. Actions windows
    runner smoke proves desktop creation, launch, enumeration,
    clipboard and limits on a real Windows kernel, not on his PC.
"""

from __future__ import annotations

import collections
import json
import os
import queue
import re
import stat
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from phoenixisolation import (IsolationRefusal, PermissionScopes,
                              ResourceLimits, agent_dir_name,
                              validate_agent_id)

VERSION = "5.0.2"
IS_WINDOWS = sys.platform == "win32"

DESKTOP_ALL_ACCESS = 0x01FF
WINSTA_ALL_ACCESS = 0x037F
CREATE_UNICODE_ENVIRONMENT = 0x00000400
CREATE_SUSPENDED = 0x00000004
JOB_OBJECT_LIMIT_PROCESS_TIME = 0x00000002
JOB_OBJECT_LIMIT_JOB_TIME = 0x00000004
JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_CHAR = 0x0102
MK_LBUTTON = 0x0001
GA_ROOT = 2
MAX_TEXT_INPUT = 10000
MAX_CLIPBOARD = 100000
MAX_REPLY_BYTES = 4 * 1024 * 1024
MAX_STDERR_LINES = 100
MAX_WINDOWS = 512
MAX_CAPTURE_WIDTH = 7680
MAX_CAPTURE_HEIGHT = 4320

ENV_ALLOWLIST = (
    "SystemRoot", "WINDIR", "PATH", "PATHEXT",
    "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS", "OS",
)
ENV_PROFILE_KEYS = (
    "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP",
    "TMP", "USERNAME", "PHOENIX_AGENT_ID",
    "PHOENIX_BROWSER_PROFILE",
)
CONFIG_KEYS = {
    "version", "agent_id", "desktop", "station", "profile",
    "env", "limits", "scopes",
}
LIMIT_KEYS = {
    "cpu_seconds", "memory_mb", "max_processes", "open_files",
    "disk_mb",
}
SCOPE_KEYS = {
    "filesystem_read", "filesystem_write", "applications",
    "network",
}
ABSOLUTE_ARG_RE = re.compile(r"^([A-Za-z]:[\\/]|\\\\)")


def desktop_name(agent_id: str) -> str:
    return "PhoenixAgent_%s" % agent_dir_name(agent_id)


def station_name(agent_id: str) -> str:
    return "PhoenixStation_%s" % agent_dir_name(agent_id)


def environment_block(env: Dict[str, str]) -> str:
    """Windows environment block, double null terminated."""
    for key, value in env.items():
        if not isinstance(key, str) or not key or "=" in key \
                or "\0" in key or not isinstance(value, str) \
                or "\0" in value:
            raise IsolationRefusal("bad environment entry")
    return "\0".join("%s=%s" % item for item in sorted(env.items())) \
        + "\0\0"


def _clean_path_value(value: str) -> str:
    entries = []
    for entry in value.split(";"):
        entry = entry.strip().strip('"')
        if re.match(r"^([A-Za-z]:[\\/]|\\\\)", entry) \
                and "\0" not in entry:
            entries.append(entry)
    return ";".join(entries)


def allowlisted_host_env() -> Dict[str, str]:
    """Only named host values cross into an agent. Secrets, tokens
    and session values from the parent environment never do."""
    env: Dict[str, str] = {}
    for key in ENV_ALLOWLIST:
        value = os.environ.get(key)
        if value is None or "\0" in value or len(value) > 8192:
            continue
        if key == "PATH":
            value = _clean_path_value(value)
            if not value:
                continue
        env[key] = value
    if "SystemRoot" not in env and IS_WINDOWS:
        env["SystemRoot"] = r"C:\Windows"
        env.setdefault("WINDIR", r"C:\Windows")
    if "PATH" not in env and "SystemRoot" in env:
        root = env["SystemRoot"]
        env["PATH"] = root + r"\System32;" + root
    env.setdefault("PATHEXT", ".COM;.EXE;.BAT;.CMD")
    return env


def _check_hwnd(hwnd: Any) -> int:
    if isinstance(hwnd, bool) or not isinstance(hwnd, int) \
            or hwnd <= 0:
        raise IsolationRefusal("bad window handle: %r" % (hwnd,))
    return hwnd


def _check_text(text: Any, limit: int, label: str) -> str:
    if not isinstance(text, str) or len(text) > limit \
            or "\0" in text:
        raise IsolationRefusal("%s is invalid" % label)
    return text


def hwnd_allowed(hwnd: int, desktop_hwnds: Sequence[int],
                 root_hwnd: int, pid: int,
                 tracked_pids: Sequence[int]) -> bool:
    """A handle is routable only when its root window sits on the
    agent desktop and belongs to a tracked agent process."""
    return hwnd > 0 and root_hwnd in set(desktop_hwnds) \
        and pid in set(tracked_pids)


def click_in_bounds(x: Any, y: Any, width: int, height: int) -> bool:
    return isinstance(x, int) and not isinstance(x, bool) \
        and isinstance(y, int) and not isinstance(y, bool) \
        and 0 <= x < width and 0 <= y < height


def job_limit_flags() -> int:
    return (JOB_OBJECT_LIMIT_PROCESS_TIME
            | JOB_OBJECT_LIMIT_JOB_TIME
            | JOB_OBJECT_LIMIT_ACTIVE_PROCESS
            | JOB_OBJECT_LIMIT_PROCESS_MEMORY
            | JOB_OBJECT_LIMIT_JOB_MEMORY
            | JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE)


def _absolute_path_args(argv: Sequence[str]) -> List[str]:
    found = []
    for part in argv[1:]:
        if ABSOLUTE_ARG_RE.match(part):
            found.append(part)
        elif part.startswith("/") or part.startswith("\\"):
            found.append(part)
    return found


def _check_argv_scopes(scopes: PermissionScopes,
                       argv: Sequence[str]) -> None:
    for part in _absolute_path_args(argv):
        scopes.check_path(part, write=False)


@dataclass
class WindowsAgentProfile:
    agent_id: str
    data_root: str

    def __post_init__(self) -> None:
        validate_agent_id(self.agent_id)
        if not isinstance(self.data_root, str) \
                or not self.data_root or "\0" in self.data_root:
            raise IsolationRefusal("bad data root")

    @property
    def base(self) -> Path:
        return Path(os.path.abspath(self.data_root)) / \
            agent_dir_name(self.agent_id)

    @property
    def home(self) -> Path:
        return self.base / "home"

    def dirs(self) -> Dict[str, Path]:
        return {
            "home": self.home,
            "config": self.base / "config",
            "cache": self.base / "cache",
            "data": self.base / "data",
            "temp": self.base / "temp",
            "browser": self.base / "browser",
            "runtime": self.base / "runtime",
        }

    def ensure(self) -> None:
        root = Path(os.path.realpath(self.data_root))
        root.mkdir(parents=True, exist_ok=True)
        if self.base.is_symlink():
            raise IsolationRefusal(
                "agent profile base is a link, refused")
        self.base.mkdir(parents=True, exist_ok=True)
        base_real = os.path.realpath(self.base)
        if os.path.commonpath([base_real, str(root)]) != str(root):
            raise IsolationRefusal(
                "agent profile base escapes its root")
        for path in self.dirs().values():
            if path.is_symlink():
                raise IsolationRefusal(
                    "agent profile directory is a link: %s" % path)
            path.mkdir(parents=True, exist_ok=True)
            real = os.path.realpath(path)
            if os.path.commonpath([real, base_real]) != base_real:
                raise IsolationRefusal(
                    "agent profile directory escapes its base: %s"
                    % path)

    def env(self) -> Dict[str, str]:
        dirs = self.dirs()
        env = allowlisted_host_env()
        env.update({
            "HOME": str(dirs["home"]),
            "USERPROFILE": str(dirs["home"]),
            "APPDATA": str(dirs["config"]),
            "LOCALAPPDATA": str(dirs["data"]),
            "TEMP": str(dirs["temp"]),
            "TMP": str(dirs["temp"]),
            "USERNAME": self.agent_id,
            "PHOENIX_AGENT_ID": self.agent_id,
            "PHOENIX_BROWSER_PROFILE": str(dirs["browser"]),
        })
        return env


class WindowsIsolatedEnvironment:
    """Parent side handle. The agent host process does the Win32
    station and desktop binding, so the controller process and the
    user desktop stay untouched."""

    def __init__(self, agent_id: str, data_root: str,
                 scopes: Optional[PermissionScopes] = None,
                 limits: Optional[ResourceLimits] = None) -> None:
        validate_agent_id(agent_id)
        self.agent_id = agent_id
        self.profile = WindowsAgentProfile(agent_id, data_root)
        source = scopes or PermissionScopes()
        source.validate()
        self.scopes = PermissionScopes(
            filesystem_read=list(source.filesystem_read),
            filesystem_write=list(source.filesystem_write),
            applications=list(source.applications),
            network=source.network)
        self.limits = limits or ResourceLimits()
        self.limits.validate()
        self.desktop = desktop_name(agent_id)
        self.station = station_name(agent_id)
        self.host: Optional[subprocess.Popen] = None
        self.host_info: Dict[str, Any] = {}
        self.armed = False
        self.recoveries = 0
        self.lock = threading.RLock()
        self._command_lock = threading.RLock()
        self._seq = 0
        self._stopped = False
        self._replies: "queue.Queue[Any]" = queue.Queue()
        self._stderr_tail: "collections.deque[str]" = \
            collections.deque(maxlen=MAX_STDERR_LINES)
        self._threads: List[threading.Thread] = []
        base = str(self.profile.base)
        for roots in (self.scopes.filesystem_read,
                      self.scopes.filesystem_write):
            if base not in roots:
                roots.append(base)

    # host lifecycle ------------------------------------------------
    def _config(self) -> Dict[str, Any]:
        return {
            "version": VERSION,
            "agent_id": self.agent_id,
            "desktop": self.desktop,
            "station": self.station,
            "profile": str(self.profile.base),
            "env": self.profile.env(),
            "limits": {
                "cpu_seconds": self.limits.cpu_seconds,
                "memory_mb": self.limits.memory_mb,
                "max_processes": self.limits.max_processes,
                "open_files": self.limits.open_files,
                "disk_mb": self.limits.disk_mb,
            },
            "scopes": {
                "filesystem_read": list(
                    self.scopes.filesystem_read),
                "filesystem_write": list(
                    self.scopes.filesystem_write),
                "applications":
                    self.scopes.resolved_applications(),
                "network": self.scopes.network,
            },
        }

    def start(self) -> Dict[str, Any]:
        with self.lock:
            if not IS_WINDOWS:
                raise IsolationRefusal(
                    "Windows isolated environment needs Windows. "
                    "Nothing was simulated on this platform.")
            if self.host is not None and self.host.poll() is None:
                return self.state()
            self._stopped = False
            self.profile.ensure()
            config = self._config()
            validate_host_config(config)
            config_path = self.profile.base / "host_config.json"
            if config_path.is_symlink():
                raise IsolationRefusal("host config path is a link")
            temp_path = self.profile.base / "host_config.tmp"
            temp_path.write_text(json.dumps(config))
            os.replace(temp_path, config_path)
            host_env = self.profile.env()
            host_env["PYTHONUTF8"] = "1"
            host_env["PYTHONDONTWRITEBYTECODE"] = "1"
            try:
                self.host = subprocess.Popen(
                    [sys.executable, os.path.abspath(__file__),
                     "--host", str(config_path)],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE, text=True, bufsize=1,
                    env=host_env, cwd=str(self.profile.home))
                self._attach_host(self.host)
                reply = self._read_reply(0, timeout=30)
            finally:
                try:
                    config_path.unlink()
                except OSError:
                    pass
            if not reply.get("ok"):
                self._terminate_host()
                raise IsolationRefusal(
                    "agent host failed: %s" % reply.get("reason"))
            if reply.get("desktop") != self.desktop \
                    or reply.get("station") != self.station \
                    or not reply.get("job") \
                    or not reply.get("clipboard_owner"):
                self._terminate_host()
                raise IsolationRefusal(
                    "agent host did not prove station, desktop, "
                    "clipboard owner and job, launch refused")
            self.host_info = dict(reply)
            self.armed = False
            return self.state()

    def _attach_host(self, host: Any) -> None:
        self._replies = queue.Queue()
        self._stderr_tail = collections.deque(
            maxlen=MAX_STDERR_LINES)
        replies = self._replies
        tail = self._stderr_tail

        def stdout_reader() -> None:
            try:
                for line in host.stdout:
                    if len(line) > MAX_REPLY_BYTES:
                        replies.put({"ok": False,
                                     "reason": "host reply too large",
                                     "seq": None,
                                     "protocol_error": True})
                        return
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        replies.put(json.loads(line))
                    except Exception:
                        replies.put({"ok": False,
                                     "reason": "bad host reply",
                                     "seq": None,
                                     "protocol_error": True})
                        return
            except Exception:
                pass
            replies.put(None)

        def stderr_reader() -> None:
            try:
                for line in host.stderr:
                    tail.append(line.rstrip()[:500])
            except Exception:
                pass

        self._threads = [
            threading.Thread(target=stdout_reader, daemon=True),
            threading.Thread(target=stderr_reader, daemon=True),
        ]
        for thread in self._threads:
            thread.start()

    def _read_reply(self, expected_seq: int,
                    timeout: float = 30) -> Dict[str, Any]:
        deadline = time.time() + timeout
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                return {"ok": False, "seq": expected_seq,
                        "reason": "host reply timeout",
                        "protocol_error": True}
            try:
                item = self._replies.get(timeout=remaining)
            except queue.Empty:
                return {"ok": False, "seq": expected_seq,
                        "reason": "host reply timeout",
                        "protocol_error": True}
            if item is None:
                return {"ok": False, "seq": expected_seq,
                        "reason": "agent host exited: %s"
                        % " | ".join(list(self._stderr_tail)[-3:]),
                        "protocol_error": True}
            if not isinstance(item, dict) \
                    or item.get("seq") != expected_seq:
                return {"ok": False, "seq": expected_seq,
                        "reason": "host reply sequence mismatch, "
                                  "expected %d" % expected_seq,
                        "protocol_error": True}
            return item

    def _terminate_host(self) -> None:
        host = self.host
        self.host = None
        self.host_info = {}
        if host is None:
            return
        try:
            if host.poll() is None:
                host.terminate()
                host.wait(timeout=5)
        except Exception:
            try:
                host.kill()
                host.wait(timeout=5)
            except Exception:
                pass
        for stream in (host.stdin, host.stdout, host.stderr):
            try:
                if stream is not None:
                    stream.close()
            except Exception:
                pass
        for thread in self._threads:
            thread.join(timeout=1)
        self._threads = []

    def command(self, action: str, **payload: Any) -> Dict[str, Any]:
        return self._command(action, payload, allow_recover=True)

    def _command(self, action: str, payload: Dict[str, Any],
                 allow_recover: bool,
                 timeout: float = 60) -> Dict[str, Any]:
        if not isinstance(action, str) or not action:
            raise IsolationRefusal("bad host action")
        with self._command_lock:
            with self.lock:
                if self._stopped:
                    raise IsolationRefusal(
                        "agent environment is stopped")
                if self.host is None or self.host.poll() is not None:
                    if not allow_recover:
                        return {"ok": False,
                                "reason": "agent host is not running"}
                    self.recover()
                self._seq += 1
                seq = self._seq
                message = {"seq": seq, "action": action, **payload}
                encoded = json.dumps(message)
                if len(encoded) > MAX_REPLY_BYTES:
                    raise IsolationRefusal("host command too large")
                host = self.host
                assert host is not None and host.stdin is not None
                try:
                    host.stdin.write(encoded + "\n")
                    host.stdin.flush()
                except (BrokenPipeError, OSError) as exc:
                    self._terminate_host()
                    return {"ok": False, "seq": seq,
                            "reason": "agent host pipe failed: %s"
                            % exc}
            reply = self._read_reply(seq, timeout=timeout)
            if reply.get("protocol_error"):
                with self.lock:
                    self._terminate_host()
            return reply

    # scoped actions --------------------------------------------------
    def disk_usage_mb(self) -> float:
        total = 0
        for root, dirs, files in os.walk(self.profile.base):
            dirs[:] = [d for d in dirs
                       if not os.path.islink(os.path.join(root, d))]
            for name in files:
                try:
                    info = os.lstat(os.path.join(root, name))
                except OSError:
                    continue
                if stat.S_ISREG(info.st_mode):
                    total += info.st_size
        return round(total / (1024 * 1024), 3)

    def launch(self, argv: Sequence[str],
               cwd: Optional[str] = None) -> Dict[str, Any]:
        exe = self.scopes.check_application(argv)
        if self.scopes.network == "deny":
            raise IsolationRefusal(
                "network deny has no proven Windows enforcement "
                "yet, launch refused instead of pretending")
        self.profile.ensure()
        workdir = self.scopes.check_path(
            cwd if cwd is not None else str(self.profile.home),
            write=True)
        if not os.path.isdir(workdir):
            raise IsolationRefusal(
                "working directory does not exist: %s" % workdir)
        _check_argv_scopes(self.scopes, argv)
        if self.disk_usage_mb() > self.limits.disk_mb:
            raise IsolationRefusal(
                "agent disk quota exceeded, launch refused")
        return self.command(
            "launch", argv=[exe] + [str(p) for p in argv[1:]],
            exe=exe, cwd=workdir)

    def windows(self) -> Dict[str, Any]:
        return self.command("windows")

    def click(self, hwnd: int, x: int, y: int) -> Dict[str, Any]:
        _check_hwnd(hwnd)
        if not click_in_bounds(x, y, MAX_CAPTURE_WIDTH,
                               MAX_CAPTURE_HEIGHT):
            raise IsolationRefusal("click point out of bounds")
        return self.command("click", hwnd=hwnd, x=x, y=y)

    def type_text(self, hwnd: int, text: str) -> Dict[str, Any]:
        _check_hwnd(hwnd)
        _check_text(text, MAX_TEXT_INPUT, "type text")
        if not text:
            raise IsolationRefusal("type text must be nonempty")
        return self.command("type", hwnd=hwnd, text=text)

    def clipboard_set(self, text: str) -> Dict[str, Any]:
        _check_text(text, MAX_CLIPBOARD, "clipboard text")
        return self.command("clipboard_set", text=text)

    def clipboard_get(self) -> Dict[str, Any]:
        return self.command("clipboard_get")

    def screenshot_window(self, hwnd: int,
                          path: str) -> Dict[str, Any]:
        _check_hwnd(hwnd)
        target = self.scopes.check_path(path, write=True)
        if not target.lower().endswith(".png"):
            raise IsolationRefusal(
                "screenshot path must end with .png")
        if not os.path.isdir(os.path.dirname(target)):
            raise IsolationRefusal(
                "screenshot directory does not exist")
        return self.command("screenshot", hwnd=hwnd, path=target)

    def recover(self) -> Dict[str, Any]:
        with self.lock:
            self.recoveries += 1
            self.armed = False
            self._stopped = False
            self._terminate_host()
            state = self.start()
            state["recovered"] = True
            state["armed"] = False
            return state

    def stop(self) -> None:
        with self._command_lock:
            with self.lock:
                if self.host is not None \
                        and self.host.poll() is None:
                    self._stopped = False
                    try:
                        self._command("stop", {},
                                      allow_recover=False,
                                      timeout=10)
                    except Exception:
                        pass
                self._stopped = True
                self._terminate_host()
                self.armed = False

    def state(self) -> Dict[str, Any]:
        return {
            "agent_id": self.agent_id,
            "station": self.station,
            "desktop": self.desktop,
            "profile": str(self.profile.base),
            "browser_profile": str(self.profile.dirs()["browser"]),
            "alive": self.host is not None
            and self.host.poll() is None,
            "host_pid": self.host.pid if self.host else None,
            "host_info": dict(self.host_info),
            "armed": self.armed,
            "recoveries": self.recoveries,
            "network": self.scopes.network,
            "network_enforcement":
                "none, deny launches are refused",
            "filesystem_enforcement":
                "launch and routing scope checks, not a kernel "
                "sandbox",
            "stderr_tail": list(self._stderr_tail)[-5:],
            "limits": {
                "cpu_seconds": self.limits.cpu_seconds,
                "memory_mb": self.limits.memory_mb,
                "max_processes": self.limits.max_processes,
                "open_files": self.limits.open_files,
                "disk_mb": self.limits.disk_mb,
            },
            "scopes": {
                "filesystem_read": list(
                    self.scopes.filesystem_read),
                "filesystem_write": list(
                    self.scopes.filesystem_write),
                "applications": list(self.scopes.applications),
                "resolved_applications":
                    self.scopes.resolved_applications(),
                "network": self.scopes.network,
            },
            "proven": False,
            "reason": "Windows PC qualification pending approval. "
                      "Actions runner smoke proves the Win32 path "
                      "on a real Windows kernel.",
        }


def validate_host_config(config: Any) -> Dict[str, Any]:
    """Strict host config shape. Unknown keys and unallowlisted
    environment values are refused, so a config can never smuggle
    a secret or a wider scope into the host."""
    if not isinstance(config, dict) or set(config) != CONFIG_KEYS:
        raise IsolationRefusal("host config keys are invalid")
    agent_id = validate_agent_id(config["agent_id"])
    if config["desktop"] != desktop_name(agent_id) \
            or config["station"] != station_name(agent_id):
        raise IsolationRefusal(
            "host config desktop or station name mismatch")
    profile = config["profile"]
    if not isinstance(profile, str) or not profile \
            or os.path.basename(os.path.normpath(profile)) \
            != agent_dir_name(agent_id):
        raise IsolationRefusal("host config profile mismatch")
    env = config["env"]
    if not isinstance(env, dict):
        raise IsolationRefusal("host config env is invalid")
    allowed_env = set(ENV_ALLOWLIST) | set(ENV_PROFILE_KEYS)
    for key, value in env.items():
        if key not in allowed_env or not isinstance(value, str) \
                or "\0" in value or len(value) > 8192:
            raise IsolationRefusal(
                "host config env entry refused: %r" % (key,))
    if env.get("PHOENIX_AGENT_ID") != agent_id:
        raise IsolationRefusal("host config env agent mismatch")
    for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
                "TEMP", "TMP", "PHOENIX_BROWSER_PROFILE"):
        value = env.get(key, "")
        real = os.path.realpath(value)
        base = os.path.realpath(profile)
        try:
            inside = os.path.commonpath([real, base]) == base
        except ValueError:
            inside = False
        if not inside:
            raise IsolationRefusal(
                "host config env path escapes profile: %s" % key)
    limits = config["limits"]
    if not isinstance(limits, dict) or set(limits) != LIMIT_KEYS:
        raise IsolationRefusal("host config limits are invalid")
    ResourceLimits(**limits).validate()
    scopes = config["scopes"]
    if not isinstance(scopes, dict) or set(scopes) != SCOPE_KEYS:
        raise IsolationRefusal("host config scopes are invalid")
    PermissionScopes(
        filesystem_read=list(scopes["filesystem_read"]),
        filesystem_write=list(scopes["filesystem_write"]),
        applications=list(scopes["applications"]),
        network=scopes["network"]).validate()
    return config


def host_launch_refusal(config: Dict[str, Any], argv: Sequence[str],
                        exe: str, cwd: str) -> Optional[str]:
    """Pure launch gate shared by host code and unit tests."""
    scopes_data = config["scopes"]
    if scopes_data["network"] == "deny":
        return ("network deny has no proven Windows enforcement "
                "yet, launch refused")
    scopes = PermissionScopes(
        filesystem_read=list(scopes_data["filesystem_read"]),
        filesystem_write=list(scopes_data["filesystem_write"]),
        applications=list(scopes_data["applications"]),
        network=scopes_data["network"])
    try:
        resolved = scopes.check_application(argv)
        if os.path.normcase(resolved) != os.path.normcase(
                os.path.realpath(exe)):
            return "executable does not match the checked path"
        scopes.check_path(cwd, write=True)
        _check_argv_scopes(scopes, argv)
    except IsolationRefusal as exc:
        return str(exc)
    return None


# Agent host process. Runs only on Windows. ---------------------------

def _host_main(config_path: str) -> int:
    if not IS_WINDOWS:
        print(json.dumps({"ok": False, "seq": 0,
                          "reason": "host needs Windows"}),
              flush=True)
        return 1
    import ctypes
    from ctypes import wintypes

    try:
        config = validate_host_config(
            json.loads(Path(config_path).read_text()))
    except Exception as exc:
        print(json.dumps({"ok": False, "seq": 0,
                          "reason": "bad host config: %s" % exc}),
              flush=True)
        return 1

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    handle = wintypes.HANDLE
    user32.CreateWindowStationW.restype = handle
    user32.CreateWindowStationW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        wintypes.LPVOID]
    user32.CreateDesktopW.restype = handle
    user32.CreateDesktopW.argtypes = [
        wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID]
    user32.SetProcessWindowStation.argtypes = [handle]
    user32.SetThreadDesktop.argtypes = [handle]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
        wintypes.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, wintypes.HWND, handle, handle,
        wintypes.LPVOID]
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextW.argtypes = [
        wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowRect.argtypes = [
        wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetClientRect.argtypes = [
        wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.GetAncestor.restype = wintypes.HWND
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetWindowThreadProcessId.argtypes = [
        wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.PostMessageW.argtypes = [
        wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
        wintypes.LPARAM]
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.SetClipboardData.restype = handle
    user32.SetClipboardData.argtypes = [wintypes.UINT, handle]
    user32.GetClipboardData.restype = handle
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetWindowDC.restype = handle
    user32.GetWindowDC.argtypes = [wintypes.HWND]
    user32.ReleaseDC.argtypes = [wintypes.HWND, handle]
    user32.PrintWindow.argtypes = [
        wintypes.HWND, handle, wintypes.UINT]
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.CloseDesktop.argtypes = [handle]
    user32.CloseWindowStation.argtypes = [handle]
    kernel32.CreateJobObjectW.restype = handle
    kernel32.CreateJobObjectW.argtypes = [
        wintypes.LPVOID, wintypes.LPCWSTR]
    kernel32.SetInformationJobObject.argtypes = [
        handle, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    kernel32.AssignProcessToJobObject.argtypes = [handle, handle]
    kernel32.ResumeThread.argtypes = [handle]
    kernel32.TerminateProcess.argtypes = [handle, wintypes.UINT]
    kernel32.WaitForSingleObject.argtypes = [handle, wintypes.DWORD]
    kernel32.GetExitCodeProcess.argtypes = [
        handle, ctypes.POINTER(wintypes.DWORD)]
    kernel32.CloseHandle.argtypes = [handle]
    kernel32.GetModuleHandleW.restype = handle
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GlobalAlloc.restype = handle
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalLock.restype = wintypes.LPVOID
    kernel32.GlobalLock.argtypes = [handle]
    kernel32.GlobalUnlock.argtypes = [handle]
    kernel32.GlobalSize.restype = ctypes.c_size_t
    kernel32.GlobalSize.argtypes = [handle]
    kernel32.GlobalFree.restype = handle
    kernel32.GlobalFree.argtypes = [handle]
    kernel32.CreateFileW.restype = handle
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, handle]
    kernel32.CreateProcessW.restype = wintypes.BOOL
    kernel32.CreateProcessW.argtypes = [
        wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.LPVOID,
        wintypes.LPVOID, wintypes.BOOL, wintypes.DWORD,
        wintypes.LPVOID, wintypes.LPCWSTR, wintypes.LPVOID,
        wintypes.LPVOID]
    gdi32.CreateCompatibleDC.restype = handle
    gdi32.CreateCompatibleDC.argtypes = [handle]
    gdi32.CreateCompatibleBitmap.restype = handle
    gdi32.CreateCompatibleBitmap.argtypes = [
        handle, ctypes.c_int, ctypes.c_int]
    gdi32.SelectObject.restype = handle
    gdi32.SelectObject.argtypes = [handle, handle]
    gdi32.DeleteObject.argtypes = [handle]
    gdi32.DeleteDC.argtypes = [handle]
    gdi32.GetDIBits.restype = ctypes.c_int
    gdi32.GetDIBits.argtypes = [
        handle, handle, wintypes.UINT, wintypes.UINT,
        wintypes.LPVOID, wintypes.LPVOID, wintypes.UINT]

    def fail(reason: str) -> int:
        print(json.dumps({"ok": False, "seq": 0,
                          "reason": reason}), flush=True)
        return 1

    station = user32.CreateWindowStationW(
        config["station"], 0, WINSTA_ALL_ACCESS, None)
    if not station:
        return fail("CreateWindowStation failed %d, host refused "
                    "to fall back to the user station"
                    % ctypes.get_last_error())
    if not user32.SetProcessWindowStation(station):
        return fail("SetProcessWindowStation failed %d"
                    % ctypes.get_last_error())
    desktop = user32.CreateDesktopW(
        config["desktop"], None, None, 0, DESKTOP_ALL_ACCESS, None)
    if not desktop:
        return fail("CreateDesktop failed %d"
                    % ctypes.get_last_error())
    if not user32.SetThreadDesktop(desktop):
        return fail("SetThreadDesktop failed %d"
                    % ctypes.get_last_error())
    lp_desktop = "%s\\%s" % (config["station"], config["desktop"])
    owner_hwnd = user32.CreateWindowExW(
        0, "STATIC", "PhoenixAgentOwner", 0, 0, 0, 0, 0,
        None, None, kernel32.GetModuleHandleW(None), None)
    if not owner_hwnd:
        return fail("clipboard owner window failed %d"
                    % ctypes.get_last_error())

    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        return fail("CreateJobObject failed %d, host refused to "
                    "run without job limits"
                    % ctypes.get_last_error())

    class BasicLimit(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_uint64) for name in (
            "ReadOperationCount", "WriteOperationCount",
            "OtherOperationCount", "ReadTransferCount",
            "WriteTransferCount", "OtherTransferCount")]

    class ExtendedLimit(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", BasicLimit),
            ("IoInfo", IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    limits = config["limits"]
    info = ExtendedLimit()
    cpu_100ns = int(limits["cpu_seconds"]) * 10_000_000
    info.BasicLimitInformation.PerProcessUserTimeLimit = cpu_100ns
    info.BasicLimitInformation.PerJobUserTimeLimit = cpu_100ns
    info.BasicLimitInformation.LimitFlags = job_limit_flags()
    info.BasicLimitInformation.ActiveProcessLimit = int(
        limits["max_processes"])
    info.ProcessMemoryLimit = int(limits["memory_mb"]) * 1024 * 1024
    info.JobMemoryLimit = int(limits["memory_mb"]) * 1024 * 1024
    if not kernel32.SetInformationJobObject(
            job, 9, ctypes.byref(info), ctypes.sizeof(info)):
        return fail("SetInformationJobObject failed %d, host "
                    "refused to run without job limits"
                    % ctypes.get_last_error())

    env = config["env"]
    processes: Dict[int, Dict[str, Any]] = {}
    current_seq = [0]

    def reply(payload: Dict[str, Any]) -> None:
        payload = dict(payload)
        payload["seq"] = current_seq[0]
        print(json.dumps(payload), flush=True)

    def reap() -> None:
        for pid, proc in list(processes.items()):
            result = kernel32.WaitForSingleObject(
                proc["handle"], 0)
            if result == 0:
                code = wintypes.DWORD()
                kernel32.GetExitCodeProcess(
                    proc["handle"], ctypes.byref(code))
                proc["returncode"] = int(code.value)
                kernel32.CloseHandle(proc["handle"])
                if proc.get("log_handle"):
                    kernel32.CloseHandle(proc["log_handle"])
                processes.pop(pid, None)

    def list_windows() -> List[Dict[str, Any]]:
        found: List[Dict[str, Any]] = []
        enum_proc = ctypes.WINFUNCTYPE(
            wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def callback(hwnd, _lparam):
            if len(found) >= MAX_WINDOWS:
                return False
            length = user32.GetWindowTextLengthW(hwnd)
            title = ""
            if 0 < length <= 4096:
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                title = buf.value
            rect = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(
                hwnd, ctypes.byref(pid))
            found.append({
                "hwnd": int(hwnd), "title": title,
                "pid": int(pid.value),
                "visible": bool(user32.IsWindowVisible(hwnd)),
                "rect": [rect.left, rect.top, rect.right,
                         rect.bottom]})
            return True

        user32.EnumDesktopWindows(desktop, enum_proc(callback), 0)
        return found

    def checked_hwnd(raw: Any) -> Optional[int]:
        try:
            hwnd = _check_hwnd(raw)
        except IsolationRefusal:
            return None
        if not user32.IsWindow(hwnd):
            return None
        reap()
        root = user32.GetAncestor(hwnd, GA_ROOT)
        root_hwnd = int(root) if root else hwnd
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(
            root_hwnd, ctypes.byref(pid))
        desktop_hwnds = [w["hwnd"] for w in list_windows()]
        if not hwnd_allowed(hwnd, desktop_hwnds, root_hwnd,
                            int(pid.value), list(processes)):
            return None
        return hwnd

    reply({"ok": True, "desktop": config["desktop"],
           "station": config["station"],
           "lp_desktop": lp_desktop,
           "clipboard_owner": True,
           "job": True,
           "job_cpu_seconds": limits["cpu_seconds"],
           "pid": os.getpid()})

    for line in sys.stdin:
        if len(line) > MAX_REPLY_BYTES:
            reply({"ok": False, "reason": "host command too large"})
            continue
        try:
            message = json.loads(line)
            current_seq[0] = int(message["seq"])
        except Exception:
            current_seq[0] = -1
            reply({"ok": False, "reason": "bad host command"})
            continue
        action = message.get("action")
        try:
            if action == "stop":
                reap()
                for proc in processes.values():
                    kernel32.TerminateProcess(proc["handle"], 1)
                deadline = time.time() + 5
                while processes and time.time() < deadline:
                    reap()
                    if processes:
                        time.sleep(0.05)
                for proc in list(processes.values()):
                    kernel32.CloseHandle(proc["handle"])
                    if proc.get("log_handle"):
                        kernel32.CloseHandle(proc["log_handle"])
                processes.clear()
                reply({"ok": True, "stopped": True})
                user32.DestroyWindow(owner_hwnd)
                kernel32.CloseHandle(job)
                user32.CloseDesktop(desktop)
                user32.CloseWindowStation(station)
                return 0
            elif action == "ping":
                reap()
                reply({"ok": True, "pid": os.getpid(),
                       "desktop": config["desktop"],
                       "processes": list(processes)})
            elif action == "launch":
                argv = [str(p) for p in message["argv"]]
                exe = str(message["exe"])
                cwd = str(message["cwd"])
                refusal = host_launch_refusal(
                    config, argv, exe, cwd)
                if refusal:
                    reply({"ok": False, "reason": refusal})
                    continue
                reap()
                if len(processes) >= int(limits["max_processes"]):
                    reply({"ok": False,
                           "reason": "active process limit reached"})
                    continue

                class SecurityAttributes(ctypes.Structure):
                    _fields_ = [
                        ("nLength", wintypes.DWORD),
                        ("lpSecurityDescriptor", wintypes.LPVOID),
                        ("bInheritHandle", wintypes.BOOL),
                    ]

                class StartupInfo(ctypes.Structure):
                    _fields_ = [
                        ("cb", wintypes.DWORD),
                        ("lpReserved", wintypes.LPWSTR),
                        ("lpDesktop", wintypes.LPWSTR),
                        ("lpTitle", wintypes.LPWSTR),
                        ("dwX", wintypes.DWORD),
                        ("dwY", wintypes.DWORD),
                        ("dwXSize", wintypes.DWORD),
                        ("dwYSize", wintypes.DWORD),
                        ("dwXCountChars", wintypes.DWORD),
                        ("dwYCountChars", wintypes.DWORD),
                        ("dwFillAttribute", wintypes.DWORD),
                        ("dwFlags", wintypes.DWORD),
                        ("wShowWindow", wintypes.WORD),
                        ("cbReserved2", wintypes.WORD),
                        ("lpReserved2", ctypes.POINTER(
                            ctypes.c_ubyte)),
                        ("hStdInput", handle),
                        ("hStdOutput", handle),
                        ("hStdError", handle),
                    ]

                class ProcessInfo(ctypes.Structure):
                    _fields_ = [
                        ("hProcess", handle),
                        ("hThread", handle),
                        ("dwProcessId", wintypes.DWORD),
                        ("dwThreadId", wintypes.DWORD),
                    ]

                log_path = Path(env["HOME"]) / "child.log"
                inherit = SecurityAttributes()
                inherit.nLength = ctypes.sizeof(inherit)
                inherit.bInheritHandle = True
                log_handle = kernel32.CreateFileW(
                    str(log_path), 0x0004, 0x00000007,
                    ctypes.byref(inherit), 4, 0x80, None)
                if not log_handle or int(log_handle) == -1:
                    reply({"ok": False,
                           "reason": "child log open failed %d"
                           % ctypes.get_last_error()})
                    continue
                nul_handle = kernel32.CreateFileW(
                    "NUL", 0x80000000, 0x00000007,
                    ctypes.byref(inherit), 3, 0x80, None)
                startup = StartupInfo()
                startup.cb = ctypes.sizeof(startup)
                startup.lpDesktop = lp_desktop
                startup.dwFlags = 0x00000100
                startup.hStdInput = nul_handle
                startup.hStdOutput = log_handle
                startup.hStdError = log_handle
                proc_info = ProcessInfo()
                command_line = subprocess.list2cmdline(
                    [exe] + argv[1:])
                env_block = ctypes.create_unicode_buffer(
                    environment_block(env))
                created = kernel32.CreateProcessW(
                    exe, ctypes.create_unicode_buffer(command_line),
                    None, None, True,
                    CREATE_SUSPENDED
                    | CREATE_UNICODE_ENVIRONMENT,
                    ctypes.cast(env_block, wintypes.LPVOID), cwd,
                    ctypes.byref(startup),
                    ctypes.byref(proc_info))
                if nul_handle and int(nul_handle) != -1:
                    kernel32.CloseHandle(nul_handle)
                if not created:
                    kernel32.CloseHandle(log_handle)
                    reply({"ok": False,
                           "reason": "CreateProcess failed %d"
                           % ctypes.get_last_error()})
                    continue
                assigned = bool(kernel32.AssignProcessToJobObject(
                    job, proc_info.hProcess))
                if not assigned:
                    reason = ("AssignProcessToJobObject failed %d, "
                              "suspended process terminated"
                              % ctypes.get_last_error())
                    kernel32.TerminateProcess(
                        proc_info.hProcess, 1)
                    kernel32.WaitForSingleObject(
                        proc_info.hProcess, 5000)
                    kernel32.CloseHandle(proc_info.hThread)
                    kernel32.CloseHandle(proc_info.hProcess)
                    kernel32.CloseHandle(log_handle)
                    reply({"ok": False, "reason": reason,
                           "job_assigned": False})
                    continue
                resumed = kernel32.ResumeThread(proc_info.hThread)
                kernel32.CloseHandle(proc_info.hThread)
                if resumed == 0xFFFFFFFF:
                    reason = ("ResumeThread failed %d, process "
                              "terminated"
                              % ctypes.get_last_error())
                    kernel32.TerminateProcess(
                        proc_info.hProcess, 1)
                    kernel32.WaitForSingleObject(
                        proc_info.hProcess, 5000)
                    kernel32.CloseHandle(proc_info.hProcess)
                    kernel32.CloseHandle(log_handle)
                    reply({"ok": False, "reason": reason,
                           "job_assigned": True})
                    continue
                pid = int(proc_info.dwProcessId)
                processes[pid] = {
                    "handle": proc_info.hProcess,
                    "log_handle": log_handle,
                    "returncode": None,
                }
                time.sleep(0.5)
                reap()
                alive = pid in processes
                reply({"ok": True, "pid": pid,
                       "desktop": lp_desktop,
                       "alive": alive,
                       "returncode": None if alive else "exited",
                       "child_log": str(log_path),
                       "job_assigned": True,
                       "suspended_until_assigned": True})
            elif action == "windows":
                reap()
                reply({"ok": True, "windows": list_windows(),
                       "processes": {
                           str(pid): {"alive": True,
                                      "returncode": None}
                           for pid in processes}})
            elif action == "click":
                hwnd = checked_hwnd(message.get("hwnd"))
                if hwnd is None:
                    reply({"ok": False,
                           "reason": "foreign window handle "
                                     "refused"})
                    continue
                rect = wintypes.RECT()
                if not user32.GetClientRect(
                        hwnd, ctypes.byref(rect)):
                    reply({"ok": False,
                           "reason": "GetClientRect failed %d"
                           % ctypes.get_last_error()})
                    continue
                width = rect.right - rect.left
                height = rect.bottom - rect.top
                x, y = message.get("x"), message.get("y")
                if not click_in_bounds(x, y, width, height):
                    reply({"ok": False,
                           "reason": "click point outside window "
                                     "client bounds"})
                    continue
                lparam = (int(y) << 16) | int(x)
                down = user32.PostMessageW(
                    hwnd, WM_LBUTTONDOWN, MK_LBUTTON, lparam)
                up = user32.PostMessageW(
                    hwnd, WM_LBUTTONUP, 0, lparam)
                reply({"ok": bool(down and up),
                       "routed": "window message", "hwnd": hwnd,
                       "reason": "" if down and up else
                       "PostMessage failed %d"
                       % ctypes.get_last_error()})
            elif action == "type":
                hwnd = checked_hwnd(message.get("hwnd"))
                if hwnd is None:
                    reply({"ok": False,
                           "reason": "foreign window handle "
                                     "refused"})
                    continue
                text = _check_text(message.get("text"),
                                   MAX_TEXT_INPUT, "type text")
                sent = 0
                for char in text:
                    if user32.PostMessageW(
                            hwnd, WM_CHAR, ord(char), 0):
                        sent += 1
                reply({"ok": sent == len(text),
                       "routed": "WM_CHAR", "chars": sent})
            elif action == "clipboard_set":
                text = _check_text(message.get("text"),
                                   MAX_CLIPBOARD, "clipboard text")
                if not user32.OpenClipboard(owner_hwnd):
                    reply({"ok": False,
                           "reason": "OpenClipboard failed %d"
                                     % ctypes.get_last_error()})
                    continue
                try:
                    if not user32.EmptyClipboard():
                        reply({"ok": False,
                               "reason": "EmptyClipboard failed %d"
                               % ctypes.get_last_error()})
                        continue
                    data = text.encode("utf-16-le") + b"\0\0"
                    mem = kernel32.GlobalAlloc(0x0002, len(data))
                    if not mem:
                        reply({"ok": False,
                               "reason": "GlobalAlloc failed %d"
                               % ctypes.get_last_error()})
                        continue
                    pointer = kernel32.GlobalLock(mem)
                    if not pointer:
                        kernel32.GlobalFree(mem)
                        reply({"ok": False,
                               "reason": "GlobalLock failed %d"
                               % ctypes.get_last_error()})
                        continue
                    ctypes.memmove(pointer, data, len(data))
                    kernel32.GlobalUnlock(mem)
                    placed = user32.SetClipboardData(13, mem)
                    if not placed:
                        kernel32.GlobalFree(mem)
                    reply({"ok": bool(placed),
                           "reason": "" if placed else
                           "SetClipboardData failed %d"
                           % ctypes.get_last_error(),
                           "station_clipboard": bool(placed)})
                finally:
                    user32.CloseClipboard()
            elif action == "clipboard_get":
                if not user32.OpenClipboard(owner_hwnd):
                    reply({"ok": False,
                           "reason": "OpenClipboard failed %d"
                                     % ctypes.get_last_error()})
                    continue
                try:
                    mem = user32.GetClipboardData(13)
                    text = ""
                    if mem:
                        size = kernel32.GlobalSize(mem)
                        if size > (MAX_CLIPBOARD + 1) * 2:
                            reply({"ok": False,
                                   "reason": "clipboard text too "
                                             "large"})
                            continue
                        pointer = kernel32.GlobalLock(mem)
                        if pointer:
                            text = ctypes.wstring_at(pointer)
                            kernel32.GlobalUnlock(mem)
                    reply({"ok": True, "text": text})
                finally:
                    user32.CloseClipboard()
            elif action == "screenshot":
                hwnd = checked_hwnd(message.get("hwnd"))
                if hwnd is None:
                    reply({"ok": False,
                           "reason": "foreign window handle "
                                     "refused"})
                    continue
                scopes = PermissionScopes(
                    filesystem_read=list(
                        config["scopes"]["filesystem_read"]),
                    filesystem_write=list(
                        config["scopes"]["filesystem_write"]),
                    applications=list(
                        config["scopes"]["applications"]),
                    network=config["scopes"]["network"])
                target = scopes.check_path(
                    str(message.get("path", "")), write=True)
                if not target.lower().endswith(".png") \
                        or not os.path.isdir(
                            os.path.dirname(target)):
                    reply({"ok": False,
                           "reason": "screenshot path refused"})
                    continue
                rect = wintypes.RECT()
                if not user32.GetWindowRect(
                        hwnd, ctypes.byref(rect)):
                    reply({"ok": False,
                           "reason": "GetWindowRect failed %d"
                           % ctypes.get_last_error()})
                    continue
                width = rect.right - rect.left
                height = rect.bottom - rect.top
                if not (1 <= width <= MAX_CAPTURE_WIDTH
                        and 1 <= height <= MAX_CAPTURE_HEIGHT):
                    reply({"ok": False,
                           "reason": "window size out of capture "
                                     "bounds"})
                    continue
                window_dc = user32.GetWindowDC(hwnd)
                mem_dc = gdi32.CreateCompatibleDC(window_dc) \
                    if window_dc else None
                bitmap = gdi32.CreateCompatibleBitmap(
                    window_dc, width, height) if mem_dc else None
                try:
                    if not window_dc or not mem_dc or not bitmap:
                        reply({"ok": False,
                               "reason": "capture surface failed %d"
                               % ctypes.get_last_error()})
                        continue
                    gdi32.SelectObject(mem_dc, bitmap)
                    printed = user32.PrintWindow(hwnd, mem_dc, 2)
                    from PIL import Image

                    class BitmapInfoHeader(ctypes.Structure):
                        _fields_ = [
                            ("biSize", wintypes.DWORD),
                            ("biWidth", ctypes.c_long),
                            ("biHeight", ctypes.c_long),
                            ("biPlanes", wintypes.WORD),
                            ("biBitCount", wintypes.WORD),
                            ("biCompression", wintypes.DWORD),
                            ("biSizeImage", wintypes.DWORD),
                            ("biXPelsPerMeter", ctypes.c_long),
                            ("biYPelsPerMeter", ctypes.c_long),
                            ("biClrUsed", wintypes.DWORD),
                            ("biClrImportant", wintypes.DWORD),
                        ]

                    header = BitmapInfoHeader()
                    header.biSize = ctypes.sizeof(header)
                    header.biWidth = width
                    header.biHeight = -height
                    header.biPlanes = 1
                    header.biBitCount = 32
                    buffer = ctypes.create_string_buffer(
                        width * height * 4)
                    lines = gdi32.GetDIBits(
                        mem_dc, bitmap, 0, height,
                        ctypes.cast(buffer, wintypes.LPVOID),
                        ctypes.byref(header), 0)
                    if lines != height:
                        reply({"ok": False,
                               "reason": "GetDIBits failed"})
                        continue
                    image = Image.frombytes(
                        "RGBA", (width, height), buffer.raw,
                        "raw", "BGRA")
                    image.convert("RGB").save(target)
                    reply({"ok": True, "path": target,
                           "width": width, "height": height,
                           "print_window": bool(printed)})
                finally:
                    if bitmap:
                        gdi32.DeleteObject(bitmap)
                    if mem_dc:
                        gdi32.DeleteDC(mem_dc)
                    if window_dc:
                        user32.ReleaseDC(hwnd, window_dc)
            else:
                reply({"ok": False,
                       "reason": "unknown action %s" % action})
        except Exception as exc:
            print("host action failed: %s" % type(exc).__name__,
                  file=sys.stderr, flush=True)
            reply({"ok": False, "reason": "%s: %s"
                   % (type(exc).__name__, str(exc)[:300])})
    return 0


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--host":
        raise SystemExit(_host_main(sys.argv[2]))
    print(json.dumps({"version": VERSION, "windows": IS_WINDOWS}))

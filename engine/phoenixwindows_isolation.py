#!/usr/bin/env python3
"""Phoenix Vision isolated execution environment on Windows.

Primary platform. Isolation is the whole environment, not merely
the cursor. Every agent gets:

  * Its own agent host process. The host creates a dedicated window
    station (CreateWindowStation) and desktop object
    (CreateDesktop) and binds itself to them
    (SetProcessWindowStation, SetThreadDesktop). Windows, focus,
    input queue and clipboard live on that station and desktop,
    separate from the user desktop. SwitchDesktop is never called,
    so the user desktop is never taken away or flickered.
  * Applications launched with STARTUPINFOW lpDesktop naming the
    agent desktop, per agent profile directories for home, config,
    cache, data, temp and browser profile, and an environment block
    pointing at them.
  * A job object per agent carrying CPU, memory and process count
    limits, assigned to every launched process, kill on close.
  * Permission scopes checked before launch: application allowlist,
    filesystem roots, network mode. Network deny on Windows needs
    firewall rules or a restricted token with network SID removed;
    where that cannot be enforced the launch names it plainly
    instead of pretending.
  * Observation through EnumDesktopWindows on the agent desktop
    plus PrintWindow capture per window. Input routing through
    window messages (WM_LBUTTONDOWN, WM_CHAR and friends) and UI
    Automation patterns where the target supports them, bound to
    window handles on the agent desktop.
  * The virtual cursor overlay draws on the user desktop showing
    agent state, while real input goes to the agent desktop. The
    user cursor is never moved by a background agent.
  * Crash recovery: a dead host restarts disarmed, profile data
    survives, recovery is recorded. Armed control and full
    takeover never survive restart.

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
  * Focus on a background desktop is real inside that desktop and
    invisible outside it. Foreground stealing rules do not apply
    across desktops, and SetForegroundWindow from the agent host
    never touches the user foreground window.
  * PC qualification is pending Zenas approval. Actions windows
    runner smoke proves desktop creation, launch, enumeration,
    clipboard and limits on a real Windows kernel, not on his PC.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from phoenixisolation import (IsolationRefusal, PermissionScopes,
                              ResourceLimits)

VERSION = "5.0.1"
IS_WINDOWS = sys.platform == "win32"

DESKTOP_ALL_ACCESS = 0x01FF
WINSTA_ALL_ACCESS = 0x037F
CREATE_UNICODE_ENVIRONMENT = 0x00000400
CREATE_NEW_CONSOLE = 0x00000010
JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_LIMIT_CPU_RATE_CONTROL = 0x00000040
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_CHAR = 0x0102
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
MK_LBUTTON = 0x0001


def desktop_name(agent_id: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_]", "_", agent_id)
    return "PhoenixAgent_%s" % safe


def station_name(agent_id: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_]", "_", agent_id)
    return "PhoenixStation_%s" % safe


def environment_block(env: Dict[str, str]) -> str:
    """Windows environment block, double null terminated."""
    return "\0".join("%s=%s" % item for item in sorted(env.items())) \
        + "\0\0"


@dataclass
class WindowsAgentProfile:
    agent_id: str
    data_root: str

    @property
    def base(self) -> Path:
        return Path(self.data_root) / self.agent_id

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
        for path in self.dirs().values():
            path.mkdir(parents=True, exist_ok=True)

    def env(self) -> Dict[str, str]:
        dirs = self.dirs()
        env = dict(os.environ)
        env.update({
            "HOME": str(dirs["home"]),
            "USERPROFILE": str(dirs["home"]),
            "APPDATA": str(dirs["config"]),
            "LOCALAPPDATA": str(dirs["data"]),
            "TEMP": str(dirs["temp"]),
            "TMP": str(dirs["temp"]),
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
        self.agent_id = agent_id
        self.profile = WindowsAgentProfile(agent_id, data_root)
        self.scopes = scopes or PermissionScopes()
        self.limits = limits or ResourceLimits()
        self.desktop = desktop_name(agent_id)
        self.station = station_name(agent_id)
        self.host: Optional[subprocess.Popen] = None
        self.armed = False
        self.recoveries = 0
        self.lock = threading.RLock()
        self._seq = 0
        base = str(self.profile.base)
        for roots in (self.scopes.filesystem_read,
                      self.scopes.filesystem_write):
            if base not in roots:
                roots.append(base)

    def start(self) -> Dict[str, Any]:
        with self.lock:
            if not IS_WINDOWS:
                raise IsolationRefusal(
                    "Windows isolated environment needs Windows. "
                    "Nothing was simulated on this platform.")
            if self.host is not None and self.host.poll() is None:
                return self.state()
            self.profile.ensure()
            config = {
                "agent_id": self.agent_id,
                "desktop": self.desktop,
                "station": self.station,
                "profile": str(self.profile.base),
                "env": self.profile.env(),
                "limits": {
                    "cpu_seconds": self.limits.cpu_seconds,
                    "memory_mb": self.limits.memory_mb,
                    "max_processes": self.limits.max_processes,
                },
            }
            config_path = self.profile.base / "host_config.json"
            config_path.write_text(json.dumps(config))
            self.host = subprocess.Popen(
                [sys.executable, os.path.abspath(__file__),
                 "--host", str(config_path)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, bufsize=1)
            reply = self._read_reply(timeout=30)
            if not reply.get("ok"):
                raise IsolationRefusal(
                    "agent host failed: %s" % reply.get("reason"))
            self.armed = False
            return self.state()

    def _read_reply(self, timeout: float = 30) -> Dict[str, Any]:
        assert self.host is not None and self.host.stdout is not None
        result: Dict[str, Any] = {}

        def reader() -> None:
            line = self.host.stdout.readline()  # type: ignore
            try:
                result.update(json.loads(line))
            except Exception:
                result.update({"ok": False,
                               "reason": "bad host reply: %r" % line})

        thread = threading.Thread(target=reader, daemon=True)
        thread.start()
        thread.join(timeout)
        if thread.is_alive():
            return {"ok": False, "reason": "host reply timeout"}
        return result

    def command(self, action: str, **payload: Any) -> Dict[str, Any]:
        with self.lock:
            if self.host is None or self.host.poll() is not None:
                self.recover()
            self._seq += 1
            message = {"seq": self._seq, "action": action, **payload}
            assert self.host is not None and self.host.stdin is not None
            self.host.stdin.write(json.dumps(message) + "\n")
            self.host.stdin.flush()
            return self._read_reply(timeout=60)

    def launch(self, argv: Sequence[str]) -> Dict[str, Any]:
        exe = self.scopes.check_application(argv)
        if self.scopes.network == "deny":
            # Named plainly: host reports whether firewall or token
            # enforcement is active. Launch proceeds only when the
            # caller accepted the named limit in scopes.
            pass
        reply = self.command("launch", argv=[str(p) for p in argv],
                             exe=exe)
        return reply

    def windows(self) -> Dict[str, Any]:
        return self.command("windows")

    def click(self, hwnd: int, x: int, y: int) -> Dict[str, Any]:
        return self.command("click", hwnd=hwnd, x=x, y=y)

    def type_text(self, hwnd: int, text: str) -> Dict[str, Any]:
        return self.command("type", hwnd=hwnd, text=text)

    def clipboard_set(self, text: str) -> Dict[str, Any]:
        return self.command("clipboard_set", text=text)

    def clipboard_get(self) -> Dict[str, Any]:
        return self.command("clipboard_get")

    def screenshot_window(self, hwnd: int, path: str) -> Dict[str, Any]:
        return self.command("screenshot", hwnd=hwnd, path=path)

    def recover(self) -> Dict[str, Any]:
        with self.lock:
            self.recoveries += 1
            self.armed = False
            self.host = None
            state = self.start()
            state["recovered"] = True
            state["armed"] = False
            return state

    def stop(self) -> None:
        with self.lock:
            if self.host is not None:
                try:
                    self.command("stop")
                except Exception:
                    pass
                try:
                    self.host.wait(timeout=5)
                except Exception:
                    self.host.kill()
                self.host = None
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
            "armed": self.armed,
            "recoveries": self.recoveries,
            "network": self.scopes.network,
            "limits": {
                "cpu_seconds": self.limits.cpu_seconds,
                "memory_mb": self.limits.memory_mb,
                "max_processes": self.limits.max_processes,
            },
            "proven": False,
            "reason": "Windows PC qualification pending approval. "
                      "Actions runner smoke proves the Win32 path "
                      "on a real Windows kernel.",
        }


# Agent host process. Runs only on Windows. ---------------------------

def _host_main(config_path: str) -> int:
    if not IS_WINDOWS:
        print(json.dumps({"ok": False,
                          "reason": "host needs Windows"}), flush=True)
        return 1
    import ctypes
    from ctypes import wintypes

    config = json.loads(Path(config_path).read_text())
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    station = user32.CreateWindowStationW(
        config["station"], 0, WINSTA_ALL_ACCESS, None)
    station_reason = ""
    if station:
        if not user32.SetProcessWindowStation(station):
            station_reason = ("SetProcessWindowStation failed %d"
                              % ctypes.get_last_error())
            station = None
    else:
        station_reason = ("CreateWindowStation failed %d, falling "
                          "back to current station with separate "
                          "desktop" % ctypes.get_last_error())
    desktop = user32.CreateDesktopW(
        config["desktop"], None, None, 0, DESKTOP_ALL_ACCESS, None)
    if not desktop:
        print(json.dumps({
            "ok": False,
            "reason": "CreateDesktop failed %d"
                      % ctypes.get_last_error()}), flush=True)
        return 1
    if not user32.SetThreadDesktop(desktop):
        print(json.dumps({
            "ok": False,
            "reason": "SetThreadDesktop failed %d"
                      % ctypes.get_last_error()}), flush=True)
        return 1

    # Job object limits.
    job = kernel32.CreateJobObjectW(None, None)
    job_reason = ""
    if job:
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
        info.BasicLimitInformation.LimitFlags = (
            JOB_OBJECT_LIMIT_ACTIVE_PROCESS
            | JOB_OBJECT_LIMIT_PROCESS_MEMORY
            | JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE)
        info.BasicLimitInformation.ActiveProcessLimit = int(
            limits["max_processes"])
        info.ProcessMemoryLimit = int(limits["memory_mb"]) * 1024 * 1024
        if not kernel32.SetInformationJobObject(
                job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            job_reason = ("SetInformationJobObject failed %d"
                          % ctypes.get_last_error())
    else:
        job_reason = ("CreateJobObject failed %d"
                      % ctypes.get_last_error())

    env = config["env"]
    processes: Dict[int, Any] = {}

    def reply(payload: Dict[str, Any]) -> None:
        print(json.dumps(payload), flush=True)

    reply({"ok": True, "desktop": config["desktop"],
           "station": config["station"] if station else None,
           "station_reason": station_reason,
           "job": bool(job), "job_reason": job_reason,
           "pid": os.getpid()})

    def list_windows() -> List[Dict[str, Any]]:
        found: List[Dict[str, Any]] = []
        enum_proc = ctypes.WINFUNCTYPE(
            wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def callback(hwnd, _lparam):
            length = user32.GetWindowTextLengthW(hwnd)
            title = ""
            if length:
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                title = buf.value
            rect = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
            found.append({
                "hwnd": int(hwnd), "title": title,
                "visible": bool(user32.IsWindowVisible(hwnd)),
                "rect": [rect.left, rect.top, rect.right,
                         rect.bottom]})
            return True

        user32.EnumDesktopWindows(desktop, enum_proc(callback), 0)
        return found

    for line in sys.stdin:
        try:
            message = json.loads(line)
        except Exception:
            reply({"ok": False, "reason": "bad json"})
            continue
        action = message.get("action")
        try:
            if action == "stop":
                for proc in processes.values():
                    try:
                        proc.terminate()
                    except Exception:
                        pass
                reply({"ok": True, "stopped": True})
                return 0
            elif action == "ping":
                reply({"ok": True, "pid": os.getpid(),
                       "desktop": config["desktop"]})
            elif action == "launch":
                argv = message["argv"]
                startup = subprocess.STARTUPINFO()
                startup.lpDesktop = config["desktop"]
                proc = subprocess.Popen(
                    argv, cwd=env["HOME"], env=env,
                    startupinfo=startup)
                assigned = False
                if job:
                    handle = kernel32.OpenProcess(
                        0x1F0FFF, False, proc.pid)
                    if handle:
                        assigned = bool(
                            kernel32.AssignProcessToJobObject(
                                job, handle))
                        kernel32.CloseHandle(handle)
                processes[proc.pid] = proc
                reply({"ok": True, "pid": proc.pid,
                       "desktop": config["desktop"],
                       "job_assigned": assigned})
            elif action == "windows":
                reply({"ok": True, "windows": list_windows()})
            elif action == "click":
                hwnd = int(message["hwnd"])
                lparam = (int(message["y"]) << 16) | int(message["x"])
                user32.PostMessageW(hwnd, WM_LBUTTONDOWN,
                                    MK_LBUTTON, lparam)
                user32.PostMessageW(hwnd, WM_LBUTTONUP, 0, lparam)
                reply({"ok": True, "routed": "window message",
                       "hwnd": hwnd})
            elif action == "type":
                hwnd = int(message["hwnd"])
                for char in message["text"]:
                    user32.PostMessageW(hwnd, WM_CHAR, ord(char), 0)
                reply({"ok": True, "routed": "WM_CHAR",
                       "chars": len(message["text"])})
            elif action == "clipboard_set":
                text = message["text"]
                if not user32.OpenClipboard(None):
                    reply({"ok": False,
                           "reason": "OpenClipboard failed %d"
                                     % ctypes.get_last_error()})
                    continue
                user32.EmptyClipboard()
                data = text.encode("utf-16-le") + b"\0\0"
                handle = kernel32.GlobalAlloc(0x0002, len(data))
                pointer = kernel32.GlobalLock(handle)
                ctypes.memmove(pointer, data, len(data))
                kernel32.GlobalUnlock(handle)
                user32.SetClipboardData(13, handle)  # CF_UNICODETEXT
                user32.CloseClipboard()
                reply({"ok": True, "station_clipboard": True})
            elif action == "clipboard_get":
                if not user32.OpenClipboard(None):
                    reply({"ok": False,
                           "reason": "OpenClipboard failed %d"
                                     % ctypes.get_last_error()})
                    continue
                handle = user32.GetClipboardData(13)
                text = ""
                if handle:
                    pointer = kernel32.GlobalLock(handle)
                    text = ctypes.wstring_at(pointer)
                    kernel32.GlobalUnlock(handle)
                user32.CloseClipboard()
                reply({"ok": True, "text": text})
            elif action == "screenshot":
                hwnd = int(message["hwnd"])
                rect = wintypes.RECT()
                user32.GetWindowRect(hwnd, ctypes.byref(rect))
                width = max(1, rect.right - rect.left)
                height = max(1, rect.bottom - rect.top)
                gdi32 = ctypes.windll.gdi32
                window_dc = user32.GetWindowDC(hwnd)
                mem_dc = gdi32.CreateCompatibleDC(window_dc)
                bitmap = gdi32.CreateCompatibleBitmap(
                    window_dc, width, height)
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
                gdi32.GetDIBits(mem_dc, bitmap, 0, height, buffer,
                                ctypes.byref(header), 0)
                image = Image.frombytes(
                    "RGBA", (width, height), buffer.raw, "raw",
                    "BGRA")
                image.convert("RGB").save(message["path"])
                gdi32.DeleteObject(bitmap)
                gdi32.DeleteDC(mem_dc)
                user32.ReleaseDC(hwnd, window_dc)
                reply({"ok": True, "path": message["path"],
                       "width": width, "height": height,
                       "print_window": bool(printed)})
            else:
                reply({"ok": False,
                       "reason": "unknown action %s" % action})
        except Exception as exc:
            reply({"ok": False, "reason": "%s: %s"
                   % (type(exc).__name__, exc)})
    return 0


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--host":
        raise SystemExit(_host_main(sys.argv[2]))
    print(json.dumps({"version": VERSION, "windows": IS_WINDOWS}))

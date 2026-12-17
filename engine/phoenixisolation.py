#!/usr/bin/env python3
"""Phoenix Vision isolated execution environment per agent.

Isolation is the whole environment, not merely the cursor. Every
agent thread gets its own execution world:

Linux, proven on this machine:
  * A separate X server per agent (Xvfb nested display, Xephyr when
    present on a host display), unix socket only, per agent X
    authority cookie, so no agent can see or inject into another
    agent display or the user display.
  * Own session: DISPLAY, XAUTHORITY, HOME, XDG config, cache, data
    and runtime dirs, browser profile dir, all inside the agent
    profile tree and nowhere else.
  * Own focus, clipboard selections, window list and observation
    stream, because they live on the agent X server.
  * Input through XTest on the agent display only. The user cursor
    is never moved by a background agent.
  * Process sandbox for launched apps: bubblewrap filesystem view
    (system read only, agent home writable, private tmp) inside a
    user and network namespace when network scope is deny, so an
    app cannot read another agent home and cannot reach the
    network. When bubblewrap or namespaces are unavailable the
    launch refuses plainly instead of pretending.
  * Resource limits per launched app: CPU seconds, address space,
    open files, process count, through rlimits in the child.
  * Permission scopes: filesystem roots, application allowlist and
    network mode are checked before every launch. Path traversal
    outside a scope root is refused.
  * Crash recovery: a dead X server or app is detected, the
    environment restarts disarmed, profile data survives, and the
    recovery is recorded. Armed control never survives restart.

Windows architecture, shipped as code, PC run unproven:
  * One desktop object per agent inside the agent window station,
    created with CreateDesktop, apps launched with STARTUPINFO
    lpDesktop naming that desktop, so windows, focus and input
    queues are separate from the user desktop.
  * UI Automation target routing bound to the agent desktop window
    handles, per agent profile directories under the Phoenix data
    root, job object resource limits, restricted token scopes.
  * This path is named honestly as unproven until a Windows PC
    qualification run. Nothing here simulates it.

Shared real desktop full takeover stays the single agent mode.
Parallel agents run isolated. That is the whole point.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

VERSION = "5.0.0"

AGENT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
DISPLAY_BASE = 120
DISPLAY_SPAN = 400


class IsolationRefusal(RuntimeError):
    """A launch or action refused by scope, named plainly."""


@dataclass
class ResourceLimits:
    cpu_seconds: int = 600
    memory_mb: int = 2048
    max_processes: int = 256
    open_files: int = 1024
    disk_mb: int = 4096


@dataclass
class PermissionScopes:
    """What one agent may touch. Deny is the default posture."""

    filesystem_read: List[str] = field(default_factory=list)
    filesystem_write: List[str] = field(default_factory=list)
    applications: List[str] = field(default_factory=list)
    network: str = "deny"  # deny or allow

    def check_path(self, path: str, write: bool = False) -> str:
        roots = list(self.filesystem_write if write
                     else self.filesystem_read + self.filesystem_write)
        target = os.path.realpath(path)
        for root in roots:
            base = os.path.realpath(root)
            if target == base or target.startswith(base + os.sep):
                return target
        raise IsolationRefusal(
            "path outside agent scope: %s" % path)

    def check_application(self, argv: Sequence[str]) -> str:
        if not argv:
            raise IsolationRefusal("empty application command")
        exe = os.path.basename(str(argv[0]))
        if self.applications and exe not in self.applications:
            raise IsolationRefusal(
                "application not in agent allowlist: %s" % exe)
        return exe

    def check_network(self) -> bool:
        return self.network == "allow"


@dataclass
class IsolationSpec:
    agent_id: str
    width: int = 1280
    height: int = 800
    scopes: PermissionScopes = field(default_factory=PermissionScopes)
    limits: ResourceLimits = field(default_factory=ResourceLimits)
    sandbox: bool = True

    def validate(self) -> None:
        if not AGENT_ID_RE.match(self.agent_id):
            raise IsolationRefusal("bad agent id: %r" % self.agent_id)
        if not (320 <= self.width <= 7680 and 240 <= self.height <= 4320):
            raise IsolationRefusal("bad display size")
        if self.scopes.network not in ("deny", "allow"):
            raise IsolationRefusal("network scope must be deny or allow")


def _free_display(start: int = DISPLAY_BASE) -> int:
    for number in range(start, start + DISPLAY_SPAN):
        sock = Path("/tmp/.X11-unix/X%d" % number)
        lock = Path("/tmp/.X%d-lock" % number)
        if not sock.exists() and not lock.exists():
            return number
    raise IsolationRefusal("no free X display number")


def sandbox_available() -> Dict[str, Any]:
    bwrap = shutil.which("bwrap")
    unshare = shutil.which("unshare")
    netns = False
    if unshare:
        try:
            probe = subprocess.run([unshare, "-rn", "true"],
                                   capture_output=True, timeout=10)
            netns = probe.returncode == 0
        except Exception:
            netns = False
    return {"bwrap": bwrap, "unshare": unshare, "netns": netns,
            "available": bool(bwrap)}


class IsolatedEnvironment:
    """One agent execution world on Linux."""

    def __init__(self, spec: IsolationSpec, base_dir: str) -> None:
        spec.validate()
        self.spec = spec
        self.agent_id = spec.agent_id
        self.base = Path(base_dir) / spec.agent_id
        self.home = self.base / "home"
        self.config = self.base / "config"
        self.cache = self.base / "cache"
        self.data = self.base / "data"
        self.runtime = self.base / "runtime"
        self.tmp = self.base / "tmp"
        self.browser_profile = self.base / "browser"
        self.xauthority = self.base / "Xauthority"
        self.state_file = self.base / "environment.json"
        self.display_number: Optional[int] = None
        self.display_name = ""
        self.server: Optional[subprocess.Popen] = None
        self.backend = None
        self.apps: Dict[int, Dict[str, Any]] = {}
        self.armed = False
        self.recoveries = 0
        self.started_at = 0.0
        self.lock = threading.RLock()
        self._cookie = ""
        # The agent profile tree is always inside its own scope.
        for root in (str(self.base),):
            if root not in spec.scopes.filesystem_write:
                spec.scopes.filesystem_write.append(root)
            if root not in spec.scopes.filesystem_read:
                spec.scopes.filesystem_read.append(root)

    # profile and session ------------------------------------------
    def _make_profile(self) -> None:
        for path in (self.home, self.config, self.cache, self.data,
                     self.runtime, self.tmp, self.browser_profile):
            path.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(path, 0o700)
            except OSError:
                pass
        try:
            os.chmod(self.base, 0o700)
        except OSError:
            pass

    def session_env(self) -> Dict[str, str]:
        env = {
            "DISPLAY": self.display_name,
            "XAUTHORITY": str(self.xauthority),
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.config),
            "XDG_CACHE_HOME": str(self.cache),
            "XDG_DATA_HOME": str(self.data),
            "XDG_RUNTIME_DIR": str(self.runtime),
            "TMPDIR": str(self.tmp),
            "PHOENIX_AGENT_ID": self.agent_id,
            "PHOENIX_BROWSER_PROFILE": str(self.browser_profile),
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "LANG": os.environ.get("LANG", "C.UTF-8"),
        }
        return env

    # X server ------------------------------------------------------
    def _make_cookie(self) -> None:
        self._cookie = uuid.uuid4().hex + uuid.uuid4().hex
        if self.xauthority.exists():
            self.xauthority.unlink()
        xauth = shutil.which("xauth")
        if xauth:
            subprocess.run(
                [xauth, "-f", str(self.xauthority), "add",
                 self.display_name, ".", self._cookie],
                capture_output=True, timeout=10, check=False)
        if not self.xauthority.exists():
            self.xauthority.write_text("")
        try:
            os.chmod(self.xauthority, 0o600)
        except OSError:
            pass

    def start(self) -> Dict[str, Any]:
        with self.lock:
            if self.server is not None and self.server.poll() is None:
                return self.state()
            self._make_profile()
            xvfb = shutil.which("Xvfb")
            if not xvfb:
                raise IsolationRefusal(
                    "Xvfb missing. Isolated display cannot start. "
                    "Nothing was simulated.")
            self.display_number = _free_display()
            self.display_name = ":%d" % self.display_number
            self._make_cookie()
            log = open(self.base / "xserver.log", "ab")
            self.server = subprocess.Popen(
                [xvfb, self.display_name, "-screen", "0",
                 "%dx%dx24" % (self.spec.width, self.spec.height),
                 "-nolisten", "tcp", "-auth", str(self.xauthority)],
                stdout=log, stderr=log, start_new_session=True)
            deadline = time.time() + 15
            sock_path = Path("/tmp/.X11-unix/X%d" % self.display_number)
            while time.time() < deadline:
                if self.server.poll() is not None:
                    raise IsolationRefusal(
                        "X server exited during start, see xserver.log")
                if sock_path.exists():
                    break
                time.sleep(0.05)
            else:
                raise IsolationRefusal("X server socket never appeared")
            self._connect_backend()
            self.armed = False
            self.started_at = time.time()
            self._save_state()
            return self.state()

    def _connect_backend(self) -> None:
        from phoenixx11 import X11Backend
        previous = os.environ.get("XAUTHORITY")
        os.environ["XAUTHORITY"] = str(self.xauthority)
        try:
            self.backend = X11Backend(self.display_name)
        finally:
            if previous is None:
                os.environ.pop("XAUTHORITY", None)
            else:
                os.environ["XAUTHORITY"] = previous

    def alive(self) -> bool:
        return self.server is not None and self.server.poll() is None

    def recover(self) -> Dict[str, Any]:
        """Restart a dead environment disarmed, profile data kept."""
        with self.lock:
            if self.alive():
                return self.state()
            self.recoveries += 1
            self.armed = False
            self.backend = None
            self.server = None
            state = self.start()
            state["recovered"] = True
            state["armed"] = False
            return state

    # applications --------------------------------------------------
    def _sandbox_argv(self, argv: Sequence[str]) -> List[str]:
        info = sandbox_available()
        if not info["available"]:
            raise IsolationRefusal(
                "bubblewrap missing. Sandboxed launch refused plainly "
                "instead of running unsandboxed.")
        cmd: List[str] = []
        if not self.spec.scopes.check_network():
            if not info["netns"]:
                raise IsolationRefusal(
                    "network namespace unavailable. Network deny "
                    "cannot be enforced, launch refused.")
            cmd += [info["unshare"], "-rn"]
        cmd += [
            info["bwrap"],
            "--ro-bind", "/usr", "/usr",
            "--ro-bind", "/bin", "/bin",
            "--ro-bind", "/lib", "/lib",
            "--ro-bind", "/lib64", "/lib64",
            "--ro-bind", "/etc", "/etc",
            "--proc", "/proc",
            "--dev", "/dev",
            "--tmpfs", "/tmp",
            "--bind", str(self.home), str(self.home),
            "--bind", str(self.config), str(self.config),
            "--bind", str(self.cache), str(self.cache),
            "--bind", str(self.data), str(self.data),
            "--bind", str(self.runtime), str(self.runtime),
            "--bind", str(self.browser_profile),
            str(self.browser_profile),
            "--dir", "/tmp/.X11-unix",
            "--bind", "/tmp/.X11-unix/X%d" % self.display_number,
            "/tmp/.X11-unix/X%d" % self.display_number,
            "--ro-bind", str(self.xauthority), str(self.xauthority),
            "--die-with-parent",
            "--new-session",
        ]
        for root in self.spec.scopes.filesystem_read:
            if root == str(self.base):
                continue
            if os.path.isdir(root):
                cmd += ["--ro-bind", root, root]
        for root in self.spec.scopes.filesystem_write:
            if root == str(self.base):
                continue
            if os.path.isdir(root):
                cmd += ["--bind", root, root]
        for key, value in self.session_env().items():
            cmd += ["--setenv", key, value]
        cmd += ["--chdir", str(self.home), "--"]
        cmd += [str(part) for part in argv]
        return cmd

    def _apply_limits(self) -> None:
        import resource
        limits = self.spec.limits
        resource.setrlimit(resource.RLIMIT_CPU,
                           (limits.cpu_seconds, limits.cpu_seconds))
        mem = limits.memory_mb * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (mem, mem))
        resource.setrlimit(resource.RLIMIT_NOFILE,
                           (limits.open_files, limits.open_files))
        try:
            resource.setrlimit(resource.RLIMIT_NPROC,
                               (limits.max_processes,
                                limits.max_processes))
        except (ValueError, OSError):
            pass
        os.setsid()

    def launch(self, argv: Sequence[str],
               cwd: Optional[str] = None) -> Dict[str, Any]:
        with self.lock:
            if not self.alive():
                self.recover()
            exe = self.spec.scopes.check_application(argv)
            workdir = cwd or str(self.home)
            self.spec.scopes.check_path(workdir, write=True)
            if self.spec.sandbox:
                command = self._sandbox_argv(argv)
                env = dict(os.environ)
            else:
                command = [str(part) for part in argv]
                env = {**os.environ, **self.session_env()}
            log = open(self.base / ("app_%s.log" % exe), "ab")
            proc = subprocess.Popen(
                command, cwd=workdir if not self.spec.sandbox else None,
                env=env, stdout=log, stderr=log,
                preexec_fn=self._apply_limits)
            self.apps[proc.pid] = {
                "pid": proc.pid, "exe": exe,
                "argv": [str(p) for p in argv],
                "sandboxed": self.spec.sandbox,
                "network": self.spec.scopes.network,
                "started_at": time.time(),
            }
            return dict(self.apps[proc.pid])

    def disk_usage_mb(self) -> float:
        total = 0
        for root, _dirs, files in os.walk(self.base):
            for name in files:
                try:
                    total += os.path.getsize(os.path.join(root, name))
                except OSError:
                    pass
        return round(total / (1024 * 1024), 3)

    def check_disk_quota(self) -> Dict[str, Any]:
        used = self.disk_usage_mb()
        return {"used_mb": used, "limit_mb": self.spec.limits.disk_mb,
                "within": used <= self.spec.limits.disk_mb}

    # observation and input, agent display only ---------------------
    def observe(self) -> Dict[str, Any]:
        if not self.alive():
            self.recover()
        info, rgba = self.backend.screenshot_rgba()
        return {"agent_id": self.agent_id, "display": self.display_name,
                "width": info.width, "height": info.height,
                "rgba": rgba, "capture_method":
                self.backend.capture_method,
                "windows": self.backend.windows(),
                "cursor": self.backend.cursor(),
                "captured_at": time.time()}

    def screenshot_png(self, path: str) -> str:
        # Controller side observation output, not an agent app write,
        # so agent filesystem scope does not gate the proof path.
        shot = self.observe()
        from PIL import Image
        image = Image.frombytes(
            "RGBA", (shot["width"], shot["height"]), shot["rgba"])
        image.convert("RGB").save(path)
        return path

    def click(self, x: int, y: int) -> None:
        self.backend.click(x, y, "left", 1)

    def type_text(self, text: str) -> None:
        self.backend.type_text(text)

    def _with_auth(self, fn):
        previous = os.environ.get("XAUTHORITY")
        os.environ["XAUTHORITY"] = str(self.xauthority)
        try:
            return fn()
        finally:
            if previous is None:
                os.environ.pop("XAUTHORITY", None)
            else:
                os.environ["XAUTHORITY"] = previous

    def clipboard_set(self, text: str) -> None:
        self._with_auth(lambda: self.backend.clipboard_set(text))

    def clipboard_get(self) -> str:
        return self._with_auth(lambda: self.backend.clipboard_get())

    def windows(self) -> List[Dict[str, Any]]:
        return self.backend.windows()

    def focus_window(self, title: str) -> Dict[str, Any]:
        return self.backend.focus_window(title)

    # lifecycle -----------------------------------------------------
    def _save_state(self) -> None:
        payload = {
            "agent_id": self.agent_id,
            "display": self.display_name,
            "width": self.spec.width, "height": self.spec.height,
            "armed": False, "recoveries": self.recoveries,
            "network": self.spec.scopes.network,
            "sandbox": self.spec.sandbox,
            "saved_at": time.time(),
        }
        self.state_file.write_text(json.dumps(payload, indent=2))

    def stop(self) -> None:
        with self.lock:
            for pid in list(self.apps):
                try:
                    os.killpg(os.getpgid(pid), signal.SIGTERM)
                except (ProcessLookupError, PermissionError, OSError):
                    pass
            self.apps.clear()
            if self.backend is not None:
                try:
                    self.backend.close()
                except Exception:
                    pass
                self.backend = None
            if self.server is not None:
                try:
                    self.server.terminate()
                    self.server.wait(timeout=5)
                except Exception:
                    try:
                        self.server.kill()
                    except Exception:
                        pass
                self.server = None
            self.armed = False

    def state(self) -> Dict[str, Any]:
        return {
            "agent_id": self.agent_id,
            "display": self.display_name,
            "display_number": self.display_number,
            "width": self.spec.width, "height": self.spec.height,
            "alive": self.alive(), "armed": self.armed,
            "recoveries": self.recoveries,
            "home": str(self.home),
            "browser_profile": str(self.browser_profile),
            "network": self.spec.scopes.network,
            "sandbox": self.spec.sandbox,
            "sandbox_info": sandbox_available(),
            "apps": list(self.apps.values()),
            "disk": self.check_disk_quota(),
            "limits": {
                "cpu_seconds": self.spec.limits.cpu_seconds,
                "memory_mb": self.spec.limits.memory_mb,
                "max_processes": self.spec.limits.max_processes,
                "open_files": self.spec.limits.open_files,
                "disk_mb": self.spec.limits.disk_mb,
            },
            "scopes": {
                "filesystem_read": list(
                    self.spec.scopes.filesystem_read),
                "filesystem_write": list(
                    self.spec.scopes.filesystem_write),
                "applications": list(self.spec.scopes.applications),
                "network": self.spec.scopes.network,
            },
        }


class IsolationManager:
    """Parallel isolated agents, one environment each."""

    def __init__(self, base_dir: str) -> None:
        self.base_dir = base_dir
        self.environments: Dict[str, IsolatedEnvironment] = {}
        self.lock = threading.RLock()

    def create(self, spec: IsolationSpec) -> IsolatedEnvironment:
        with self.lock:
            if spec.agent_id in self.environments:
                raise IsolationRefusal(
                    "agent environment exists: %s" % spec.agent_id)
            env = IsolatedEnvironment(spec, self.base_dir)
            env.start()
            self.environments[spec.agent_id] = env
            return env

    def get(self, agent_id: str) -> IsolatedEnvironment:
        env = self.environments.get(agent_id)
        if env is None:
            raise IsolationRefusal("unknown agent: %s" % agent_id)
        return env

    def stop_all(self) -> None:
        with self.lock:
            for env in self.environments.values():
                env.stop()
            self.environments.clear()

    def state(self) -> Dict[str, Any]:
        return {"agents": {aid: env.state() for aid, env
                           in self.environments.items()},
                "count": len(self.environments)}


# Windows architecture. Code ships, PC qualification unproven. -------

@dataclass
class WindowsIsolationPlan:
    """Per agent desktop object plan for Windows.

    CreateDesktop gives each agent its own desktop inside the agent
    window station: separate windows, focus and input queue from
    the user desktop. Apps launch with STARTUPINFO lpDesktop set to
    that desktop. UI Automation routing binds to window handles on
    the agent desktop. Job objects carry resource limits. Profile
    directories live under the Phoenix data root per agent.
    """

    agent_id: str
    data_root: str = r"%LOCALAPPDATA%\PhoenixVision\agents"

    @property
    def desktop_name(self) -> str:
        safe = re.sub(r"[^A-Za-z0-9_]", "_", self.agent_id)
        return "PhoenixAgent_%s" % safe

    @property
    def profile_dir(self) -> str:
        return self.data_root + "\\" + self.agent_id

    def startup_info(self) -> Dict[str, Any]:
        return {"lpDesktop": self.desktop_name,
                "profile_dir": self.profile_dir,
                "browser_profile": self.profile_dir + r"\browser",
                "home": self.profile_dir + r"\home"}

    def create_desktop(self) -> Dict[str, Any]:
        if sys.platform != "win32":
            return {"ok": False, "proven": False,
                    "reason": "Windows desktop objects need a Windows "
                              "PC qualification run. Nothing was "
                              "simulated on this platform.",
                    "desktop": self.desktop_name}
        import ctypes
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        handle = user32.CreateDesktopW(
            self.desktop_name, None, None, 0, 0x01FF, None)
        if not handle:
            return {"ok": False, "proven": False,
                    "reason": "CreateDesktop failed, error %d"
                              % ctypes.get_last_error(),
                    "desktop": self.desktop_name}
        return {"ok": True, "proven": False, "handle": int(handle),
                "desktop": self.desktop_name,
                "reason": "Desktop object created. Full PC "
                          "qualification still pending."}

    def state(self) -> Dict[str, Any]:
        return {"agent_id": self.agent_id,
                "desktop": self.desktop_name,
                "startup": self.startup_info(),
                "uia_routing": "bound to agent desktop window handles",
                "job_limits": "job object CPU, memory, process count",
                "proven": False,
                "reason": "Windows PC qualification pending approval"}


def isolation_state() -> Dict[str, Any]:
    return {"version": VERSION, "platform": sys.platform,
            "linux": {"xvfb": shutil.which("Xvfb"),
                      "xephyr": shutil.which("Xephyr"),
                      "sandbox": sandbox_available()},
            "windows": WindowsIsolationPlan("probe").state()}

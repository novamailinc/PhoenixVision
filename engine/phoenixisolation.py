#!/usr/bin/env python3
"""Phoenix Vision isolated execution environment per agent.

Isolation is the whole environment, not merely the cursor. Every
agent thread gets its own execution world:

Linux, proven on this machine:
  * A separate X server per agent, unix socket only, per agent X
    authority cookie, so no agent can see or inject into another
    agent display or the user display.
  * Own session: DISPLAY, XAUTHORITY, HOME, XDG config, cache, data
    and runtime dirs, browser profile dir, all inside the agent
    profile tree and nowhere else. The environment handed to apps
    is built from an allowlist, never inherited wholesale, so host
    secrets cannot leak into an agent app.
  * Own focus, clipboard selections, window list and observation
    stream, because they live on the agent X server.
  * Input through XTest on the agent display only, bounds checked
    against the agent display size. The user cursor is never moved
    by a background agent.
  * Process sandbox for launched apps: bubblewrap filesystem view
    with narrow system binds, pid, ipc and uts namespaces, a
    network namespace when network scope is deny, cleared
    environment, dropped capabilities, and mount order that puts
    scope roots first and the agent profile, X socket and X
    authority last so a broad scope root cannot shadow them. When
    bubblewrap or the needed namespaces are unavailable the launch
    refuses plainly instead of pretending.
  * Resource limits per launched app: CPU seconds, address space,
    open files, process count and file size through rlimits, plus
    a disk quota checked before launch.
  * Permission scopes: filesystem roots, a nonempty application
    allowlist matched on resolved executable paths, and network
    mode are checked before every launch. Path traversal outside a
    scope root is refused.
  * Lifecycle: launched processes are tracked as process objects
    with recorded identity, finished apps are reaped, and stop
    signals only verified process groups of tracked apps.
  * Crash recovery: a dead X server or app is detected, the
    environment restarts disarmed, profile data survives, and the
    recovery is recorded. Armed control never survives restart.

Windows architecture lives in phoenixwindows_isolation. Shared
real desktop full takeover stays the single agent mode. Parallel
agents run isolated. That is the whole point.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

VERSION = "5.0.2"

AGENT_ID_RE = re.compile(
    r"^[A-Za-z0-9]([A-Za-z0-9_-]{0,62}[A-Za-z0-9])?$")
DISPLAY_BASE = 120
DISPLAY_SPAN = 400
SAFE_PATH = "/usr/local/bin:/usr/bin:/bin"
LANG_RE = re.compile(r"^[A-Za-z]{1,3}(_[A-Za-z]{2})?(\.[A-Za-z0-9-]+)?$")
MAX_ARGV_ITEMS = 128
MAX_ARGV_ITEM = 8192
MAX_TEXT_INPUT = 10000
MAX_CLIPBOARD = 100000
MAX_ACTIVE_APPS = 32
RESERVED_AGENT_IDS = {
    "con", "prn", "aux", "nul",
    "com1", "com2", "com3", "com4", "com5", "com6", "com7",
    "com8", "com9", "lpt1", "lpt2", "lpt3", "lpt4", "lpt5",
    "lpt6", "lpt7", "lpt8", "lpt9",
}

_XAUTH_LOCK = threading.RLock()
_NAMESPACE_CACHE: Dict[Tuple[Any, ...], Optional[Tuple[List[str], List[str]]]] = {}
_NAMESPACE_LOCK = threading.Lock()


class IsolationRefusal(RuntimeError):
    """A launch or action refused by scope, named plainly."""


def validate_agent_id(agent_id: Any) -> str:
    if not isinstance(agent_id, str) or not AGENT_ID_RE.match(agent_id):
        raise IsolationRefusal("bad agent id: %r" % (agent_id,))
    if agent_id.lower() in RESERVED_AGENT_IDS:
        raise IsolationRefusal("reserved agent id: %r" % agent_id)
    return agent_id


def agent_digest(agent_id: str) -> str:
    validate_agent_id(agent_id)
    return hashlib.sha256(agent_id.encode("utf-8")).hexdigest()[:12]


def agent_dir_name(agent_id: str) -> str:
    """Collision proof profile directory name for one exact id.

    Ids that differ only by case or separator style map to
    different directories and different desktop names, even on a
    case folding filesystem.
    """
    return "%s_%s" % (agent_id, agent_digest(agent_id))


def _check_int(name: str, value: Any, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise IsolationRefusal("%s must be an integer" % name)
    if not low <= value <= high:
        raise IsolationRefusal(
            "%s out of range %d to %d" % (name, low, high))
    return value


@dataclass
class ResourceLimits:
    cpu_seconds: int = 600
    memory_mb: int = 2048
    max_processes: int = 256
    open_files: int = 1024
    disk_mb: int = 4096

    def validate(self) -> None:
        _check_int("cpu_seconds", self.cpu_seconds, 1, 86400)
        _check_int("memory_mb", self.memory_mb, 16, 1048576)
        _check_int("max_processes", self.max_processes, 1, 4096)
        _check_int("open_files", self.open_files, 16, 65536)
        _check_int("disk_mb", self.disk_mb, 1, 1048576)


def _is_absolute(path: str) -> bool:
    if os.path.isabs(path):
        return True
    return bool(re.match(r"^[A-Za-z]:[\\/]", path)) or \
        path.startswith("\\\\")


def _norm(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def _inside(target: str, root: str) -> bool:
    target_n = _norm(target)
    root_n = _norm(root)
    if target_n == root_n:
        return True
    try:
        return os.path.commonpath([target_n, root_n]) == root_n
    except ValueError:
        return False


def resolve_executable(value: Any) -> str:
    """Resolve one executable reference to a real file path.

    A bare name resolves through a fixed search path on Linux and
    the host search path on Windows. A path form must be absolute.
    Relative path forms are refused because their meaning depends
    on a working directory the scope never approved.
    """
    if not isinstance(value, str) or not value or "\0" in value:
        raise IsolationRefusal("bad executable reference: %r" % (value,))
    if len(value) > MAX_ARGV_ITEM:
        raise IsolationRefusal("executable reference too long")
    has_separator = "/" in value or "\\" in value
    if has_separator:
        if not _is_absolute(value):
            raise IsolationRefusal(
                "executable path must be absolute: %s" % value)
        candidate = value
    else:
        search = os.environ.get("PATH", "") \
            if sys.platform == "win32" else SAFE_PATH
        found = shutil.which(value, path=search)
        if not found:
            raise IsolationRefusal(
                "executable not found on search path: %s" % value)
        candidate = found
    resolved = os.path.realpath(candidate)
    if not os.path.isfile(resolved):
        raise IsolationRefusal(
            "executable is not a file: %s" % value)
    if sys.platform != "win32" and not os.access(resolved, os.X_OK):
        raise IsolationRefusal(
            "executable is not executable: %s" % value)
    return resolved


@dataclass
class PermissionScopes:
    """What one agent may touch. Deny is the default posture."""

    filesystem_read: List[str] = field(default_factory=list)
    filesystem_write: List[str] = field(default_factory=list)
    applications: List[str] = field(default_factory=list)
    network: str = "deny"

    def validate(self) -> None:
        if self.network not in ("deny", "allow"):
            raise IsolationRefusal("network scope must be deny or allow")
        for label, roots in (("read", self.filesystem_read),
                             ("write", self.filesystem_write)):
            if not isinstance(roots, list):
                raise IsolationRefusal(
                    "filesystem %s roots must be a list" % label)
            for root in roots:
                if not isinstance(root, str) or not root \
                        or "\0" in root or not _is_absolute(root):
                    raise IsolationRefusal(
                        "filesystem %s root must be an absolute "
                        "path: %r" % (label, root))
        if not isinstance(self.applications, list):
            raise IsolationRefusal("applications must be a list")
        for app in self.applications:
            if not isinstance(app, str) or not app or "\0" in app:
                raise IsolationRefusal(
                    "bad application allowlist entry: %r" % (app,))

    def check_path(self, path: str, write: bool = False) -> str:
        self.validate()
        if not isinstance(path, str) or not path or "\0" in path:
            raise IsolationRefusal("bad path: %r" % (path,))
        if not _is_absolute(path):
            raise IsolationRefusal(
                "path must be absolute: %s" % path)
        roots = list(self.filesystem_write if write
                     else self.filesystem_read
                     + self.filesystem_write)
        target = os.path.realpath(path)
        for root in roots:
            if _inside(target, root):
                return target
        raise IsolationRefusal(
            "path outside agent scope: %s" % path)

    def resolved_applications(self) -> List[str]:
        resolved: List[str] = []
        for entry in self.applications:
            try:
                path = resolve_executable(entry)
            except IsolationRefusal:
                continue
            if _norm(path) not in [_norm(p) for p in resolved]:
                resolved.append(path)
        return resolved

    def check_application(self, argv: Sequence[str]) -> str:
        """Return the resolved executable path or refuse.

        The allowlist must be nonempty and the match is on the
        resolved path, so a same named binary planted in a writable
        directory never satisfies a system entry.
        """
        self.validate()
        if isinstance(argv, (str, bytes)) or not argv:
            raise IsolationRefusal("empty application command")
        if len(argv) > MAX_ARGV_ITEMS:
            raise IsolationRefusal("application command too long")
        for part in argv:
            if not isinstance(part, str) or "\0" in part \
                    or len(part) > MAX_ARGV_ITEM:
                raise IsolationRefusal(
                    "bad application argument: %r" % (part,))
        if not self.applications:
            raise IsolationRefusal(
                "application allowlist is empty, launch refused")
        exe = resolve_executable(argv[0])
        allowed = self.resolved_applications()
        if _norm(exe) not in [_norm(p) for p in allowed]:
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
        validate_agent_id(self.agent_id)
        _check_int("width", self.width, 320, 7680)
        _check_int("height", self.height, 240, 4320)
        if not isinstance(self.sandbox, bool):
            raise IsolationRefusal("sandbox must be a boolean")
        self.scopes.validate()
        self.limits.validate()


def _free_display(start: int = DISPLAY_BASE) -> int:
    for number in range(start, start + DISPLAY_SPAN):
        sock = Path("/tmp/.X11-unix/X%d" % number)
        lock = Path("/tmp/.X%d-lock" % number)
        if not sock.exists() and not lock.exists():
            return number
    raise IsolationRefusal("no free X display number")


def _probe_namespace(deny: bool, bwrap: Optional[str],
                     unshare: Optional[str]
                     ) -> Optional[Tuple[List[str], List[str]]]:
    """Probe which namespace combination this host truly enforces.

    The probe runs the real combination against a trivial command.
    A combination that cannot mount a private proc or cannot
    create the network namespace is not offered, and sandboxed
    launch refuses rather than running with a weaker view.
    """
    if not bwrap:
        return None
    key = (deny, bwrap, unshare)
    with _NAMESPACE_LOCK:
        if key in _NAMESPACE_CACHE:
            return _NAMESPACE_CACHE[key]
    inner = ["--unshare-pid", "--unshare-ipc", "--unshare-uts"]
    candidates: List[List[str]] = []
    if deny:
        if unshare:
            candidates = [[unshare, "-rn"], [unshare, "-n"]]
    else:
        candidates = []
        if unshare:
            candidates.append([unshare, "-r"])
        candidates.append([])
    true_cmd = shutil.which("true", path=SAFE_PATH) or "/bin/true"
    found: Optional[Tuple[List[str], List[str]]] = None
    for prefix in candidates:
        cmd = prefix + [bwrap] + inner + [
            "--clearenv", "--ro-bind", "/usr", "/usr",
            "--ro-bind", "/bin", "/bin",
            "--ro-bind", "/lib", "/lib",
            "--ro-bind", "/lib64", "/lib64",
            "--proc", "/proc", "--dev", "/dev",
            "--tmpfs", "/tmp", "--die-with-parent",
            "--new-session", "--cap-drop", "ALL",
            "--", true_cmd]
        try:
            probe = subprocess.run(cmd, capture_output=True,
                                   timeout=15)
        except Exception:
            continue
        if probe.returncode == 0:
            found = (prefix, inner)
            break
    with _NAMESPACE_LOCK:
        _NAMESPACE_CACHE[key] = found
    return found


def sandbox_available() -> Dict[str, Any]:
    bwrap = shutil.which("bwrap")
    unshare = shutil.which("unshare")
    allow_mode = _probe_namespace(False, bwrap, unshare)
    deny_mode = _probe_namespace(True, bwrap, unshare)
    return {"bwrap": bwrap, "unshare": unshare,
            "netns": deny_mode is not None,
            "pidns": allow_mode is not None,
            "available": bool(bwrap) and allow_mode is not None and deny_mode is not None}


def _safe_lang() -> str:
    lang = os.environ.get("LANG", "")
    if LANG_RE.match(lang):
        return lang
    return "C.UTF-8"


def host_minimal_env() -> Dict[str, str]:
    """Allowlisted environment for host side helper processes."""
    return {"PATH": SAFE_PATH, "LANG": _safe_lang()}


class IsolatedEnvironment:
    """One agent execution world on Linux."""

    def __init__(self, spec: IsolationSpec, base_dir: str) -> None:
        spec.validate()
        if not isinstance(base_dir, str) or not base_dir \
                or "\0" in base_dir:
            raise IsolationRefusal("bad base directory")
        self.spec = replace(
            spec,
            scopes=replace(
                spec.scopes,
                filesystem_read=list(spec.scopes.filesystem_read),
                filesystem_write=list(spec.scopes.filesystem_write),
                applications=list(spec.scopes.applications)),
            limits=replace(spec.limits))
        self.agent_id = spec.agent_id
        self.base_root = Path(os.path.realpath(base_dir))
        self.base = self.base_root / spec.agent_id
        self.home = self.base / "home"
        self.config = self.base / "config"
        self.cache = self.base / "cache"
        self.data = self.base / "data"
        self.runtime = self.base / "runtime"
        self.tmp = self.base / "tmp"
        self.browser_profile = self.base / "browser"
        # Inside the bound runtime dir, so a sandboxed app can
        # actually read its own cookie through the profile binds.
        self.xauthority = self.runtime / "Xauthority"
        self.state_file = self.base / "environment.json"
        self.display_number: Optional[int] = None
        self.display_name = ""
        self.server: Optional[subprocess.Popen] = None
        self._server_log: Any = None
        self.backend = None
        self.apps: Dict[int, Dict[str, Any]] = {}
        self._procs: Dict[int, subprocess.Popen] = {}
        self._logs: Dict[int, Any] = {}
        self._exits: List[Dict[str, Any]] = []
        self.armed = False
        self.stopped = False
        self.recoveries = 0
        self.started_at = 0.0
        self.lock = threading.RLock()
        self._cookie = ""
        for roots in (self.spec.scopes.filesystem_write,
                      self.spec.scopes.filesystem_read):
            if str(self.base) not in roots:
                roots.append(str(self.base))

    # profile and session ------------------------------------------
    def _profile_dirs(self) -> List[Path]:
        return [self.home, self.config, self.cache, self.data,
                self.runtime, self.tmp, self.browser_profile]

    def _make_profile(self) -> None:
        if self.base.is_symlink():
            raise IsolationRefusal(
                "agent profile base is a symlink, refused")
        self.base.mkdir(parents=True, exist_ok=True)
        if not _inside(str(self.base), str(self.base_root)):
            raise IsolationRefusal(
                "agent profile base escapes its root")
        for path in self._profile_dirs():
            if path.is_symlink():
                raise IsolationRefusal(
                    "agent profile directory is a symlink: %s" % path)
            path.mkdir(parents=True, exist_ok=True)
            if not _inside(str(path), str(self.base)):
                raise IsolationRefusal(
                    "agent profile directory escapes its base: %s"
                    % path)
            try:
                os.chmod(path, 0o700)
            except OSError:
                pass
        try:
            os.chmod(self.base, 0o700)
        except OSError:
            pass

    def session_env(self) -> Dict[str, str]:
        """Allowlisted session environment. Nothing is inherited
        beyond a fixed search path and a validated language tag."""
        return {
            "DISPLAY": self.display_name,
            "XAUTHORITY": str(self.xauthority),
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.config),
            "XDG_CACHE_HOME": str(self.cache),
            "XDG_DATA_HOME": str(self.data),
            "XDG_RUNTIME_DIR": str(self.runtime),
            "XDG_SESSION_TYPE": "x11",
            "TMPDIR": str(self.tmp),
            "USER": self.agent_id,
            "LOGNAME": self.agent_id,
            "PHOENIX_AGENT_ID": self.agent_id,
            "PHOENIX_BROWSER_PROFILE": str(self.browser_profile),
            "PATH": SAFE_PATH,
            "LANG": _safe_lang(),
        }

    # X server ------------------------------------------------------
    def _make_cookie(self) -> None:
        # Wildcard family entry: the sandbox changes the host name,
        # so a host bound cookie entry never matches inside it and
        # every sandboxed app is refused by its own display. The
        # cookie itself stays secret, per agent, mode 600.
        cookie = secrets.token_bytes(16)
        self._cookie = cookie.hex()
        if self.xauthority.is_symlink():
            raise IsolationRefusal("X authority path is a symlink")
        self.xauthority.parent.mkdir(parents=True, exist_ok=True)
        number = str(self.display_number or 0).encode()
        name = b"MIT-MAGIC-COOKIE-1"

        def field(data: bytes) -> bytes:
            return len(data).to_bytes(2, "big") + data

        # One secret, three matching entries: wildcard for libXau,
        # host name for the coordinator backend, sandbox host name
        # for apps inside the namespace. Some client libraries
        # match family and address exactly and ignore wildcard.
        import socket as _socket
        hosts = {_socket.gethostname().encode(), b"phoenixagent"}
        entry = b"".join(
            [(65535).to_bytes(2, "big") + field(b"")
             + field(number) + field(name) + field(cookie)]
            + [(256).to_bytes(2, "big") + field(host)
               + field(number) + field(name) + field(cookie)
               for host in sorted(hosts)])
        fd = os.open(str(self.xauthority),
                     os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, entry)
        finally:
            os.close(fd)
        os.chmod(self.xauthority, 0o600)
        if self.xauthority.stat().st_size != len(entry):
            raise IsolationRefusal(
                "agent cookie write was incomplete")

    def start(self) -> Dict[str, Any]:
        with self.lock:
            if self.stopped:
                raise IsolationRefusal(
                    "agent environment was stopped and stays "
                    "stopped. Create a fresh environment.")
            if self.server is not None and self.server.poll() is None:
                return self.state()
            self._make_profile()
            xvfb = shutil.which("Xvfb")
            if not xvfb:
                raise IsolationRefusal(
                    "Xvfb missing. Isolated display cannot start. "
                    "Nothing was simulated.")
            last_reason = "X server start failed"
            for _attempt in range(5):
                self.display_number = _free_display()
                self.display_name = ":%d" % self.display_number
                self._make_cookie()
                log_path = self.base / "xserver.log"
                if log_path.is_symlink():
                    raise IsolationRefusal(
                        "X server log path is a symlink")
                self._server_log = open(log_path, "ab")
                env = host_minimal_env()
                env["HOME"] = str(self.home)
                self.server = subprocess.Popen(
                    [xvfb, self.display_name, "-screen", "0",
                     "%dx%dx24" % (self.spec.width,
                                   self.spec.height),
                     "-nolisten", "tcp",
                     "-auth", str(self.xauthority)],
                    stdout=self._server_log,
                    stderr=self._server_log,
                    env=env, cwd=str(self.home),
                    start_new_session=True)
                deadline = time.time() + 15
                sock_path = Path(
                    "/tmp/.X11-unix/X%d" % self.display_number)
                ready = False
                while time.time() < deadline:
                    if self.server.poll() is not None:
                        last_reason = (
                            "X server exited during start, "
                            "see xserver.log")
                        break
                    if sock_path.exists():
                        ready = True
                        break
                    time.sleep(0.05)
                else:
                    last_reason = "X server socket never appeared"
                if ready:
                    try:
                        self._connect_backend()
                    except Exception as exc:
                        last_reason = (
                            "agent display connect failed: %s" % exc)
                        ready = False
                if ready:
                    self.armed = False
                    self.started_at = time.time()
                    self._save_state()
                    return self.state()
                self._stop_server()
            raise IsolationRefusal(last_reason)

    def _connect_backend(self) -> None:
        from phoenixx11 import X11Backend
        with _XAUTH_LOCK:
            previous = os.environ.get("XAUTHORITY")
            os.environ["XAUTHORITY"] = str(self.xauthority)
            try:
                self.backend = X11Backend(
                    self.display_name, str(self.xauthority))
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
            if self.stopped:
                raise IsolationRefusal(
                    "agent environment was stopped and stays "
                    "stopped. Create a fresh environment.")
            if self.alive():
                return self.state()
            self.recoveries += 1
            self.armed = False
            self._stop_apps()
            if self.backend is not None:
                try:
                    self.backend.close()
                except Exception:
                    pass
                self.backend = None
            self._stop_server()
            state = self.start()
            state["recovered"] = True
            state["armed"] = False
            return state

    # applications --------------------------------------------------
    def _bound_writable_roots(self) -> List[str]:
        roots = [str(p) for p in self._profile_dirs()]
        roots += [os.path.realpath(r) for r in
                  self.spec.scopes.filesystem_write
                  if os.path.realpath(r) != str(self.base)]
        return roots

    def _check_cwd(self, cwd: Optional[str]) -> str:
        workdir = cwd if cwd is not None else str(self.home)
        resolved = self.spec.scopes.check_path(workdir, write=True)
        if not os.path.isdir(resolved):
            raise IsolationRefusal(
                "working directory does not exist: %s" % workdir)
        if self.spec.sandbox and not any(
                _inside(resolved, root)
                for root in self._bound_writable_roots()):
            raise IsolationRefusal(
                "working directory is not inside a bound writable "
                "agent directory: %s" % workdir)
        return resolved

    def _sandbox_argv(self, argv: Sequence[str], exe: str,
                      cwd: str) -> List[str]:
        if self.display_number is None:
            raise IsolationRefusal(
                "agent display is not started, launch refused")
        deny = not self.spec.scopes.check_network()
        bwrap = shutil.which("bwrap")
        unshare = shutil.which("unshare")
        mode = _probe_namespace(deny, bwrap, unshare)
        if not bwrap or mode is None:
            raise IsolationRefusal(
                "bubblewrap with pid, ipc and uts namespaces"
                + (" and a network namespace" if deny else "")
                + " is unavailable. Sandboxed launch refused "
                "plainly instead of running weaker.")
        prefix, inner = mode
        cmd: List[str] = list(prefix) + [bwrap] + list(inner) + [
            "--clearenv",
            "--die-with-parent",
            "--new-session",
            "--cap-drop", "ALL",
            "--hostname", "phoenixagent",
        ]
        for system_dir in ("/usr", "/bin", "/lib", "/lib64"):
            if os.path.exists(system_dir):
                cmd += ["--ro-bind", system_dir, system_dir]
        etc_files = ["/etc/passwd", "/etc/group",
                     "/etc/nsswitch.conf", "/etc/localtime",
                     "/etc/fonts"]
        if not deny:
            etc_files += ["/etc/resolv.conf", "/etc/hosts",
                          "/etc/ssl/certs",
                          "/etc/ca-certificates.conf"]
        for path in etc_files:
            if os.path.exists(path):
                cmd += ["--ro-bind", path, path]
        cmd += [
            "--proc", "/proc",
            "--dev", "/dev",
            "--tmpfs", "/tmp",
            "--tmpfs", "/run",
            "--tmpfs", "/var/tmp",
        ]
        scope_binds: List[Tuple[int, int, str, bool]] = []
        for write, roots in (
                (False, self.spec.scopes.filesystem_read),
                (True, self.spec.scopes.filesystem_write)):
            for root in roots:
                resolved = os.path.realpath(root)
                if resolved == str(self.base):
                    continue
                if _inside(resolved, str(self.base)):
                    raise IsolationRefusal(
                        "filesystem scope root inside the agent "
                        "profile is already covered and cannot be "
                        "narrowed by a later bind: %s" % root)
                if resolved == os.sep or (
                        _inside(str(self.base), resolved)
                        and resolved != str(self.base)):
                    raise IsolationRefusal(
                        "filesystem scope root is too broad and "
                        "would expose other agents: %s" % root)
                if not os.path.exists(resolved):
                    raise IsolationRefusal(
                        "filesystem scope root does not exist: %s"
                        % root)
                depth = len(Path(resolved).parts)
                scope_binds.append(
                    (depth, 1 if write else 0, resolved, write))
        seen: Dict[str, bool] = {}
        for _depth, _order, resolved, write in sorted(scope_binds):
            if seen.get(resolved) is write:
                continue
            seen[resolved] = write
            cmd += ["--bind" if write else "--ro-bind",
                    resolved, resolved]
        for path in self._profile_dirs():
            cmd += ["--bind", str(path), str(path)]
        socket_path = "/tmp/.X11-unix/X%d" % self.display_number
        cmd += ["--dir", "/tmp/.X11-unix",
                "--bind", socket_path, socket_path,
                "--ro-bind", str(self.xauthority),
                str(self.xauthority)]
        for key, value in sorted(self.session_env().items()):
            cmd += ["--setenv", key, value]
        cmd += ["--chdir", cwd, "--", exe]
        cmd += [str(part) for part in argv[1:]]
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
        fsize = limits.disk_mb * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_FSIZE, (fsize, fsize))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        try:
            resource.setrlimit(resource.RLIMIT_NPROC,
                               (limits.max_processes,
                                limits.max_processes))
        except (ValueError, OSError):
            pass

    @staticmethod
    def _process_identity(pid: int) -> Optional[Dict[str, int]]:
        try:
            raw = Path("/proc/%d/stat" % pid).read_text()
        except OSError:
            return None
        tail = raw.rpartition(")")[2].split()
        if len(tail) < 20:
            return None
        try:
            return {"start_time": int(tail[19]),
                    "pgid": int(tail[2]),
                    "session": int(tail[3])}
        except ValueError:
            return None

    def reap_apps(self) -> List[Dict[str, Any]]:
        reaped: List[Dict[str, Any]] = []
        for pid, proc in list(self._procs.items()):
            returncode = proc.poll()
            if returncode is None:
                continue
            info = dict(self.apps.pop(pid, {"pid": pid}))
            info["returncode"] = returncode
            info["exited_at"] = time.time()
            self._procs.pop(pid, None)
            log = self._logs.pop(pid, None)
            if log is not None:
                try:
                    log.close()
                except Exception:
                    pass
            self._exits.append(info)
            reaped.append(info)
        self._exits = self._exits[-32:]
        return reaped

    def launch(self, argv: Sequence[str],
               cwd: Optional[str] = None) -> Dict[str, Any]:
        with self.lock:
            if self.stopped:
                raise IsolationRefusal(
                    "agent environment was stopped, launch refused")
            exe = self.spec.scopes.check_application(argv)
            self._make_profile()
            workdir = self._check_cwd(cwd)
            self.reap_apps()
            if len(self._procs) >= MAX_ACTIVE_APPS:
                raise IsolationRefusal(
                    "too many active agent applications")
            quota = self.check_disk_quota()
            if not quota["within"]:
                raise IsolationRefusal(
                    "agent disk quota exceeded: %s of %s MB used, "
                    "launch refused" % (quota["used_mb"],
                                        quota["limit_mb"]))
            if not self.alive():
                self.recover()
            if self.spec.sandbox:
                command = self._sandbox_argv(argv, exe, workdir)
                env = host_minimal_env()
                host_cwd = str(self.home)
            else:
                command = [exe] + [str(p) for p in argv[1:]]
                env = self.session_env()
                host_cwd = workdir
            log_name = "app_%s.log" % re.sub(
                r"[^A-Za-z0-9_.-]", "_", os.path.basename(exe))
            log_path = self.base / log_name
            if log_path.is_symlink():
                raise IsolationRefusal("app log path is a symlink")
            log = open(log_path, "ab")
            try:
                proc = subprocess.Popen(
                    command, cwd=host_cwd, env=env,
                    stdout=log, stderr=log,
                    stdin=subprocess.DEVNULL,
                    start_new_session=True,
                    preexec_fn=self._apply_limits)
            except Exception:
                log.close()
                raise
            identity = self._process_identity(proc.pid) or {}
            info = {
                "pid": proc.pid,
                "pgid": identity.get("pgid", proc.pid),
                "start_time": identity.get("start_time"),
                "exe": os.path.basename(exe),
                "executable": exe,
                "argv": [exe] + [str(p) for p in argv[1:]],
                "cwd": workdir,
                "sandboxed": self.spec.sandbox,
                "network": self.spec.scopes.network,
                "started_at": time.time(),
            }
            self.apps[proc.pid] = info
            self._procs[proc.pid] = proc
            self._logs[proc.pid] = log
            return dict(info)

    def disk_usage_mb(self) -> float:
        total = 0
        for root, dirs, files in os.walk(self.base):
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

    def check_disk_quota(self) -> Dict[str, Any]:
        used = self.disk_usage_mb()
        return {"used_mb": used, "limit_mb": self.spec.limits.disk_mb,
                "within": used <= self.spec.limits.disk_mb}

    def enforce_disk_quota(self) -> Dict[str, Any]:
        quota = self.check_disk_quota()
        if not quota["within"]:
            self._stop_apps()
            quota["apps_stopped"] = True
        else:
            quota["apps_stopped"] = False
        return quota

    # observation and input, agent display only ---------------------
    def _require_backend(self) -> Any:
        if self.stopped:
            raise IsolationRefusal(
                "agent environment was stopped and stays stopped")
        if not self.alive():
            self.recover()
        if self.backend is None:
            raise IsolationRefusal(
                "agent display backend is unavailable")
        return self.backend

    def observe(self) -> Dict[str, Any]:
        backend = self._require_backend()
        info, rgba = backend.screenshot_rgba()
        return {"agent_id": self.agent_id, "display": self.display_name,
                "width": info.width, "height": info.height,
                "rgba": rgba, "capture_method":
                backend.capture_method,
                "windows": backend.windows(),
                "cursor": backend.cursor(),
                "captured_at": time.time()}

    def screenshot_png(self, path: str) -> str:
        target = self.spec.scopes.check_path(path, write=True)
        if not target.lower().endswith(".png"):
            raise IsolationRefusal(
                "screenshot path must end with .png")
        parent = os.path.dirname(target)
        if not os.path.isdir(parent):
            raise IsolationRefusal(
                "screenshot directory does not exist: %s" % parent)
        shot = self.observe()
        from PIL import Image
        image = Image.frombytes(
            "RGBA", (shot["width"], shot["height"]), shot["rgba"])
        image.convert("RGB").save(target)
        return target

    def click(self, x: int, y: int) -> None:
        _check_int("x", x, 0, self.spec.width - 1)
        _check_int("y", y, 0, self.spec.height - 1)
        self._require_backend().click(x, y, "left", 1)

    def type_text(self, text: str) -> None:
        if not isinstance(text, str) or not text:
            raise IsolationRefusal("type text must be nonempty text")
        if len(text) > MAX_TEXT_INPUT or "\0" in text:
            raise IsolationRefusal("type text is too long or invalid")
        self._require_backend().type_text(text)

    def _with_auth(self, fn):
        with _XAUTH_LOCK:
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
        if not isinstance(text, str) or len(text) > MAX_CLIPBOARD \
                or "\0" in text:
            raise IsolationRefusal("clipboard text is invalid")
        backend = self._require_backend()
        self._with_auth(lambda: backend.clipboard_set(text))

    def clipboard_get(self) -> str:
        backend = self._require_backend()
        return self._with_auth(lambda: backend.clipboard_get())

    def windows(self) -> List[Dict[str, Any]]:
        return self._require_backend().windows()

    def focus_window(self, title: str) -> Dict[str, Any]:
        if not isinstance(title, str) or not title.strip() \
                or len(title) > 512 or "\0" in title:
            raise IsolationRefusal("bad window title")
        return self._require_backend().focus_window(title)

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
        if self.state_file.is_symlink():
            raise IsolationRefusal("environment state path is a symlink")
        self.state_file.write_text(json.dumps(payload, indent=2))

    def _signal_app(self, pid: int, proc: subprocess.Popen,
                    sig: int) -> None:
        if proc.poll() is not None:
            return
        info = self.apps.get(pid, {})
        identity = self._process_identity(pid)
        recorded = info.get("start_time")
        if identity is not None and recorded is not None \
                and identity["start_time"] != recorded:
            return
        pgid = identity["pgid"] if identity else info.get("pgid")
        if pgid == pid:
            try:
                os.killpg(pgid, sig)
                return
            except (ProcessLookupError, PermissionError, OSError):
                pass
        try:
            if sig == signal.SIGKILL:
                proc.kill()
            else:
                proc.terminate()
        except (ProcessLookupError, PermissionError, OSError):
            pass

    def _stop_apps(self, grace: float = 3.0) -> None:
        self.reap_apps()
        for pid, proc in list(self._procs.items()):
            self._signal_app(pid, proc, signal.SIGTERM)
        deadline = time.time() + grace
        while time.time() < deadline and self._procs:
            self.reap_apps()
            if not self._procs:
                break
            time.sleep(0.05)
        for pid, proc in list(self._procs.items()):
            self._signal_app(pid, proc, signal.SIGKILL)
        for pid, proc in list(self._procs.items()):
            try:
                proc.wait(timeout=5)
            except Exception:
                pass
        self.reap_apps()

    def _stop_server(self) -> None:
        if self.server is not None:
            try:
                if self.server.poll() is None:
                    self.server.terminate()
                    self.server.wait(timeout=5)
            except Exception:
                try:
                    self.server.kill()
                    self.server.wait(timeout=5)
                except Exception:
                    pass
            self.server = None
        if self._server_log is not None:
            try:
                self._server_log.close()
            except Exception:
                pass
            self._server_log = None

    def stop(self) -> None:
        with self.lock:
            self.stopped = True
            self._stop_apps()
            if self.backend is not None:
                try:
                    self.backend.close()
                except Exception:
                    pass
                self.backend = None
            self._stop_server()
            self.armed = False

    def state(self) -> Dict[str, Any]:
        with self.lock:
            self.reap_apps()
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
                "apps": [dict(a) for a in self.apps.values()],
                "exits": [dict(e) for e in self._exits],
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
                    "applications": list(
                        self.spec.scopes.applications),
                    "resolved_applications":
                        self.spec.scopes.resolved_applications(),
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
            validate_agent_id(spec.agent_id)
            if spec.agent_id in self.environments:
                raise IsolationRefusal(
                    "agent environment exists: %s" % spec.agent_id)
            env = IsolatedEnvironment(spec, self.base_dir)
            try:
                env.start()
            except Exception:
                env.stop()
                raise
            self.environments[spec.agent_id] = env
            return env

    def get(self, agent_id: str) -> IsolatedEnvironment:
        validate_agent_id(agent_id)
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


# Windows plan summary. The full Windows host lives in
# phoenixwindows_isolation and fails closed where enforcement is
# unavailable.

@dataclass
class WindowsIsolationPlan:
    agent_id: str
    data_root: str = r"%LOCALAPPDATA%\PhoenixVision\agents"

    def __post_init__(self) -> None:
        validate_agent_id(self.agent_id)

    @property
    def desktop_name(self) -> str:
        return "PhoenixAgent_%s" % agent_dir_name(self.agent_id)

    @property
    def station_name(self) -> str:
        return "PhoenixStation_%s" % agent_dir_name(self.agent_id)

    @property
    def profile_dir(self) -> str:
        return self.data_root + "\\" + agent_dir_name(self.agent_id)

    def startup_info(self) -> Dict[str, Any]:
        return {"lpDesktop": "%s\\%s" % (self.station_name,
                                         self.desktop_name),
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
        return {"ok": False, "proven": False,
                "reason": "Use WindowsIsolatedEnvironment, which "
                          "creates the station, desktop and job in "
                          "the agent host and fails closed.",
                "desktop": self.desktop_name}

    def state(self) -> Dict[str, Any]:
        return {"agent_id": self.agent_id,
                "station": self.station_name,
                "desktop": self.desktop_name,
                "startup": self.startup_info(),
                "uia_routing": "bound to agent desktop window handles",
                "job_limits": "job object CPU time, memory, "
                              "process count, kill on close",
                "proven": False,
                "reason": "Windows PC qualification pending approval"}


def isolation_state() -> Dict[str, Any]:
    return {"version": VERSION, "platform": sys.platform,
            "linux": {"xvfb": shutil.which("Xvfb"),
                      "xephyr": shutil.which("Xephyr"),
                      "sandbox": sandbox_available()},
            "windows": WindowsIsolationPlan("probe").state()}

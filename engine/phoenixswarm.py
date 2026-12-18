#!/usr/bin/env python3
"""Phoenix Vision swarm coordinator.

Main Phoenix holds one coordinator. Seven reserve workers wait in a
pool. Each worker owns one isolated environment, one virtual cursor
context, one window list, one focus, one clipboard and one
observation stream. On Linux the environment is a separate X server
per worker, so parallel input never shares the user pointer. Tasks
run in parallel threads, one task per worker at a time, with a queue
for extra work and a reserve pool that refills as workers finish.

Windows honesty: the same coordinator shape maps to one window
station and desktop and job object per worker through
phoenixwindows_isolation. That path fails closed where enforcement
is unavailable and still needs a Windows PC qualification run. No
claim in this module turns a Linux proof into a Windows proof.
"""

from __future__ import annotations

import queue
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from phoenixcursor import CursorManager, RESERVED_CURSOR_COLORS
from phoenixisolation import (IsolationManager, IsolationRefusal,
                              IsolationSpec, PermissionScopes,
                              WindowsIsolationPlan, validate_agent_id)

SWARM_SIZE = 7
MAX_SWARM_SIZE = 16
WORKER_NAMES = ("atlas", "beacon", "comet", "delta", "ember",
                "flare", "glint", "harbor", "iris", "juniper",
                "kepler", "lumen", "mosaic", "nova", "onyx",
                "prism")
# Reserved identity colour per swarm agent, in worker order. The
# first seven are blue, red, orange, indigo, green, violet, gold.
WORKER_COLORS = tuple(name for name, rgb in RESERVED_CURSOR_COLORS)
WORKER_COLOR_RGB = dict(RESERVED_CURSOR_COLORS)


class SwarmRefusal(RuntimeError):
    """A swarm action refused plainly, with the reason named."""


@dataclass
class SwarmTask:
    task_id: str
    title: str
    run: Callable[[Any], Any]
    created_at: float = field(default_factory=time.time)
    started_at: float = 0.0
    finished_at: float = 0.0
    worker_id: str = ""
    status: str = "queued"
    result: Any = None
    error: str = ""

    def state(self) -> Dict[str, Any]:
        return {"task_id": self.task_id, "title": self.title,
                "status": self.status, "worker_id": self.worker_id,
                "created_at": self.created_at,
                "started_at": self.started_at,
                "finished_at": self.finished_at,
                "elapsed_ms": round(
                    (self.finished_at - self.started_at) * 1000.0, 3)
                if self.finished_at and self.started_at else None,
                "error": self.error}


@dataclass
class SwarmWorker:
    worker_id: str
    environment: Any
    cursor: Any
    status: str = "reserve"
    current_task: str = ""
    tasks_done: int = 0
    tasks_failed: int = 0
    last_error: str = ""

    def state(self) -> Dict[str, Any]:
        env = self.environment
        return {"worker_id": self.worker_id,
                "color_name": self.cursor.color_name,
                "color": list(self.cursor.color),
                "badge_text": self.cursor.badge_text,
                "status": self.status,
                "current_task": self.current_task,
                "tasks_done": self.tasks_done,
                "tasks_failed": self.tasks_failed,
                "last_error": self.last_error,
                "display": getattr(env, "display_name", ""),
                "alive": bool(env.alive()) if hasattr(env, "alive")
                else False,
                "armed": bool(getattr(env, "armed", False)),
                "home": str(getattr(env, "home", "")),
                "cursor": self.cursor.snapshot()}


class PhoenixSwarm:
    """Main Phoenix coordinator over a reserve pool of workers."""

    def __init__(self, base_dir: str, size: int = SWARM_SIZE,
                 width: int = 900, height: int = 620,
                 applications: Optional[List[str]] = None,
                 network: str = "deny") -> None:
        if isinstance(size, bool) or not isinstance(size, int) \
                or not 1 <= size <= MAX_SWARM_SIZE:
            raise SwarmRefusal("swarm size out of range")
        if network not in ("deny", "allow"):
            raise SwarmRefusal("network scope must be deny or allow")
        self.base_dir = base_dir
        self.size = size
        self.width = width
        self.height = height
        self.applications = list(applications or ["python3"])
        self.network = network
        self.manager = IsolationManager(base_dir)
        self.cursors = CursorManager(max_contexts=max(size, 1))
        self.cursors.set_mode("background")
        self.workers: Dict[str, SwarmWorker] = {}
        self.tasks: Dict[str, SwarmTask] = {}
        self.queue: "queue.Queue[SwarmTask]" = queue.Queue()
        self.lock = threading.RLock()
        self.started = False
        self.stopped = False
        self.threads: List[threading.Thread] = []
        self.started_at = 0.0

    def start(self) -> Dict[str, Any]:
        with self.lock:
            if self.started and not self.stopped:
                return self.state()
            if sys.platform == "win32":
                raise SwarmRefusal(
                    "Windows swarm needs the Windows isolation host "
                    "qualification run first. Nothing simulated.")
            created: List[str] = []
            try:
                for index in range(self.size):
                    worker_id = WORKER_NAMES[index]
                    validate_agent_id(worker_id)
                    spec = IsolationSpec(
                        agent_id=worker_id, width=self.width,
                        height=self.height,
                        scopes=PermissionScopes(
                            applications=list(self.applications),
                            network=self.network))
                    env = self.manager.create(spec)
                    cursor = self.cursors.create(
                        agent=worker_id,
                        context_id="swarm_" + worker_id,
                        x=60 + index * 18, y=60 + index * 14,
                        color=WORKER_COLORS[index],
                        badge_text=worker_id[0].upper())
                    cursor.set_state("idle", "reserve")
                    self.workers[worker_id] = SwarmWorker(
                        worker_id=worker_id, environment=env,
                        cursor=cursor)
                    created.append(worker_id)
            except Exception:
                self.stop_all()
                raise
            self.started = True
            self.stopped = False
            self.started_at = time.time()
            for worker_id in created:
                thread = threading.Thread(
                    target=self._worker_loop, args=(worker_id,),
                    name="phoenix_swarm_" + worker_id, daemon=True)
                thread.start()
                self.threads.append(thread)
            return self.state()

    def submit(self, title: str,
               run: Callable[[SwarmWorker], Any]) -> SwarmTask:
        if not isinstance(title, str) or not title.strip():
            raise SwarmRefusal("task title must be nonempty text")
        if not callable(run):
            raise SwarmRefusal("task runner must be callable")
        with self.lock:
            if not self.started or self.stopped:
                raise SwarmRefusal("swarm is not running")
            task = SwarmTask(task_id="task_" + uuid.uuid4().hex[:12],
                             title=title.strip(), run=run)
            self.tasks[task.task_id] = task
        self.queue.put(task)
        return task

    def _worker_loop(self, worker_id: str) -> None:
        worker = self.workers[worker_id]
        while not self.stopped:
            try:
                task = self.queue.get(timeout=0.2)
            except queue.Empty:
                continue
            if self.stopped:
                task.status = "cancelled"
                task.finished_at = time.time()
                self.queue.task_done()
                return
            with self.lock:
                worker.status = "working"
                worker.current_task = task.task_id
                task.worker_id = worker_id
                task.status = "running"
                task.started_at = time.time()
            worker.cursor.set_state("working", task.title[:48])
            try:
                task.result = task.run(worker)
                task.status = "done"
                worker.tasks_done += 1
                worker.cursor.set_state("done", "task complete")
            except Exception as exc:
                task.status = "failed"
                task.error = "%s: %s" % (type(exc).__name__, exc)
                worker.tasks_failed += 1
                worker.last_error = task.error
                worker.cursor.set_state("error", "task failed")
            finally:
                task.finished_at = time.time()
                with self.lock:
                    worker.status = "reserve"
                    worker.current_task = ""
                worker.cursor.set_state("idle", "reserve")
                self.queue.task_done()

    def wait_idle(self, timeout: float = 120.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            with self.lock:
                busy = any(w.status == "working"
                           for w in self.workers.values())
                pending = any(t.status in ("queued", "running")
                              for t in self.tasks.values())
            if not busy and not pending:
                return True
            time.sleep(0.05)
        return False

    def reserve_count(self) -> int:
        with self.lock:
            return sum(1 for w in self.workers.values()
                       if w.status == "reserve")

    def emergency_stop(self) -> Dict[str, Any]:
        """Disarm every worker and stop the whole swarm at once."""
        with self.lock:
            self.stopped = True
            for worker in self.workers.values():
                try:
                    worker.environment.armed = False
                except Exception:
                    pass
                worker.cursor.cancel_movement()
                worker.cursor.set_state("paused", "emergency stop")
                worker.status = "stopped"
        self.manager.stop_all()
        return self.state()

    def stop_all(self) -> None:
        self.emergency_stop()

    def state(self) -> Dict[str, Any]:
        with self.lock:
            workers = [w.state() for w in self.workers.values()]
            tasks = [t.state() for t in self.tasks.values()]
            return {"coordinator": "phoenix",
                    "platform": sys.platform,
                    "started": self.started,
                    "stopped": self.stopped,
                    "size": self.size,
                    "reserve": sum(1 for w in workers
                                   if w["status"] == "reserve"),
                    "working": sum(1 for w in workers
                                   if w["status"] == "working"),
                    "queue_depth": self.queue.qsize(),
                    "cursor_mode": self.cursors.mode,
                    "cursor_colors": {
                        w["worker_id"]: w["color_name"] for w in workers},
                    "user_cursor_untouched":
                        self.cursors.mode == "background",
                    "workers": workers, "tasks": tasks,
                    "windows": windows_swarm_plan(self.size)}


def windows_swarm_plan(size: int = SWARM_SIZE) -> Dict[str, Any]:
    """Honest Windows architecture, proven only on a Windows PC."""
    if isinstance(size, bool) or not isinstance(size, int) \
            or not 1 <= size <= MAX_SWARM_SIZE:
        raise SwarmRefusal("swarm size out of range")
    plans = [WindowsIsolationPlan(WORKER_NAMES[i]).state()
             for i in range(size)]
    return {"proven": False,
            "reason": "Windows PC qualification pending approval",
            "shape": "one window station and desktop and job "
                     "object and profile per worker, input routed "
                     "to that desktop window handles, clipboard "
                     "owned by that desktop, observation from that "
                     "desktop windows, virtual cursor overlay per "
                     "worker, main Phoenix coordinator queue",
            "limits": [
                "the real user desktop keeps one system pointer, "
                "so background workers must never share it",
                "some applications refuse a second instance or "
                "force one profile, those need per worker profile "
                "dirs or they stay single agent tasks",
                "global hotkeys and some tray and shell surfaces "
                "live on the user desktop only",
                "GPU and hardware accelerated windows can capture "
                "black on a hidden desktop, capture must verify "
                "pixels and fail plainly",
                "elevation boundaries still apply, a worker cannot "
                "drive an elevated window from a normal session",
            ],
            "workers": plans}

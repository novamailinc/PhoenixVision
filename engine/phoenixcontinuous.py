#!/usr/bin/env python3
"""Continuous visual, audio, perception and action lanes.

Each lane runs as its own task. Source lanes publish only the latest
value, perception consumes new values as they arrive, and actions go
through a bounded queue. A failing perception or action callback is
counted and its lane keeps going. A failing source is restarted a
bounded number of times, then the whole pipeline stops and the error
is raised to the caller. Stopping cancels every lane and waits for
the cancellations to land.
"""
from __future__ import annotations

import asyncio
import copy
import math
import time
from typing import Any, Callable, Dict, Optional, Tuple

MAX_QUEUED_ACTIONS = 32
MAX_LANE_RESTARTS = 3
_SENTINEL = object()


class LatestOnly:
    """Latest value slot with cancellation safe waiters."""

    def __init__(self) -> None:
        self.value: Any = None
        self.sequence = 0
        self.closed = False
        self.updated_at: Optional[float] = None
        self._waiters = []

    def publish(self, value: Any) -> int:
        if self.closed:
            raise RuntimeError("latest value slot is closed")
        self.value = value
        self.sequence += 1
        self.updated_at = time.monotonic()
        waiters, self._waiters = self._waiters, []
        for waiter in waiters:
            if not waiter.done():
                waiter.set_result((self.sequence, self.value))
        return self.sequence

    async def put(self, value: Any) -> None:
        self.publish(value)

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        waiters, self._waiters = self._waiters, []
        for waiter in waiters:
            if not waiter.done():
                waiter.set_result(None)

    def reopen(self) -> None:
        self.closed = False

    async def next_after(self, sequence: int) -> Optional[Tuple[int, Any]]:
        if isinstance(sequence, bool) or not isinstance(sequence, int):
            raise ValueError("sequence must be a whole number")
        if self.sequence > sequence:
            return self.sequence, self.value
        if self.closed:
            return None
        waiter = asyncio.get_running_loop().create_future()
        self._waiters.append(waiter)
        try:
            return await waiter
        finally:
            if waiter in self._waiters:
                self._waiters.remove(waiter)


class ContinuousPipeline:
    """Four independent lanes with bounded actions and supervision."""

    LANE_NAMES = ("visual", "audio", "perception", "action")

    def __init__(self, visual_source: Callable, audio_source: Callable,
                 perception: Callable, action_executor: Callable,
                 max_queued_actions: int = MAX_QUEUED_ACTIONS,
                 max_lane_restarts: int = MAX_LANE_RESTARTS,
                 restart_backoff_seconds: float = 0.05) -> None:
        for name, callback in (("visual source", visual_source),
                               ("audio source", audio_source),
                               ("perception", perception),
                               ("action executor", action_executor)):
            if not callable(callback):
                raise ValueError(name + " must be callable")
        if (isinstance(max_queued_actions, bool) or
                not isinstance(max_queued_actions, int) or
                max_queued_actions < 1 or max_queued_actions > 10000):
            raise ValueError("max queued actions is outside the supported range")
        if (isinstance(max_lane_restarts, bool) or
                not isinstance(max_lane_restarts, int) or
                max_lane_restarts < 0 or max_lane_restarts > 10):
            raise ValueError("max lane restarts is outside the supported range")
        if (isinstance(restart_backoff_seconds, bool) or
                not isinstance(restart_backoff_seconds, (int, float)) or
                not math.isfinite(float(restart_backoff_seconds)) or
                restart_backoff_seconds < 0 or restart_backoff_seconds > 5):
            raise ValueError("restart backoff is outside the supported range")
        self.visual_source = visual_source
        self.audio_source = audio_source
        self.perception = perception
        self.action_executor = action_executor
        self.max_queued_actions = max_queued_actions
        self.max_lane_restarts = max_lane_restarts
        self.restart_backoff_seconds = float(restart_backoff_seconds)
        self.running = False
        self.stopping = False
        self.action_running = False
        self._run_active = False
        self._tasks: Dict[str, asyncio.Task] = {}
        self._reset_run_state()

    def _reset_run_state(self) -> None:
        self.visual = LatestOnly()
        self.audio = LatestOnly()
        self.actions: asyncio.Queue = asyncio.Queue(
            maxsize=self.max_queued_actions + 1)
        self._queued_actions = 0
        self._perception_done: Optional[asyncio.Event] = None
        self.metrics: Dict[str, Any] = {
            "visual_frames": 0,
            "audio_events": 0,
            "perceptions": 0,
            "perceptions_succeeded": 0,
            "perceptions_failed": 0,
            "perceptions_cancelled": 0,
            "actions_queued": 0,
            "actions_dropped": 0,
            "actions_started": 0,
            "actions_completed": 0,
            "actions_succeeded": 0,
            "actions_failed": 0,
            "actions_cancelled": 0,
            "overlap_events": 0,
            "lane_failures": 0,
            "lane_restarts": 0,
            "started_at": None,
            "finished_at": None,
        }
        self.lane_status: Dict[str, Dict[str, Any]] = {
            name: {"state": "idle", "restarts": 0, "failures": 0,
                   "last_error": ""}
            for name in self.LANE_NAMES
        }

    def _record_lane_error(self, lane: str, exc: BaseException) -> None:
        status = self.lane_status[lane]
        status["failures"] += 1
        status["last_error"] = (type(exc).__name__ + ": " + str(exc))[:160]
        self.metrics["lane_failures"] += 1

    async def _source_lane(self, lane: str, source: Callable,
                           latest: LatestOnly, metric: str) -> None:
        status = self.lane_status[lane]
        status["state"] = "running"
        restarts = 0
        while not self.stopping:
            try:
                async for value in source():
                    if self.stopping:
                        break
                    self.metrics[metric] += 1
                    if self.action_running:
                        self.metrics["overlap_events"] += 1
                    latest.publish(value)
                if self.stopping:
                    status["state"] = "stopped"
                    latest.close()
                    return
                status["state"] = "completed"
                latest.close()
                return
            except asyncio.CancelledError:
                status["state"] = "stopped"
                latest.close()
                raise
            except Exception as exc:
                self._record_lane_error(lane, exc)
                if self.stopping or restarts >= self.max_lane_restarts:
                    status["state"] = "failed"
                    latest.close()
                    raise
                restarts += 1
                status["restarts"] = restarts
                status["state"] = "restarting"
                self.metrics["lane_restarts"] += 1
                await asyncio.sleep(
                    self.restart_backoff_seconds * restarts)
                latest.reopen()
                status["state"] = "running"
        status["state"] = "stopped"
        latest.close()

    async def visual_lane(self) -> None:
        await self._source_lane("visual", self.visual_source,
                                self.visual, "visual_frames")

    async def audio_lane(self) -> None:
        await self._source_lane("audio", self.audio_source,
                                self.audio, "audio_events")

    def _ensure_perception_done(self) -> asyncio.Event:
        if self._perception_done is None:
            self._perception_done = asyncio.Event()
        return self._perception_done

    async def perception_lane(self) -> None:
        status = self.lane_status["perception"]
        status["state"] = "running"
        done_event = self._ensure_perception_done()
        sequences = {"visual": 0, "audio": 0}
        slots = {"visual": self.visual, "audio": self.audio}
        closed = set()
        try:
            while not self.stopping and len(closed) < len(slots):
                waiters = {
                    kind: asyncio.create_task(
                        slots[kind].next_after(sequences[kind]))
                    for kind in slots if kind not in closed
                }
                try:
                    done, pending = await asyncio.wait(
                        set(waiters.values()),
                        return_when=asyncio.FIRST_COMPLETED)
                except asyncio.CancelledError:
                    for task in waiters.values():
                        task.cancel()
                    await asyncio.gather(*waiters.values(),
                                         return_exceptions=True)
                    raise
                for task in pending:
                    task.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)
                ready = []
                for kind, task in waiters.items():
                    if task not in done:
                        continue
                    result = task.result()
                    if result is None:
                        closed.add(kind)
                    else:
                        sequence, value = result
                        ready.append((slots[kind].updated_at or 0.0,
                                      kind, sequence, value))
                ready.sort(key=lambda item: (item[0], item[1]))
                for _, kind, sequence, value in ready:
                    if self.stopping:
                        break
                    sequences[kind] = sequence
                    self.metrics["perceptions"] += 1
                    try:
                        action = await self.perception(
                            kind, value, self.state())
                    except asyncio.CancelledError:
                        self.metrics["perceptions_cancelled"] += 1
                        raise
                    except Exception as exc:
                        self.metrics["perceptions_failed"] += 1
                        self._record_lane_error("perception", exc)
                        continue
                    self.metrics["perceptions_succeeded"] += 1
                    if action is None:
                        continue
                    if self._queued_actions >= self.max_queued_actions:
                        self.metrics["actions_dropped"] += 1
                        continue
                    self.actions.put_nowait(action)
                    self._queued_actions += 1
                    self.metrics["actions_queued"] += 1
            status["state"] = "stopped" if self.stopping else "completed"
        except asyncio.CancelledError:
            status["state"] = "stopped"
            raise
        except Exception as exc:
            status["state"] = "failed"
            self._record_lane_error("perception", exc)
            raise
        finally:
            done_event.set()
            try:
                self.actions.put_nowait(_SENTINEL)
            except asyncio.QueueFull:
                pass

    async def action_lane(self) -> None:
        status = self.lane_status["action"]
        status["state"] = "running"
        try:
            while True:
                action = await self.actions.get()
                if action is _SENTINEL:
                    self.actions.task_done()
                    break
                self._queued_actions = max(0, self._queued_actions - 1)
                self.action_running = True
                self.metrics["actions_started"] += 1
                try:
                    await self.action_executor(action)
                except asyncio.CancelledError:
                    self.metrics["actions_cancelled"] += 1
                    self.actions.task_done()
                    raise
                except Exception as exc:
                    self.metrics["actions_failed"] += 1
                    self._record_lane_error("action", exc)
                else:
                    self.metrics["actions_succeeded"] += 1
                finally:
                    self.action_running = False
                    self.metrics["actions_completed"] = (
                        self.metrics["actions_succeeded"] +
                        self.metrics["actions_failed"])
                self.actions.task_done()
            status["state"] = "stopped" if self.stopping else "completed"
        except asyncio.CancelledError:
            self.action_running = False
            status["state"] = "stopped"
            raise
        except Exception as exc:
            self.action_running = False
            status["state"] = "failed"
            self._record_lane_error("action", exc)
            raise

    def state(self) -> Dict[str, Any]:
        return {
            "running": self.running,
            "stopping": self.stopping,
            "action_running": self.action_running,
            "latest_visual_sequence": self.visual.sequence,
            "latest_audio_sequence": self.audio.sequence,
            "queued_actions": self._queued_actions,
            "max_queued_actions": self.max_queued_actions,
            "metrics": dict(self.metrics),
            "lane_status": copy.deepcopy(self.lane_status),
            "lanes": ["live_visual_stream", "live_audio_stream",
                      "agent_perception_reasoning", "computer_actions"],
            "overlap": True,
            "waits_for_screenshot_action_cycle": False,
        }

    async def _cancel_tasks(self, tasks) -> None:
        pending = [task for task in tasks if not task.done()]
        for task in pending:
            task.cancel()
        if not pending:
            return
        cleanup = asyncio.gather(*pending, return_exceptions=True)
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                if cleanup.done():
                    break
                continue

    async def run(self) -> Dict[str, Any]:
        if self._run_active:
            raise RuntimeError("continuous pipeline is already running")
        self._run_active = True
        self._reset_run_state()
        self._perception_done = asyncio.Event()
        self.stopping = False
        self.running = True
        self.metrics["started_at"] = time.time()
        self._tasks = {}
        terminal_error: Optional[BaseException] = None
        try:
            self._tasks = {
                "visual": asyncio.create_task(self.visual_lane()),
                "audio": asyncio.create_task(self.audio_lane()),
                "perception": asyncio.create_task(self.perception_lane()),
                "action": asyncio.create_task(self.action_lane()),
            }
            pending = set(self._tasks.values())
            while pending:
                done, pending = await asyncio.wait(
                    pending, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    if task.cancelled():
                        continue
                    exc = task.exception()
                    if exc is not None and terminal_error is None:
                        terminal_error = exc
                if terminal_error is not None or self.stopping:
                    await self._cancel_tasks(pending)
                    break
        except asyncio.CancelledError:
            self.stopping = True
            await self._cancel_tasks(self._tasks.values())
            raise
        except Exception as exc:
            terminal_error = exc
            await self._cancel_tasks(self._tasks.values())
        finally:
            self.running = False
            self.action_running = False
            if self._queued_actions and (
                    self.stopping or terminal_error is not None):
                self.metrics["actions_dropped"] += self._queued_actions
                self._queued_actions = 0
            self.metrics["finished_at"] = time.time()
            for name, task in self._tasks.items():
                if task.cancelled():
                    self.lane_status[name]["state"] = "stopped"
                elif task.done() and task.exception() is not None:
                    self.lane_status[name]["state"] = "failed"
            self._run_active = False
        if terminal_error is not None and not self.stopping:
            raise terminal_error
        return self.state()

    def stop(self) -> bool:
        if not self._run_active:
            self.stopping = True
            return False
        self.stopping = True
        for task in self._tasks.values():
            if not task.done():
                task.cancel()
        return True

    async def wait_stopped(self,
                           timeout: Optional[float] = None) -> Dict[str, Any]:
        if timeout is not None and (
                isinstance(timeout, bool) or
                not isinstance(timeout, (int, float)) or
                not math.isfinite(float(timeout)) or timeout < 0):
            raise ValueError("timeout must be a finite nonnegative number")
        deadline = None if timeout is None else time.monotonic() + timeout
        while self._run_active:
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError("continuous pipeline did not stop in time")
            await asyncio.sleep(0.001)
        return self.state()

    async def shutdown(self,
                       timeout: Optional[float] = 5.0) -> Dict[str, Any]:
        self.stop()
        return await self.wait_stopped(timeout)

#!/usr/bin/env python3
"""Real Phoenix host embedding for PersistentPhoenixSession.

The host agent process holds the persistent session. Each wake
observation is published atomically to a local decision directory
with the freshest frame image. The Phoenix agent reads that exact
observation, reasons, and writes a decision JSON naming the same
observation id. This provider returns only those actions. It never
plans from keywords, never returns a fixed click, and holds safely
when no Phoenix decision arrives before the deadline.
"""
from __future__ import annotations

import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List

ALLOWED_ACTIONS = {
    "click", "double_click", "right_click", "move", "drag",
    "type_text", "press_key", "hotkey", "scroll", "wait",
}
_ID = re.compile(r"^[A-Za-z0-9_-]{8,80}$")


def _atomic_json(path: Path, value: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, indent=2), encoding="utf-8")
    os.replace(tmp, path)


class PhoenixHostDecisionProvider:
    """Decision provider backed by the live Phoenix agent."""

    def __init__(self, decision_dir: str,
                 timeout_seconds: float = 120.0,
                 poll_seconds: float = 0.05):
        if not 1.0 <= float(timeout_seconds) <= 600.0:
            raise ValueError("decision timeout out of range")
        self.dir = Path(decision_dir).expanduser()
        self.timeout = float(timeout_seconds)
        self.poll = float(poll_seconds)
        self.observations = 0
        self.decisions = 0
        self.holds = 0

    def __call__(self, event: Dict[str, Any]) -> List[Dict[str, Any]]:
        observation_id = uuid.uuid4().hex
        frame = event.get("frame") or {}
        audio = event.get("audio") or {}
        image = frame.get("image") or b""
        image_name = ""
        if isinstance(image, (bytes, bytearray)) and image:
            image_name = observation_id + ".jpg"
            target = self.dir / image_name
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(".tmp")
            tmp.write_bytes(bytes(image))
            os.replace(tmp, target)
        observation = {
            "observation_id": observation_id,
            "kind": event.get("kind", "wake_command"),
            "command": event.get("command", ""),
            "transcript": event.get("transcript", ""),
            "received_monotonic_ns": event.get(
                "received_monotonic_ns"),
            "frame": {
                "metadata": frame.get("metadata") or {},
                "age_ms": frame.get("age_ms"),
                "sequence": frame.get("sequence", 0),
                "image_file": image_name,
                "image_bytes": len(image) if isinstance(
                    image, (bytes, bytearray)) else 0,
            },
            "audio": {
                "metadata": audio.get("metadata") or {},
                "pcm_bytes": len(audio.get("pcm") or b""),
            },
            "decision_file": observation_id + ".decision.json",
            "provider": "phoenix_host_agent",
            "issued_epoch": time.time(),
            "expires_epoch": time.time() + self.timeout,
            "schema": 1,
        }
        _atomic_json(self.dir / (observation_id + ".observation.json"),
                     observation)
        _atomic_json(self.dir / "latest-observation.json", observation)
        self.observations += 1
        decision_path = self.dir / observation["decision_file"]
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            if decision_path.exists():
                try:
                    decision = json.loads(
                        decision_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    time.sleep(self.poll)
                    continue
                if time.time() > observation["expires_epoch"]:
                    raise ValueError("decision expired")
                actions = self._validate(decision, observation_id)
                self.decisions += 1
                _atomic_json(
                    self.dir / (observation_id + ".consumed.json"),
                    {"observation_id": observation_id,
                     "actions": actions,
                     "reasoning_summary": str(
                         decision.get("reasoning_summary", ""))[:1000],
                     "provider": "phoenix_host_agent"})
                return actions
            time.sleep(self.poll)
        self.holds += 1
        _atomic_json(self.dir / (observation_id + ".hold.json"),
                     {"observation_id": observation_id,
                      "reason": "no Phoenix decision before deadline"})
        return []

    @staticmethod
    def _validate(decision: Any,
                  observation_id: str) -> List[Dict[str, Any]]:
        if not isinstance(decision, dict):
            raise ValueError("decision must be an object")
        if decision.get("observation_id") != observation_id:
            raise ValueError("decision observation id mismatch")
        if decision.get("provider") != "phoenix_host_agent":
            raise ValueError("decision provider mismatch")
        actions = decision.get("actions")
        if not isinstance(actions, list) or len(actions) > 5:
            raise ValueError("decision actions invalid")
        clean = []
        for action in actions:
            if not isinstance(action, dict):
                raise ValueError("action must be an object")
            kind = action.get("type")
            if kind not in ALLOWED_ACTIONS:
                raise ValueError("action type not allowed: %r" % kind)
            clean.append(dict(action))
        return clean


def write_decision(decision_dir: str, observation_id: str,
                   actions: List[Dict[str, Any]],
                   reasoning_summary: str = "") -> Path:
    if not _ID.match(observation_id):
        raise ValueError("observation id invalid")
    path = Path(decision_dir).expanduser() / (
        observation_id + ".decision.json")
    _atomic_json(path, {
        "observation_id": observation_id,
        "provider": "phoenix_host_agent",
        "actions": actions,
        "reasoning_summary": reasoning_summary[:1000],
    })
    return path

#!/usr/bin/env python3
"""Direct persistent Phoenix streaming session.

Phoenix holds one connection and every lane stays live on it:
frame, audio, transcript, decision, action and verification run as
separate threads over the direct transport, so a spoken wake command
reaches decision and action without any chat turn in between. The
session reconnects with bounded backoff, resumes with the last
session id and acknowledgement cursor, heartbeats with measured
round trips, and journals every stage with monotonic timing.

Phoenix is the intelligence. This module never turns words into
commands by keyword planning. Wake gating and the stop reflex are
safety only. Actions come from the decision provider the host agent
supplies, which receives the transcript plus the freshest frame and
audio observation bundle and returns action dicts, or None to hold.
"""
from __future__ import annotations

import json
import math
import queue
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

try:
    from phoenixtransport import DirectTransportClient, TransportError
except Exception:  # pragma: no cover
    DirectTransportClient = None  # type: ignore
    TransportError = RuntimeError  # type: ignore

WAKE_PHRASES = ("hey phoenix", "ok phoenix", "okay phoenix", "phoenix")
STOP_PHRASES = ("phoenix stop", "stop phoenix", "emergency stop",
                "stop", "cancel", "pause")
LANES = ("frame", "audio", "transcript", "decision", "action",
         "verification", "heartbeat", "supervisor")


def _clean(text: Any) -> str:
    return " ".join(str(text or "").strip().lower().split())


def wake_command(text: Any) -> Optional[str]:
    """Return words after Phoenix anywhere in the sentence.

    Wake gating only. Hello Phoenix, please Phoenix and Phoenix all
    wake. The returned words are an observation for the decision
    provider, never a plan.
    """
    cleaned = _clean(text)
    match = re.search(r"(?<![a-z0-9])phoenix(?![a-z0-9])", cleaned)
    if match is None:
        return None
    return cleaned[match.end():].strip(" ,.!?:;")


def is_stop(text: Any) -> bool:
    cleaned = _clean(text).strip(" ,.!?")
    return cleaned in STOP_PHRASES


class PersistentPhoenixSession:
    """One held connection, six live lanes, reconnect and heartbeat."""

    def __init__(self, decision_provider: Callable[[Dict[str, Any]], Any],
                 host: str = "127.0.0.1", port: int = 8767,
                 auth_token: str = "", agent_name: str = "Phoenix",
                 heartbeat_seconds: float = 2.0,
                 awake_window_seconds: float = 45.0,
                 reconnect_base_seconds: float = 0.25,
                 reconnect_cap_seconds: float = 5.0,
                 journal_path: Optional[str] = None,
                 client_factory: Optional[Callable[..., Any]] = None):
        if not callable(decision_provider):
            raise ValueError("decision provider must be callable")
        for name, value, low, high in (
                ("heartbeat", heartbeat_seconds, 0.05, 60.0),
                ("awake window", awake_window_seconds, 1.0, 3600.0),
                ("reconnect base", reconnect_base_seconds, 0.01, 60.0),
                ("reconnect cap", reconnect_cap_seconds, 0.05, 300.0)):
            if isinstance(value, bool) \
                    or not isinstance(value, (int, float)) \
                    or not math.isfinite(float(value)) \
                    or not low <= float(value) <= high:
                raise ValueError(name + " seconds out of range")
        self.decision_provider = decision_provider
        self.host = host
        self.port = int(port)
        self.auth_token = auth_token
        self.agent_name = agent_name
        self.heartbeat_seconds = float(heartbeat_seconds)
        self.awake_window_seconds = float(awake_window_seconds)
        self.reconnect_base = float(reconnect_base_seconds)
        self.reconnect_cap = float(reconnect_cap_seconds)
        self.journal_path = Path(journal_path) if journal_path else None
        self.client_factory = client_factory
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self._client: Any = None
        self._threads: List[threading.Thread] = []
        self._decision_queue: "queue.Queue[Dict[str, Any]]" = queue.Queue(
            maxsize=64)
        self._action_queue: "queue.Queue[Dict[str, Any]]" = queue.Queue(
            maxsize=64)
        self._verify_queue: "queue.Queue[Dict[str, Any]]" = queue.Queue(
            maxsize=64)
        self.resume_session_id = ""
        self.last_acked_sequence = -1
        self.awake_until = 0.0
        self.decision_epoch = 0
        self.metrics: Dict[str, Any] = {
            "connections": 0, "reconnects": 0, "disconnects": 0,
            "frames": 0, "audio_chunks": 0, "transcripts": 0,
            "partials": 0, "finals": 0, "wake_commands": 0,
            "ignored_before_wake": 0, "stop_commands": 0,
            "decisions": 0, "decision_holds": 0, "decision_errors": 0,
            "actions_submitted": 0, "actions_verified": 0,
            "actions_failed": 0, "verifications": 0,
            "heartbeats": 0, "heartbeat_failures": 0,
            "last_heartbeat_rtt_ms": None,
            "last_frame_age_ms": None, "last_frame_sequence": 0,
            "last_audio_sequence": 0, "last_transcript": "",
            "last_command": "", "last_error": "",
            "started_at": None, "connected_at": None,
        }
        self.lane_status: Dict[str, Dict[str, Any]] = {
            name: {"state": "idle", "events": 0, "errors": 0,
                   "last_error": ""} for name in LANES}
        self.journal: List[Dict[str, Any]] = []
        self.connected = False

    # journal and state -------------------------------------------------
    def _record(self, kind: str, detail: Dict[str, Any]) -> None:
        entry = {"kind": kind, "epoch": round(time.time(), 3),
                 "monotonic_ns": time.monotonic_ns(), **detail}
        with self._lock:
            self.journal.append(entry)
            del self.journal[:-500]
        if self.journal_path is not None:
            try:
                self.journal_path.parent.mkdir(parents=True, exist_ok=True)
                with self.journal_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(entry) + "\n")
            except OSError:
                pass

    def _lane(self, name: str, state: str = "running",
              error: str = "") -> None:
        with self._lock:
            lane = self.lane_status[name]
            lane["state"] = state
            if error:
                lane["errors"] += 1
                lane["last_error"] = error[:300]
                self.metrics["last_error"] = error[:300]

    def _event(self, lane: str) -> None:
        with self._lock:
            self.lane_status[lane]["events"] += 1

    def state(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "connected": self.connected,
                "host": self.host, "port": self.port,
                "session_id": self.resume_session_id,
                "last_acked_sequence": self.last_acked_sequence,
                "awake": time.monotonic() < self.awake_until,
                "lanes": {k: dict(v) for k, v in self.lane_status.items()},
                "metrics": dict(self.metrics),
                "queues": {"decision": self._decision_queue.qsize(),
                           "action": self._action_queue.qsize(),
                           "verification": self._verify_queue.qsize()},
                "journal_tail": list(self.journal[-20:]),
                "chat_turn_dependency": False,
            }

    # connection --------------------------------------------------------
    def _new_client(self) -> Any:
        if self.client_factory is not None:
            return self.client_factory(
                host=self.host, port=self.port,
                auth_token=self.auth_token, agent_name=self.agent_name,
                resume_session_id=self.resume_session_id,
                last_acked_sequence=self.last_acked_sequence)
        if DirectTransportClient is None:
            raise RuntimeError("direct transport module unavailable")
        return DirectTransportClient(
            host=self.host, port=self.port, auth_token=self.auth_token,
            agent_name=self.agent_name,
            resume_session_id=self.resume_session_id,
            last_acked_sequence=self.last_acked_sequence)

    def run_forever(self) -> Dict[str, Any]:
        """Hold the connection until stop() is called.

        Every disconnect rebuilds a fresh client, resumes the session
        cursor, and backs off exponentially to the cap. Lane threads
        are rebuilt per connection so no stale frame, transcript or
        waiter can leak across a reconnect.
        """
        with self._lock:
            self.metrics["started_at"] = time.time()
        attempt = 0
        while not self._stop.is_set():
            client = self._new_client()
            try:
                welcome = client.connect(timeout=5.0)
                if isinstance(welcome, dict) and welcome.get("error"):
                    error = welcome.get("error") or {}
                    if isinstance(error, dict) \
                            and error.get("code") == "bad_session" \
                            and self.resume_session_id:
                        # Engine restarted and forgot the session.
                        # Fresh hello next attempt, never a dead loop.
                        self.resume_session_id = ""
                        self.last_acked_sequence = -1
                        self._record("resume_refused_fresh_hello", {})
                    raise RuntimeError("welcome error: %r" % (error,))
                attempt = 0
                with self._lock:
                    self._client = client
                    self.connected = True
                    self.metrics["connections"] += 1
                    if self.metrics["connections"] > 1:
                        self.metrics["reconnects"] += 1
                    self.metrics["connected_at"] = time.time()
                    if getattr(client, "session_id", ""):
                        self.resume_session_id = client.session_id
                self._record("connected", {
                    "session_id": self.resume_session_id,
                    "connections": self.metrics["connections"]})
                self._run_lanes(client)
            except Exception as exc:
                self._lane("supervisor", "reconnecting",
                           type(exc).__name__ + ": " + str(exc))
                self._record("disconnect", {"error": str(exc)[:300]})
            finally:
                with self._lock:
                    was = self.connected
                    self.connected = False
                    self._client = None
                    if was:
                        self.metrics["disconnects"] += 1
                    if getattr(client, "session_id", ""):
                        self.resume_session_id = client.session_id
                try:
                    client.close()
                except Exception:
                    pass
            if self._stop.is_set():
                break
            delay = min(self.reconnect_cap,
                        self.reconnect_base * (2 ** attempt))
            attempt += 1
            self._stop.wait(delay)
        for name in LANES:
            self._lane(name, "stopped")
        return self.state()

    def start_background(self) -> threading.Thread:
        thread = threading.Thread(target=self.run_forever,
                                  name="phoenix persistent session",
                                  daemon=True)
        thread.start()
        return thread

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            client = self._client
        if client is not None:
            try:
                client.close()
            except Exception:
                pass

    # lanes -------------------------------------------------------------
    def _run_lanes(self, client: Any) -> None:
        alive = threading.Event()
        alive.set()
        lanes = [
            ("frame", self._frame_lane),
            ("audio", self._audio_lane),
            ("transcript", self._transcript_lane),
            ("decision", self._decision_lane),
            ("action", self._action_lane),
            ("verification", self._verification_lane),
            ("heartbeat", self._heartbeat_lane),
        ]
        threads = []
        for name, target in lanes:
            self._lane(name, "running")
            thread = threading.Thread(
                target=self._guard, args=(name, target, client, alive),
                name="phoenix session " + name, daemon=True)
            thread.start()
            threads.append(thread)
        self._lane("supervisor", "running")
        try:
            while not self._stop.is_set() and alive.is_set():
                if not getattr(client, "connected", True):
                    break
                time.sleep(0.02)
        finally:
            alive.clear()
            for thread in threads:
                thread.join(timeout=2.0)

    def _guard(self, name: str, target: Callable, client: Any,
               alive: threading.Event) -> None:
        try:
            target(client, alive)
        except Exception as exc:
            self._lane(name, "failed",
                       type(exc).__name__ + ": " + str(exc))
            self._record("lane_failed", {"lane": name,
                                         "error": str(exc)[:300]})
            alive.clear()
        else:
            self._lane(name, "stopped")

    def _frame_lane(self, client: Any, alive: threading.Event) -> None:
        sequence = 0
        while alive.is_set() and not self._stop.is_set():
            frame = client.wait_screen(after_sequence=sequence,
                                       timeout=1.0)
            if frame is None:
                if not getattr(client, "connected", True):
                    return
                continue
            header = frame.get("header") or {}
            seq = header.get("sequence", 0)
            if isinstance(seq, int) and seq > sequence:
                sequence = seq
            captured = header.get("captured_monotonic_ns")
            age = None
            if isinstance(captured, (int, float)) and captured:
                age = round(max(0.0, (time.monotonic_ns()
                                      - float(captured)) / 1e6), 3)
            with self._lock:
                self.metrics["frames"] += 1
                self.metrics["last_frame_sequence"] = sequence
                self.metrics["last_frame_age_ms"] = age
                wire = frame.get("sequence", 0)
                if isinstance(wire, int):
                    self.last_acked_sequence = max(
                        self.last_acked_sequence, wire)
            self._event("frame")

    def _audio_lane(self, client: Any, alive: threading.Event) -> None:
        seen = 0
        while alive.is_set() and not self._stop.is_set():
            wait_audio = getattr(client, "wait_audio", None)
            if callable(wait_audio):
                frame = wait_audio(after_count=seen, timeout=1.0)
            else:
                time.sleep(0.02)
                frame = getattr(client, "latest_audio", None) \
                    if getattr(client, "audio_frames_received", 0) > seen \
                    else None
            if frame is None:
                if not getattr(client, "connected", True):
                    return
                continue
            seen = int(getattr(client, "audio_frames_received", seen + 1))
            header = frame.get("header") or {}
            with self._lock:
                self.metrics["audio_chunks"] = seen
                seq = header.get("sequence", frame.get("sequence", 0))
                if isinstance(seq, int):
                    self.metrics["last_audio_sequence"] = seq
                wire = frame.get("sequence", 0)
                if isinstance(wire, int):
                    self.last_acked_sequence = max(
                        self.last_acked_sequence, wire)
            self._event("audio")

    def _transcript_lane(self, client: Any, alive: threading.Event) -> None:
        seen = 0
        while alive.is_set() and not self._stop.is_set():
            wait_transcript = getattr(client, "wait_transcript", None)
            if callable(wait_transcript):
                header = wait_transcript(after_count=seen, timeout=1.0)
            else:
                time.sleep(0.02)
                items = list(getattr(client, "transcripts", []))
                header = items[-1] if len(items) > seen else None
                if header is not None:
                    seen = len(items)
            if header is None:
                if not getattr(client, "connected", True):
                    return
                continue
            seen = int(getattr(client, "transcripts_received", seen + 1))
            payload = header.get("payload") or {}
            text = str(payload.get("text", "")).strip()
            partial = bool(payload.get("partial", True))
            with self._lock:
                self.metrics["transcripts"] += 1
                self.metrics["partials" if partial else "finals"] += 1
                self.metrics["last_transcript"] = text
                wire = header.get("sequence", 0)
                if isinstance(wire, int):
                    self.last_acked_sequence = max(
                        self.last_acked_sequence, wire)
            self._event("transcript")
            self._record("transcript", {"text": text[:500],
                                        "partial": partial})
            if not text:
                continue
            if is_stop(text):
                with self._lock:
                    self.metrics["stop_commands"] += 1
                    self.awake_until = 0.0
                    self.decision_epoch += 1
                self._record("stop", {"text": text})
                try:
                    client.interrupt("voice stop phrase", disarm=True)
                except Exception as exc:
                    self._lane("transcript", "running", str(exc))
                continue
            if partial:
                if wake_command(text) is not None:
                    self.awake_until = (
                        time.monotonic() + self.awake_window_seconds)
                    self._record("wake_partial", {"text": text[:500]})
                continue
            command = wake_command(text)
            now = time.monotonic()
            if command is None and now < self.awake_until:
                command = _clean(text)
            if command is None:
                with self._lock:
                    self.metrics["ignored_before_wake"] += 1
                continue
            self.awake_until = now + self.awake_window_seconds
            with self._lock:
                self.metrics["wake_commands"] += 1
                self.metrics["last_command"] = command
            event = {
                "kind": "wake_command", "command": command,
                "transcript": text, "partial": False,
                "received_monotonic_ns": time.monotonic_ns(),
                "decision_epoch": self.decision_epoch,
                "awake_deadline_monotonic": self.awake_until,
                "frame": self._frame_bundle(client),
                "audio": self._audio_bundle(client),
                "session": self.state(),
            }
            try:
                self._decision_queue.put_nowait(event)
            except queue.Full:
                self._record("decision_dropped", {"command": command})

    def _frame_bundle(self, client: Any) -> Dict[str, Any]:
        frame = getattr(client, "latest_screen", None) or {}
        header = dict(frame.get("header") or {})
        captured = header.get("captured_monotonic_ns")
        age = None
        if isinstance(captured, (int, float)) and captured:
            age = round(max(0.0, (time.monotonic_ns()
                                  - float(captured)) / 1e6), 3)
        return {"metadata": header, "image": frame.get("payload", b""),
                "age_ms": age,
                "sequence": header.get("sequence", 0)}

    def _audio_bundle(self, client: Any) -> Dict[str, Any]:
        frame = getattr(client, "latest_audio", None) or {}
        return {"metadata": dict(frame.get("header") or {}),
                "pcm": frame.get("payload", b"")}

    def _decision_lane(self, client: Any, alive: threading.Event) -> None:
        while alive.is_set() and not self._stop.is_set():
            try:
                event = self._decision_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            started = time.monotonic_ns()
            try:
                result = self.decision_provider(event)
            except Exception as exc:
                with self._lock:
                    self.metrics["decision_errors"] += 1
                self._lane("decision", "running", str(exc))
                self._record("decision_error", {
                    "command": event.get("command", ""),
                    "error": str(exc)[:300]})
                continue
            if event.get("decision_epoch") != self.decision_epoch or time.monotonic() > float(event.get("awake_deadline_monotonic") or 0):
                with self._lock:
                    self.metrics["decision_holds"] += 1
                self._record("stale_decision_dropped", {"command": event.get("command", "")})
                continue
            actions = self._normalise_actions(result)
            elapsed = round((time.monotonic_ns() - started) / 1e6, 3)
            with self._lock:
                self.metrics["decisions"] += 1
                if not actions:
                    self.metrics["decision_holds"] += 1
            self._event("decision")
            self._record("decision", {
                "command": event.get("command", ""),
                "actions": [a.get("type", "") for a in actions],
                "decision_ms": elapsed})
            for action in actions:
                try:
                    self._action_queue.put_nowait(
                        {"action": action, "event": event})
                except queue.Full:
                    self._record("action_dropped",
                                 {"action": action.get("type", "")})

    @staticmethod
    def _normalise_actions(result: Any) -> List[Dict[str, Any]]:
        if result is None:
            return []
        if isinstance(result, dict) and "actions" in result:
            result = result["actions"]
        if isinstance(result, dict):
            result = [result]
        if not isinstance(result, (list, tuple)):
            raise ValueError("decision provider must return actions")
        actions = []
        for item in result:
            if not isinstance(item, dict) or not item.get("type"):
                raise ValueError("decision action must name a type")
            actions.append(dict(item))
        return actions

    def _action_lane(self, client: Any, alive: threading.Event) -> None:
        while alive.is_set() and not self._stop.is_set():
            try:
                item = self._action_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            action = item["action"]
            before = int(self.metrics["last_frame_sequence"])
            started = time.monotonic_ns()
            try:
                result = client.submit_action(
                    action, task_id="phoenix-session", timeout=15.0)
            except Exception as exc:
                with self._lock:
                    self.metrics["actions_failed"] += 1
                self._lane("action", "running", str(exc))
                self._record("action_failed", {
                    "action": action.get("type", ""),
                    "error": str(exc)[:300]})
                continue
            elapsed = round((time.monotonic_ns() - started) / 1e6, 3)
            payload = ((result.get("result") or {}).get("payload")
                       or {})
            verification = payload.get("verification") or {}
            verified = bool(verification.get("verified"))
            with self._lock:
                self.metrics["actions_submitted"] += 1
                if verified:
                    self.metrics["actions_verified"] += 1
                else:
                    self.metrics["actions_failed"] += 1
            self._event("action")
            self._record("action", {
                "action": action.get("type", ""), "verified": verified,
                "round_trip_ms": result.get("round_trip_ms"),
                "elapsed_ms": elapsed})
            try:
                self._verify_queue.put_nowait({
                    "action": action, "result": result,
                    "frame_before": before})
            except queue.Full:
                pass

    def _verification_lane(self, client: Any,
                           alive: threading.Event) -> None:
        while alive.is_set() and not self._stop.is_set():
            try:
                item = self._verify_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            frame = client.wait_screen(
                after_sequence=int(item["frame_before"]), timeout=3.0)
            payload = ((item["result"].get("result") or {})
                       .get("payload") or {})
            verification = payload.get("verification") or {}
            record = {
                "action": item["action"].get("type", ""),
                "verified": bool(verification.get("verified")),
                "cursor": verification.get("cursor"),
                "expected": verification.get("expected"),
                "fresh_frame": frame is not None,
                "frame_sequence": (frame.get("header") or {}).get(
                    "sequence", 0) if frame else 0,
            }
            with self._lock:
                self.metrics["verifications"] += 1
            self._event("verification")
            self._record("verification", record)

    def _heartbeat_lane(self, client: Any,
                        alive: threading.Event) -> None:
        while alive.is_set() and not self._stop.is_set():
            if self._stop.wait(self.heartbeat_seconds):
                return
            try:
                rtt = client.ping(timeout=3.0)
            except Exception as exc:
                with self._lock:
                    self.metrics["heartbeat_failures"] += 1
                self._lane("heartbeat", "failed", str(exc))
                self._record("heartbeat_failed", {"error": str(exc)[:300]})
                alive.clear()
                try:
                    client.close()
                except Exception:
                    pass
                return
            with self._lock:
                self.metrics["heartbeats"] += 1
                self.metrics["last_heartbeat_rtt_ms"] = rtt
            self._event("heartbeat")


def main(argv: Optional[List[str]] = None) -> int:
    """Hold the session and journal wake events for the host agent.

    The decision provider here only records the observation bundle.
    A host agent embeds PersistentPhoenixSession with its own
    provider to decide and act. Nothing in this entry point plans
    from keywords.
    """
    import argparse
    parser = argparse.ArgumentParser(
        description="Phoenix persistent streaming session")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8767)
    parser.add_argument("--token-file", required=True)
    parser.add_argument("--journal", default="")
    parser.add_argument("--host-decision-dir", default="",
                        help="embed the live Phoenix host agent")
    parser.add_argument("--decision-timeout", type=float, default=120.0)
    parser.add_argument("--awake-window", type=float, default=45.0)
    args = parser.parse_args(argv)
    token = Path(args.token_file).expanduser().read_text(
        encoding="utf-8-sig").strip()

    def observe(event: Dict[str, Any]) -> None:
        print(json.dumps({
            "wake_command": event["command"],
            "frame_age_ms": event["frame"]["age_ms"],
            "frame_sequence": event["frame"]["sequence"],
        }), flush=True)
        return None

    provider = observe
    if args.host_decision_dir:
        from phoenixhost import PhoenixHostDecisionProvider
        provider = PhoenixHostDecisionProvider(
            args.host_decision_dir,
            timeout_seconds=args.decision_timeout)
    session = PersistentPhoenixSession(
        provider, host=args.host, port=args.port, auth_token=token,
        journal_path=args.journal or None,
        awake_window_seconds=args.awake_window)
    try:
        session.run_forever()
    except KeyboardInterrupt:
        session.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Direct Muse session transport for Phoenix Vision.

One persistent streaming connection carries everything between Muse
and the Phoenix body: screen observations, audio observations,
transcript observations, action submissions, acknowledgements,
execution errors, verification results, interrupt and supersede.
No HTTP polling, no tool file exchange, no base64 image turns.

Wire format is compact binary. Each frame is a fixed 32 byte header,
a small JSON header, then raw payload bytes. Screen frames carry JPEG
bytes directly. Audio frames carry PCM bytes directly. Control
messages carry an empty payload and live entirely in the JSON header.

Header layout, big endian:
magic 2 bytes PV, version 1 byte, type 1 byte, flags 1 byte,
reserved 1 byte, sequence 8 bytes, generation 4 bytes,
sent monotonic nanoseconds 8 bytes, header length 4 bytes,
payload length 4 bytes. Total 32 bytes after the two magic bytes
are counted inside the struct below.

Backpressure is latest sight wins, batch atomic for composite
sight. Screen queue holds at most two batches. A tile batch is
enqueued and dropped only as a whole, never tile by tile, and
dropping any full or tile batch marks resync required so the
producer sends a fresh full frame. A partially updated composite
is therefore never published as a current observation.
Acknowledgements, errors and verification results are never dropped.

Muse is the intelligence. This transport only moves observations
and actions at wire speed and measures its own latency honestly.
"""

from __future__ import annotations

import json
import socket
import struct
import threading
import time
from collections import deque
from typing import Any, Callable, Dict, List, Optional, Tuple

MAGIC = b"PV"
WIRE_VERSION = 1
_HEADER = struct.Struct(">2sBBBBQIQII")
HEADER_SIZE = _HEADER.size

TYPE_CODES = {
    "hello": 1,
    "welcome": 2,
    "heartbeat": 3,
    "heartbeat_ack": 4,
    "screen_observation": 5,
    "audio_observation": 6,
    "transcript_observation": 7,
    "submit_action": 8,
    "action_ack": 9,
    "execution_error": 10,
    "verification_result": 11,
    "interrupt": 12,
    "supersede_task": 13,
    "task_complete": 14,
    "session_close": 15,
    "protocol_error": 16,
    "ping": 17,
    "pong": 18,
    "resync_request": 19,
}
CODE_TYPES = {code: name for name, code in TYPE_CODES.items()}
DROPPABLE_TYPES = ("screen_observation", "audio_observation",
                   "transcript_observation")
try:
    from phoenixstream import CompositeAssembler
except Exception:  # pragma: no cover
    CompositeAssembler = None  # type: ignore

MAX_HEADER_BYTES = 65536
MAX_PAYLOAD_BYTES = 16 * 1024 * 1024


class TransportError(Exception):
    pass


def encode_frame(kind: str, sequence: int, generation: int,
                 header: Dict[str, Any], payload: bytes = b"") -> bytes:
    if kind not in TYPE_CODES:
        raise TransportError("unknown frame type " + kind)
    header_bytes = json.dumps(header, separators=(",", ":")).encode("utf-8")
    if len(header_bytes) > MAX_HEADER_BYTES:
        raise TransportError("frame header too large")
    if len(payload) > MAX_PAYLOAD_BYTES:
        raise TransportError("frame payload too large")
    fixed = _HEADER.pack(
        MAGIC, WIRE_VERSION, TYPE_CODES[kind], 0, 0,
        int(sequence) & 0xFFFFFFFFFFFFFFFF,
        int(generation) & 0xFFFFFFFF,
        time.monotonic_ns(),
        len(header_bytes), len(payload))
    return fixed + header_bytes + payload


def _recv_exact(conn: socket.socket, count: int) -> bytes:
    chunks = []
    remaining = count
    while remaining > 0:
        chunk = conn.recv(remaining)
        if not chunk:
            raise TransportError("connection closed")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def decode_frame(conn: socket.socket) -> Dict[str, Any]:
    """Read one frame. Returns kind, sequence, generation, sent
    monotonic nanoseconds, header dict, payload bytes and the local
    receive monotonic nanoseconds for transport latency maths."""
    fixed = _recv_exact(conn, HEADER_SIZE)
    (magic, version, code, _flags, _reserved, sequence, generation,
     sent_ns, header_len, payload_len) = _HEADER.unpack(fixed)
    if magic != MAGIC:
        raise TransportError("bad frame magic")
    if version != WIRE_VERSION:
        raise TransportError("unsupported wire version %d" % version)
    if code not in CODE_TYPES:
        raise TransportError("unknown frame code %d" % code)
    if header_len > MAX_HEADER_BYTES or payload_len > MAX_PAYLOAD_BYTES:
        raise TransportError("frame too large")
    header_raw = _recv_exact(conn, header_len) if header_len else b"{}"
    payload = _recv_exact(conn, payload_len) if payload_len else b""
    try:
        header = json.loads(header_raw.decode("utf-8"))
    except Exception as exc:
        raise TransportError("frame header is not JSON") from exc
    return {
        "type": CODE_TYPES[code],
        "sequence": sequence,
        "generation": generation,
        "sent_monotonic_ns": sent_ns,
        "received_monotonic_ns": time.monotonic_ns(),
        "header": header,
        "payload": payload,
        "wire_bytes": HEADER_SIZE + header_len + payload_len,
    }


class _LatestQueue:
    """Bounded latest wins queue for droppable observations."""

    def __init__(self, capacity: int = 2) -> None:
        self.capacity = max(1, capacity)
        self.items: deque = deque()
        self.dropped = 0
        self.condition = threading.Condition()

    def put(self, item: bytes) -> None:
        with self.condition:
            self.items.append(item)
            while len(self.items) > self.capacity:
                self.items.popleft()
                self.dropped += 1
            self.condition.notify_all()

    def get_nowait(self) -> Optional[bytes]:
        with self.condition:
            return self.items.popleft() if self.items else None


class DirectTransportServer:
    """Persistent streaming server bound to one AgentSession.

    The session owns protocol truth: authentication, generation,
    stale action refusal, execution and verification. This server
    owns wire speed: binary frames, latest sight backpressure and
    push delivery the moment an observation or result exists.
    """

    def __init__(self, session: Any, host: str = "127.0.0.1",
                 port: int = 8767) -> None:
        self.session = session
        self.host = host
        self.port = port
        self._listener: Optional[socket.socket] = None
        self._conn: Optional[socket.socket] = None
        self._lock = threading.RLock()
        self._send_lock = threading.Lock()
        self._running = False
        self._threads: List[threading.Thread] = []
        self._control_queue: deque = deque()
        self._control_condition = threading.Condition()
        self._screen_queue = _LatestQueue(2)
        self._screen_resync_needed = False
        self._screen_resync_reason = ""
        self._screen_batches_dropped = 0
        self._audio_queue = _LatestQueue(2)
        self._out_sequence = 0
        self.metrics: Dict[str, Any] = {
            "connections": 0, "frames_sent": 0, "frames_received": 0,
            "bytes_sent": 0, "bytes_received": 0,
            "screen_frames_sent": 0, "audio_frames_sent": 0,
            "actions_received": 0, "interrupts_received": 0,
            "last_rtt_ms": None,
        }

    # lifecycle -----------------------------------------------------
    def start(self) -> Dict[str, Any]:
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((self.host, self.port))
        listener.listen(2)
        listener.settimeout(0.5)
        self._listener = listener
        self.port = listener.getsockname()[1]
        self._running = True
        accept = threading.Thread(target=self._accept_loop, daemon=True)
        accept.start()
        self._threads.append(accept)
        return {"ok": True, "host": self.host, "port": self.port,
                "transport": "direct binary streaming"}

    def stop(self) -> None:
        self._running = False
        with self._lock:
            conn, self._conn = self._conn, None
        if conn is not None:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            conn.close()
        if self._listener is not None:
            self._listener.close()
            self._listener = None
        with self._control_condition:
            self._control_condition.notify_all()

    def _accept_loop(self) -> None:
        while self._running and self._listener is not None:
            try:
                conn, _addr = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            with self._lock:
                old = self._conn
                self._conn = conn
                self.metrics["connections"] += 1
            if old is not None:
                try:
                    old.close()
                except OSError:
                    pass
            for target in (self._read_loop, self._write_loop):
                thread = threading.Thread(target=target, args=(conn,),
                                          daemon=True)
                thread.start()
                self._threads.append(thread)

    # sending -------------------------------------------------------
    def _next_sequence(self) -> int:
        with self._lock:
            self._out_sequence += 1
            return self._out_sequence

    def _send_raw(self, conn: socket.socket, data: bytes, kind: str) -> bool:
        with self._send_lock:
            try:
                conn.sendall(data)
            except OSError:
                return False
        with self._lock:
            self.metrics["frames_sent"] += 1
            self.metrics["bytes_sent"] += len(data)
            if kind == "screen_observation":
                self.metrics["screen_frames_sent"] += 1
            elif kind == "audio_observation":
                self.metrics["audio_frames_sent"] += 1
        return True

    def push_screen(self, metadata: Dict[str, Any], image: bytes) -> None:
        self.push_screen_batch([(metadata, image)])

    def push_screen_batch(self, packets: List[Tuple[Dict[str, Any], bytes]]) -> None:
        """Push one screen batch atomically, latest wins.

        Tile batches travel whole or not at all. If backpressure
        drops a composite batch, resync is marked so the producer
        replaces sight with a full frame instead of leaving the
        consumer compositing over a gap.
        """
        frames = []
        composite = False
        for metadata, image in packets:
            if metadata.get("frame_kind") in ("full", "tile"):
                composite = True
            frames.append(encode_frame(
                "screen_observation", self._next_sequence(),
                int(getattr(self.session, "generation", 0)),
                metadata, image))
        queue = self._screen_queue
        with queue.condition:
            queue.items.append((frames, composite))
            while len(queue.items) > queue.capacity:
                dropped_frames, dropped_composite = queue.items.popleft()
                queue.dropped += len(dropped_frames)
                self._screen_batches_dropped += 1
                if dropped_composite:
                    self._screen_resync_needed = True
                    self._screen_resync_reason = (
                        "composite batch dropped under backpressure")
            queue.condition.notify_all()
        with self._control_condition:
            self._control_condition.notify_all()

    def consume_resync_request(self) -> str:
        """Producer poll: returns resync reason once, then clears."""
        with self._lock:
            if not self._screen_resync_needed:
                return ""
            reason = self._screen_resync_reason
            self._screen_resync_needed = False
            self._screen_resync_reason = ""
            return reason

    def request_screen_resync(self, reason: str) -> None:
        with self._lock:
            self._screen_resync_needed = True
            self._screen_resync_reason = reason

    def push_audio(self, metadata: Dict[str, Any], pcm: bytes) -> None:
        frame = encode_frame("audio_observation", self._next_sequence(),
                             int(getattr(self.session, "generation", 0)),
                             metadata, pcm)
        self._audio_queue.put(frame)
        with self._control_condition:
            self._control_condition.notify_all()

    def push_message(self, message: Dict[str, Any]) -> None:
        """Push one AgentSession envelope as a control frame."""
        kind = str(message.get("type", "protocol_error"))
        if kind not in TYPE_CODES:
            kind = "protocol_error"
        frame = encode_frame(kind, int(message.get("sequence", 0)),
                             int(message.get("generation", 0)),
                             message, b"")
        with self._control_condition:
            self._control_queue.append((kind, frame))
            self._control_condition.notify_all()

    def _write_loop(self, conn: socket.socket) -> None:
        while self._running:
            with self._lock:
                if self._conn is not conn:
                    return
            sent_any = False
            # Control first: acknowledgements and verification never
            # wait behind sight. Then latest screen, then audio.
            while True:
                with self._control_condition:
                    item = (self._control_queue.popleft()
                            if self._control_queue else None)
                if item is None:
                    break
                if not self._send_raw(conn, item[1], item[0]):
                    return
                sent_any = True
            batch = self._screen_queue.get_nowait()
            if batch is not None:
                frames, _composite = batch
                for frame in frames:
                    if not self._send_raw(conn, frame, "screen_observation"):
                        return
                sent_any = True
            frame = self._audio_queue.get_nowait()
            if frame is not None:
                if not self._send_raw(conn, frame, "audio_observation"):
                    return
                sent_any = True
            if not sent_any:
                with self._control_condition:
                    self._control_condition.wait(0.05)

    # receiving -----------------------------------------------------
    def _read_loop(self, conn: socket.socket) -> None:
        while self._running:
            try:
                frame = decode_frame(conn)
            except (TransportError, OSError):
                return
            with self._lock:
                self.metrics["frames_received"] += 1
                self.metrics["bytes_received"] += frame["wire_bytes"]
            kind = frame["type"]
            header = frame["header"]
            if kind == "ping":
                pong = encode_frame("pong", frame["sequence"],
                                    frame["generation"],
                                    {"echo_sent_ns": frame["sent_monotonic_ns"]},
                                    b"")
                self._send_raw(conn, pong, "pong")
                continue
            if kind == "resync_request":
                self.request_screen_resync(str(
                    (header.get("payload") or {}).get(
                        "reason", "consumer composite invalid")))
                continue
            if kind == "submit_action":
                with self._lock:
                    self.metrics["actions_received"] += 1
            if kind in ("interrupt", "supersede_task"):
                with self._lock:
                    self.metrics["interrupts_received"] += 1
                # Stale sight dies with the old generation at once.
                with self._screen_queue.condition:
                    if any(composite for _frames, composite
                           in self._screen_queue.items):
                        self.request_screen_resync(
                            "composite sight dropped on interrupt")
                    self._screen_queue.dropped += sum(
                        len(frames) for frames, _c
                        in self._screen_queue.items)
                    self._screen_queue.items.clear()
                with self._audio_queue.condition:
                    self._audio_queue.dropped += len(self._audio_queue.items)
                    self._audio_queue.items.clear()
            message = header if isinstance(header, dict) else {}
            message.setdefault("type", kind)
            try:
                replies = self.session.handle_message(message)
            except Exception as exc:
                code = getattr(exc, "code", "protocol_error")
                text = getattr(exc, "message", str(exc))
                replies = [{
                    "schema": "phoenix.agent/1", "type": "protocol_error",
                    "session_id": getattr(self.session, "session_id", ""),
                    "sequence": 0, "task_id": message.get("task_id", ""),
                    "generation": getattr(self.session, "generation", 0),
                    "payload": {"code": code, "message": text},
                }]
            for reply in replies:
                self.push_message(reply)
            # Anything the session queued outside replies rides too.
            for queued in self.session.drain_outbound():
                if queued not in replies:
                    self.push_message(queued)

    def state(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "transport": "direct binary streaming",
                "host": self.host, "port": self.port,
                "connected": self._conn is not None,
                "screen_queue_dropped_stale": self._screen_queue.dropped,
                "screen_batches_dropped": self._screen_batches_dropped,
                "screen_resync_needed": self._screen_resync_needed,
                "audio_queue_dropped_stale": self._audio_queue.dropped,
                "metrics": dict(self.metrics),
                "session": self.session.state(),
            }


class DirectTransportClient:
    """Reference Muse side client for the direct transport.

    A reader thread receives pushed observations and results the
    moment they exist. Action submission waits on the matching
    verification frame, never on polling.
    """

    def __init__(self, host: str = "127.0.0.1", port: int = 8767,
                 auth_token: str = "", agent_name: str = "Muse") -> None:
        self.host = host
        self.port = port
        self.auth_token = auth_token
        self.agent_name = agent_name
        self.session_id = ""
        self.generation = 0
        self._sequence = 0
        self._conn: Optional[socket.socket] = None
        self._send_lock = threading.Lock()
        self._lock = threading.RLock()
        self._waiters: Dict[str, threading.Event] = {}
        self._results: Dict[str, Dict[str, Any]] = {}
        self._acks: Dict[str, Dict[str, Any]] = {}
        self.latest_screen: Optional[Dict[str, Any]] = None
        self.latest_audio: Optional[Dict[str, Any]] = None
        self.screen_frames_received = 0
        self.audio_frames_received = 0
        self.transcripts: List[Dict[str, Any]] = []
        self._screen_condition = threading.Condition()
        self.assembler = CompositeAssembler() if CompositeAssembler else None
        self.latest_composite: Optional[Dict[str, Any]] = None
        self._composite_condition = threading.Condition()
        self._resync_requested_for = -1
        # Handoff instrumentation. Stages inside this process are
        # stamped here. Tool start, image injection and decision
        # start live in the host agent and are stamped through
        # mark_handoff so inference is measured separately from
        # delivery overhead instead of blended into one number.
        self.handoff_marks: Dict[str, int] = {}
        self._running = False
        self.welcome: Optional[Dict[str, Any]] = None

    def connect(self, timeout: float = 5.0) -> Dict[str, Any]:
        conn = socket.create_connection((self.host, self.port),
                                        timeout=timeout)
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        conn.settimeout(None)
        self._conn = conn
        self._running = True
        reader = threading.Thread(target=self._read_loop, daemon=True)
        reader.start()
        hello = {
            "schema": "phoenix.agent/1", "type": "hello",
            "session_id": "", "sequence": self._next_sequence(),
            "task_id": "", "generation": 0,
            "payload": {"protocol_version": 1,
                        "auth_token": self.auth_token,
                        "agent_name": self.agent_name},
        }
        self._send("hello", hello)
        deadline = time.monotonic() + timeout
        while self.welcome is None and time.monotonic() < deadline:
            time.sleep(0.002)
        if self.welcome is None:
            raise TransportError("welcome not received")
        return self.welcome

    def close(self) -> None:
        self._running = False
        if self._conn is not None:
            try:
                self._conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self._conn.close()
            self._conn = None

    def _next_sequence(self) -> int:
        with self._lock:
            self._sequence += 1
            return self._sequence

    def _send(self, kind: str, message: Dict[str, Any],
              payload: bytes = b"") -> float:
        if self._conn is None:
            raise TransportError("not connected")
        frame = encode_frame(kind, int(message.get("sequence", 0)),
                             int(message.get("generation", self.generation)),
                             message, payload)
        started = time.perf_counter()
        with self._send_lock:
            self._conn.sendall(frame)
        return started

    def _read_loop(self) -> None:
        conn = self._conn
        if conn is None:
            return
        while self._running:
            try:
                frame = decode_frame(conn)
            except (TransportError, OSError):
                return
            kind = frame["type"]
            header = frame["header"]
            if isinstance(header, dict) and isinstance(
                    header.get("generation"), int):
                self.generation = max(self.generation, header["generation"])
            if kind == "screen_observation":
                frame["frame_age_ms"] = round(
                    (frame["received_monotonic_ns"]
                     - int(header.get("captured_monotonic_ns",
                                      frame["sent_monotonic_ns"]))) / 1e6, 3)
                with self._screen_condition:
                    self.latest_screen = frame
                    self.screen_frames_received += 1
                    self._screen_condition.notify_all()
                if self.assembler is not None:
                    result = self.assembler.feed(header, frame["payload"])
                    frame["composite_result"] = result
                    if result.get("status") == "published":
                        ready_ns = time.monotonic_ns()
                        self.handoff_marks = {
                            "captured_ns": int(header.get(
                                "captured_monotonic_ns", 0)),
                            "transport_received_ns":
                                frame["received_monotonic_ns"],
                            "observation_ready_ns": ready_ns,
                        }
                        with self._composite_condition:
                            self.latest_composite = {
                                "metadata": dict(header),
                                "image": self.assembler.image,
                                "ready_monotonic_ns": ready_ns,
                                "handoff": dict(self.handoff_marks),
                            }
                            self._composite_condition.notify_all()
                    elif result.get("needs_resync"):
                        marker = int(header.get("composite_sequence", 0))
                        if marker != self._resync_requested_for:
                            self._resync_requested_for = marker
                            try:
                                self._send("resync_request", {
                                    "schema": "phoenix.agent/1",
                                    "type": "resync_request",
                                    "session_id": self.session_id,
                                    "sequence": self._next_sequence(),
                                    "task_id": "",
                                    "generation": self.generation,
                                    "payload": {"reason": result.get(
                                        "reason", "composite invalid")},
                                })
                            except Exception:
                                pass
            elif kind == "audio_observation":
                self.latest_audio = frame
                self.audio_frames_received += 1
            elif kind == "pong":
                self._last_pong = (frame["sequence"],
                                   frame["received_monotonic_ns"])
            elif kind == "transcript_observation":
                self.transcripts.append(header)
            elif kind == "welcome":
                payload = header.get("payload") or {}
                self.session_id = str(header.get("session_id", ""))
                self.welcome = payload
            elif kind in ("action_ack", "verification_result",
                          "execution_error", "protocol_error"):
                payload = header.get("payload") or {}
                action_id = str(payload.get("action_id", ""))
                if kind == "action_ack" and action_id:
                    self._acks[action_id] = header
                if kind in ("verification_result", "execution_error"):
                    with self._lock:
                        self._results[action_id] = header
                        waiter = self._waiters.get(action_id)
                    if waiter is not None:
                        waiter.set()
                if kind == "protocol_error" and self.welcome is None:
                    self.welcome = {"error": payload}

    def wait_screen(self, after_sequence: int = 0,
                    timeout: float = 5.0) -> Optional[Dict[str, Any]]:
        deadline = time.monotonic() + timeout
        with self._screen_condition:
            while True:
                frame = self.latest_screen
                if frame is not None and int(
                        frame["header"].get("sequence", 0)) > after_sequence:
                    return frame
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._screen_condition.wait(remaining)

    def mark_handoff(self, stage: str) -> int:
        """Stamp a host side handoff stage in monotonic ns.

        Stages: tool_start, image_injected, decision_start,
        decision_submit. Combined with captured, transport received
        and observation ready stamps this separates delivery
        overhead from actual model inference.
        """
        stamp = time.monotonic_ns()
        self.handoff_marks[stage + "_ns"] = stamp
        return stamp

    def handoff_breakdown_ms(self) -> Dict[str, Optional[float]]:
        marks = self.handoff_marks

        def delta(a: str, b: str) -> Optional[float]:
            if a in marks and b in marks and marks[a] and marks[b]:
                return round((marks[b] - marks[a]) / 1e6, 3)
            return None

        return {
            "capture_to_transport_receive_ms": delta(
                "captured_ns", "transport_received_ns"),
            "receive_to_observation_ready_ms": delta(
                "transport_received_ns", "observation_ready_ns"),
            "observation_ready_to_tool_start_ms": delta(
                "observation_ready_ns", "tool_start_ns"),
            "tool_start_to_image_injected_ms": delta(
                "tool_start_ns", "image_injected_ns"),
            "image_injected_to_decision_start_ms": delta(
                "image_injected_ns", "decision_start_ns"),
            "decision_inference_ms": delta(
                "decision_start_ns", "decision_submit_ns"),
            "observation_ready_to_decision_submit_ms": delta(
                "observation_ready_ns", "decision_submit_ns"),
        }

    def wait_composite(self, after_composite_sequence: int = 0,
                       timeout: float = 5.0) -> Optional[Dict[str, Any]]:
        """Wait for a published valid composite, one call handoff.

        Returns metadata, decoded image and handoff stamps together
        so the host agent needs no file exchange or second fetch.
        """
        deadline = time.monotonic() + timeout
        with self._composite_condition:
            while True:
                current = self.latest_composite
                if current is not None and int(current["metadata"].get(
                        "composite_sequence", 0)) > after_composite_sequence:
                    return current
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._composite_condition.wait(remaining)

    def submit_actions(self, actions: List[Dict[str, Any]],
                       task_id: str = "",
                       timeout: float = 10.0) -> List[Dict[str, Any]]:
        """Pipeline a batch of safe actions, verify every one.

        Actions are submitted back to back without waiting for each
        verification, observation keeps flowing on the reader
        thread, and every action still returns its own exact
        verification result. Only reversible desktop actions batch;
        anything else must go one at a time through submit_action.
        """
        safe = {"move", "click", "double_click", "scroll", "drag",
                "type_text", "press_key", "hotkey", "paste",
                "clipboard_set", "wait"}
        aliases = {"type": "type_text", "key": "press_key"}
        actions = [dict(a, type=aliases.get(str(a.get("type", "")),
                                            a.get("type"))) for a in actions]
        for action in actions:
            if str(action.get("type", "")) not in safe:
                raise TransportError(
                    "action type %s does not batch" % action.get("type"))
        waiters: Dict[str, threading.Event] = {}
        started: Dict[str, float] = {}
        ids: List[str] = []
        for action in actions:
            action_id = "act_%d" % self._next_sequence()
            ids.append(action_id)
            waiter = threading.Event()
            waiters[action_id] = waiter
            with self._lock:
                self._waiters[action_id] = waiter
            message = {
                "schema": "phoenix.agent/1", "type": "submit_action",
                "session_id": self.session_id,
                "sequence": self._next_sequence(),
                "task_id": task_id, "generation": self.generation,
                "payload": {"action_id": action_id, "action": action},
            }
            started[action_id] = time.perf_counter()
            self._send("submit_action", message)
        results = []
        for action_id in ids:
            if not waiters[action_id].wait(timeout):
                raise TransportError(
                    "verification not received for " + action_id)
            with self._lock:
                result = self._results.pop(action_id, {})
                self._waiters.pop(action_id, None)
            results.append({
                "action_id": action_id,
                "ack": self._acks.pop(action_id, None),
                "result": result,
                "round_trip_ms": round(
                    (time.perf_counter() - started[action_id]) * 1000, 3),
            })
        return results

    def submit_action(self, action: Dict[str, Any], task_id: str = "",
                      action_id: str = "",
                      timeout: float = 10.0) -> Dict[str, Any]:
        action_id = action_id or ("act_%d" % self._next_sequence())
        waiter = threading.Event()
        with self._lock:
            self._waiters[action_id] = waiter
        message = {
            "schema": "phoenix.agent/1", "type": "submit_action",
            "session_id": self.session_id,
            "sequence": self._next_sequence(),
            "task_id": task_id, "generation": self.generation,
            "payload": {"action_id": action_id, "action": action},
        }
        started = time.perf_counter()
        self._send("submit_action", message)
        sent_ms = (time.perf_counter() - started) * 1000
        if not waiter.wait(timeout):
            raise TransportError("verification not received for " + action_id)
        total_ms = (time.perf_counter() - started) * 1000
        with self._lock:
            result = self._results.pop(action_id, {})
            self._waiters.pop(action_id, None)
        return {"action_id": action_id, "ack": self._acks.pop(action_id, None),
                "result": result, "send_ms": round(sent_ms, 3),
                "round_trip_ms": round(total_ms, 3)}

    def interrupt(self, reason: str = "interrupt",
                  supersede: bool = False, new_task_id: str = "") -> None:
        kind = "supersede_task" if supersede else "interrupt"
        self.generation += 1
        message = {
            "schema": "phoenix.agent/1", "type": kind,
            "session_id": self.session_id,
            "sequence": self._next_sequence(),
            "task_id": new_task_id, "generation": self.generation,
            "payload": {"reason": reason, "new_task_id": new_task_id},
        }
        self._send(kind, message)

    def ping(self, timeout: float = 5.0) -> float:
        """Wire round trip in milliseconds, measured on pong echo."""
        if self._conn is None:
            raise TransportError("not connected")
        sequence = self._next_sequence()
        started_ns = time.monotonic_ns()
        frame = encode_frame("ping", sequence, self.generation,
                             {"sent_ns": started_ns}, b"")
        with self._send_lock:
            self._conn.sendall(frame)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            pong = getattr(self, "_last_pong", None)
            if pong is not None and pong[0] == sequence:
                return round((pong[1] - started_ns) / 1e6, 3)
            time.sleep(0.0005)
        raise TransportError("pong not received")

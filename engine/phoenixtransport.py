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
import math
import os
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
MAX_SCREEN_BATCH_PACKETS = 64
MAX_CONTROL_QUEUE = 256
MAX_ACTION_QUEUE = 64
MAX_PENDING_CONNECTIONS = 8
DEFAULT_SEND_TIMEOUT_S = 2.0


class TransportError(Exception):
    pass


def _valid_timeout(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not math.isfinite(float(value)) \
            or not 0.05 <= float(value) <= 60.0:
        raise TransportError("send timeout must be bounded and numeric")
    return float(value)


def _valid_operation_timeout(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not math.isfinite(float(value)) \
            or not 0.001 <= float(value) <= 3600.0:
        raise TransportError("timeout must be bounded and numeric")
    return float(value)


def _apply_send_timeout(conn: socket.socket, timeout_s: float) -> None:
    """Bound socket sends without turning receives into timed reads."""
    timeout_s = _valid_timeout(timeout_s)
    if os.name == "nt":
        try:
            conn.setsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO,
                            int(timeout_s * 1000))
        except (AttributeError, OSError):
            pass
        return
    try:
        seconds = int(timeout_s)
        micros = int(round((timeout_s - seconds) * 1000000))
        conn.setsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO,
                        struct.pack("ll", seconds, micros))
    except (AttributeError, OSError, struct.error):
        try:
            conn.setsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO,
                            int(timeout_s * 1000))
        except (AttributeError, OSError):
            pass


def encode_frame(kind: str, sequence: int, generation: int,
                 header: Dict[str, Any], payload: bytes = b"") -> bytes:
    if kind not in TYPE_CODES:
        raise TransportError("unknown frame type")
    if isinstance(sequence, bool) or not isinstance(sequence, int) \
            or sequence < 0:
        raise TransportError("frame sequence must be a nonnegative integer")
    if isinstance(generation, bool) or not isinstance(generation, int) \
            or generation < 0:
        raise TransportError("frame generation must be a nonnegative integer")
    if not isinstance(header, dict):
        raise TransportError("frame header must be an object")
    if not isinstance(payload, (bytes, bytearray, memoryview)):
        raise TransportError("frame payload must be bytes")
    payload = bytes(payload)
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
    if not isinstance(header, dict):
        raise TransportError("frame header must be an object")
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

    def clear(self) -> int:
        with self.condition:
            removed = len(self.items)
            self.dropped += removed
            self.items.clear()
            self.condition.notify_all()
            return removed


class DirectTransportServer:
    """Persistent streaming server bound to one AgentSession.

    The session owns protocol truth: authentication, generation,
    stale action refusal, execution and verification. This server
    owns wire speed: binary frames, latest sight backpressure and
    push delivery the moment an observation or result exists.
    """

    def __init__(self, session: Any, host: str = "127.0.0.1",
                 port: int = 8767,
                 control_capacity: int = MAX_CONTROL_QUEUE,
                 action_capacity: int = MAX_ACTION_QUEUE,
                 send_timeout_s: float = DEFAULT_SEND_TIMEOUT_S) -> None:
        self.session = session
        self.host = host
        self.port = port
        if isinstance(control_capacity, bool) \
                or not isinstance(control_capacity, int) \
                or not 1 <= control_capacity <= 4096:
            raise TransportError("control capacity is invalid")
        if isinstance(action_capacity, bool) \
                or not isinstance(action_capacity, int) \
                or not 1 <= action_capacity <= 1024:
            raise TransportError("action capacity is invalid")
        self.control_capacity = control_capacity
        self.action_capacity = action_capacity
        self.send_timeout_s = _valid_timeout(send_timeout_s)
        self._listener: Optional[socket.socket] = None
        self._conn: Optional[socket.socket] = None
        self._pending: set = set()
        self._lock = threading.RLock()
        self._send_lock = threading.Lock()
        self._hello_lock = threading.Lock()
        self._running = False
        self._threads: List[threading.Thread] = []
        self._control_queue: deque = deque()
        self._control_condition = threading.Condition()
        self._action_queue: deque = deque()
        self._action_condition = threading.Condition()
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
            "unauthenticated_frames_dropped": 0,
            "preauth_screen_dropped": 0,
            "preauth_audio_dropped": 0,
            "control_dropped": 0,
            "actions_dropped_backpressure": 0,
            "replacements": 0,
            "last_rtt_ms": None,
        }

    # lifecycle -----------------------------------------------------
    def start(self) -> Dict[str, Any]:
        if self._running:
            return {"ok": True, "host": self.host, "port": self.port,
                    "transport": "direct binary streaming"}
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((self.host, self.port))
        listener.listen(MAX_PENDING_CONNECTIONS + 2)
        listener.settimeout(0.5)
        self._listener = listener
        self.port = listener.getsockname()[1]
        self._running = True
        for target in (self._accept_loop, self._write_loop,
                       self._action_loop):
            thread = threading.Thread(target=target, daemon=True)
            thread.start()
            self._threads.append(thread)
        return {"ok": True, "host": self.host, "port": self.port,
                "transport": "direct binary streaming"}

    def _clear_queues(self) -> Dict[str, int]:
        with self._control_condition:
            control = len(self._control_queue)
            self._control_queue.clear()
            self._control_condition.notify_all()
        with self._action_condition:
            actions = len(self._action_queue)
            self._action_queue.clear()
            self._action_condition.notify_all()
        screen = self._screen_queue.clear()
        audio = self._audio_queue.clear()
        with self._lock:
            self.metrics["control_dropped"] += control
            self.metrics["actions_dropped_backpressure"] += actions
        return {"control": control, "actions": actions,
                "screen": screen, "audio": audio}

    def _close_socket(self, conn: Optional[socket.socket]) -> None:
        if conn is None:
            return
        try:
            conn.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            conn.close()
        except OSError:
            pass

    def _disconnect(self, conn: socket.socket) -> None:
        with self._lock:
            was_active = self._conn is conn
            if was_active:
                self._conn = None
            self._pending.discard(conn)
        if was_active:
            self._clear_queues()
            disconnect = getattr(self.session, "disconnect", None)
            if callable(disconnect):
                disconnect()
            self.request_screen_resync(
                "authenticated connection ended and full frame is required")
        self._close_socket(conn)

    def stop(self) -> None:
        self._running = False
        with self._lock:
            connections = list(self._pending)
            if self._conn is not None:
                connections.append(self._conn)
            self._conn = None
            self._pending.clear()
        self._clear_queues()
        disconnect = getattr(self.session, "disconnect", None)
        if callable(disconnect):
            disconnect()
        for conn in connections:
            self._close_socket(conn)
        if self._listener is not None:
            self._listener.close()
            self._listener = None
        with self._control_condition:
            self._control_condition.notify_all()
        with self._action_condition:
            self._action_condition.notify_all()

    def _accept_loop(self) -> None:
        while self._running and self._listener is not None:
            try:
                conn, _addr = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            _apply_send_timeout(conn, self.send_timeout_s)
            with self._lock:
                self._threads = [thread for thread in self._threads
                                 if thread.is_alive()]
                if len(self._pending) >= MAX_PENDING_CONNECTIONS:
                    self.metrics["unauthenticated_frames_dropped"] += 1
                    self._close_socket(conn)
                    continue
                self._pending.add(conn)
                self.metrics["connections"] += 1
            thread = threading.Thread(target=self._read_loop, args=(conn,),
                                      daemon=True)
            thread.start()
            with self._lock:
                self._threads.append(thread)

    def _activate(self, conn: socket.socket) -> None:
        """Make an authenticated connection the only sight consumer.

        Replacement clears every queued frame from the prior owner,
        so stale screen, audio, control and action work can never
        cross into the new session.
        """
        with self._lock:
            old = self._conn
            replaced = old is not None and old is not conn
            self._conn = conn
            self._pending.discard(conn)
            if replaced:
                self.metrics["replacements"] += 1
        self._clear_queues()
        self.request_screen_resync(
            "authenticated connection needs a fresh full frame")
        if replaced:
            self._close_socket(old)

    def _is_active(self, conn: socket.socket) -> bool:
        with self._lock:
            return self._conn is conn

    def _active_conn(self) -> Optional[socket.socket]:
        with self._lock:
            return self._conn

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

    def push_screen(self, metadata: Dict[str, Any], image: bytes) -> bool:
        return self.push_screen_batch([(metadata, image)])

    def push_screen_batch(self, packets: List[Tuple[Dict[str, Any], bytes]]) -> bool:
        """Push one screen batch atomically, latest wins.

        Authentication comes before screen. With no authenticated
        owner the batch is dropped and resync is marked, so sight is
        never queued for a later unauthenticated or replacement
        connection. Tile batches travel whole or not at all.
        """
        if not isinstance(packets, list) or not packets \
                or len(packets) > MAX_SCREEN_BATCH_PACKETS:
            self.request_screen_resync("screen batch size is invalid")
            return False
        if self._active_conn() is None:
            with self._lock:
                self.metrics["preauth_screen_dropped"] += len(packets)
                self._screen_batches_dropped += 1
            self.request_screen_resync(
                "screen dropped before authentication and full frame is required")
            return False
        total = 0
        for metadata, image in packets:
            if not isinstance(metadata, dict) \
                    or not isinstance(image, (bytes, bytearray, memoryview)):
                self.request_screen_resync("screen packet is invalid")
                return False
            total += len(image)
            if total > MAX_PAYLOAD_BYTES:
                self.request_screen_resync("screen batch is too large")
                return False
        frames = []
        composite = False
        generation = getattr(self.session, "generation", 0)
        if isinstance(generation, bool) or not isinstance(generation, int):
            generation = 0
        for metadata, image in packets:
            if metadata.get("frame_kind") in ("full", "tile"):
                composite = True
            frames.append(encode_frame(
                "screen_observation", self._next_sequence(),
                generation, metadata, bytes(image)))
        if self._active_conn() is None:
            with self._lock:
                self.metrics["preauth_screen_dropped"] += len(packets)
                self._screen_batches_dropped += 1
            self.request_screen_resync(
                "screen dropped before authentication and full frame is required")
            return False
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
        return True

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
            self._screen_resync_reason = str(reason)[:300]

    def push_audio(self, metadata: Dict[str, Any], pcm: bytes) -> bool:
        if self._active_conn() is None:
            with self._lock:
                self.metrics["preauth_audio_dropped"] += 1
            return False
        generation = getattr(self.session, "generation", 0)
        if isinstance(generation, bool) or not isinstance(generation, int):
            generation = 0
        frame = encode_frame("audio_observation", self._next_sequence(),
                             generation, metadata, pcm)
        if self._active_conn() is None:
            with self._lock:
                self.metrics["preauth_audio_dropped"] += 1
            return False
        self._audio_queue.put(frame)
        with self._control_condition:
            self._control_condition.notify_all()
        return True

    def push_message(self, message: Dict[str, Any],
                     target: Optional[socket.socket] = None) -> bool:
        """Queue one envelope for the authenticated owner only.

        The control queue is bounded. Droppable observations make
        room first. A queue full of undroppable results disconnects
        the slow owner instead of growing without bound or silently
        losing an acknowledgement.
        """
        if not isinstance(message, dict):
            return False
        owner = target or self._active_conn()
        if owner is None or not self._is_active(owner):
            with self._lock:
                self.metrics["control_dropped"] += 1
            return False
        kind = message.get("type", "protocol_error")
        if kind not in TYPE_CODES:
            kind = "protocol_error"
        sequence = message.get("sequence", 0)
        generation = message.get("generation", 0)
        if isinstance(sequence, bool) or not isinstance(sequence, int) \
                or sequence < 0:
            sequence = self._next_sequence()
        if isinstance(generation, bool) or not isinstance(generation, int) \
                or generation < 0:
            generation = 0
        frame = encode_frame(kind, sequence, generation, message, b"")
        overflow = False
        with self._control_condition:
            if len(self._control_queue) >= self.control_capacity:
                for item in list(self._control_queue):
                    if item[0] in DROPPABLE_TYPES:
                        self._control_queue.remove(item)
                        with self._lock:
                            self.metrics["control_dropped"] += 1
                        break
                else:
                    overflow = True
            if not overflow:
                self._control_queue.append((kind, frame, owner))
            self._control_condition.notify_all()
        if overflow:
            with self._lock:
                self.metrics["control_dropped"] += 1
            self._disconnect(owner)
            return False
        return True

    def _send_message_direct(self, conn: socket.socket,
                             message: Dict[str, Any]) -> bool:
        kind = message.get("type", "protocol_error")
        if kind not in TYPE_CODES:
            kind = "protocol_error"
        sequence = message.get("sequence", 0)
        generation = message.get("generation", 0)
        if isinstance(sequence, bool) or not isinstance(sequence, int) \
                or sequence < 0:
            sequence = self._next_sequence()
        if isinstance(generation, bool) or not isinstance(generation, int) \
                or generation < 0:
            generation = 0
        frame = encode_frame(kind, sequence, generation, message, b"")
        return self._send_raw(conn, frame, kind)

    def _write_loop(self) -> None:
        while self._running:
            conn = self._active_conn()
            if conn is None:
                with self._control_condition:
                    self._control_condition.wait(0.05)
                continue
            sent_any = False
            while True:
                with self._control_condition:
                    item = (self._control_queue.popleft()
                            if self._control_queue else None)
                if item is None:
                    break
                kind, frame, target = item
                if target is not conn or not self._is_active(conn):
                    with self._lock:
                        self.metrics["control_dropped"] += 1
                    continue
                if not self._send_raw(conn, frame, kind):
                    self._disconnect(conn)
                    sent_any = True
                    break
                sent_any = True
            if not self._is_active(conn):
                continue
            batch = self._screen_queue.get_nowait()
            if batch is not None:
                frames, _composite = batch
                failed = False
                for frame in frames:
                    if not self._is_active(conn) \
                            or not self._send_raw(conn, frame,
                                                  "screen_observation"):
                        failed = True
                        break
                if failed and self._is_active(conn):
                    self._disconnect(conn)
                sent_any = True
            if self._is_active(conn):
                frame = self._audio_queue.get_nowait()
                if frame is not None:
                    if not self._send_raw(conn, frame, "audio_observation"):
                        self._disconnect(conn)
                    sent_any = True
            if not sent_any:
                with self._control_condition:
                    self._control_condition.wait(0.05)

    def _action_loop(self) -> None:
        """Execute prepared actions away from the read loop.

        Interrupt frames stay readable while the executor is busy.
        Queued actions from a superseded generation are refused by
        the session when this worker reaches them.
        """
        while self._running:
            with self._action_condition:
                while self._running and not self._action_queue:
                    self._action_condition.wait(0.05)
                if not self._running:
                    return
                item = self._action_queue.popleft() if self._action_queue else None
            if item is None:
                continue
            conn, prepared = item
            try:
                replies = self.session.execute_prepared_action(prepared)
            except Exception as exc:
                replies = [{
                    "schema": "phoenix.agent/1", "type": "protocol_error",
                    "session_id": getattr(self.session, "session_id", ""),
                    "sequence": self._next_sequence(), "task_id": "",
                    "generation": getattr(self.session, "generation", 0),
                    "payload": {"code": "protocol_error",
                                "message": str(exc)[:300]},
                }]
            for reply in replies:
                self.push_message(reply, target=conn)
            drain = getattr(self.session, "drain_outbound", None)
            if callable(drain):
                for queued in drain():
                    if all(queued is not reply for reply in replies):
                        self.push_message(queued, target=conn)

    # receiving -----------------------------------------------------
    def _protocol_error(self, message: Dict[str, Any], exc: Exception) -> Dict[str, Any]:
        code = getattr(exc, "code", "protocol_error")
        text = getattr(exc, "message", str(exc))
        task_id = message.get("task_id", "")
        if not isinstance(task_id, str):
            task_id = ""
        return {
            "schema": "phoenix.agent/1", "type": "protocol_error",
            "session_id": getattr(self.session, "session_id", ""),
            "sequence": self._next_sequence(), "task_id": task_id[:256],
            "generation": getattr(self.session, "generation", 0),
            "payload": {"code": str(code)[:80], "message": str(text)[:300]},
        }

    def _drain_session_outbound(self, conn: socket.socket,
                                replies: List[Dict[str, Any]]) -> None:
        drain = getattr(self.session, "drain_outbound", None)
        if not callable(drain):
            return
        for queued in drain():
            if all(queued is not reply for reply in replies):
                self.push_message(queued, target=conn)

    def _read_loop(self, conn: socket.socket) -> None:
        last_sequence = -1
        hello_attempts = 0
        try:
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
                if frame["sequence"] <= last_sequence:
                    with self._lock:
                        self.metrics["unauthenticated_frames_dropped"] += 1
                    if self._is_active(conn):
                        self._send_message_direct(conn, self._protocol_error(
                            header, TransportError("frame sequence must rise")))
                    continue
                last_sequence = frame["sequence"]
                if kind == "hello":
                    hello_attempts += 1
                    if hello_attempts > 3:
                        return
                    if header.get("sequence") != frame["sequence"] \
                            or header.get("generation", 0) != frame["generation"] \
                            or header.get("type") != "hello":
                        self._send_message_direct(conn, self._protocol_error(
                            header, TransportError("hello envelope does not match frame")))
                        continue
                    with self._hello_lock:
                        try:
                            replies = self.session.handle_message(header)
                        except Exception as exc:
                            self._send_message_direct(
                                conn, self._protocol_error(header, exc))
                            continue
                        self._activate(conn)
                        for reply in replies:
                            self._send_message_direct(conn, reply)
                        self._drain_session_outbound(conn, replies)
                    continue
                if not self._is_active(conn):
                    with self._lock:
                        self.metrics["unauthenticated_frames_dropped"] += 1
                    continue
                if kind == "ping":
                    pong = encode_frame(
                        "pong", frame["sequence"], frame["generation"],
                        {"echo_sent_ns": frame["sent_monotonic_ns"]}, b"")
                    if not self._send_raw(conn, pong, "pong"):
                        return
                    continue
                if header.get("sequence") != frame["sequence"] \
                        or header.get("generation") != frame["generation"] \
                        or header.get("type") != kind:
                    self._send_message_direct(conn, self._protocol_error(
                        header, TransportError("envelope does not match frame")))
                    continue
                if kind == "resync_request":
                    payload = header.get("payload")
                    if header.get("session_id") != getattr(self.session, "session_id", "") \
                            or frame["generation"] != getattr(self.session, "generation", 0) \
                            or not isinstance(payload, dict):
                        with self._lock:
                            self.metrics["unauthenticated_frames_dropped"] += 1
                        continue
                    reason = payload.get("reason", "consumer composite invalid")
                    self.request_screen_resync(
                        reason if isinstance(reason, str) else "consumer composite invalid")
                    continue
                if kind == "submit_action":
                    with self._lock:
                        self.metrics["actions_received"] += 1
                    try:
                        prepared = self.session.prepare_action(header)
                    except Exception as exc:
                        self._send_message_direct(
                            conn, self._protocol_error(header, exc))
                        continue
                    if prepared.get("replies") is not None:
                        for reply in prepared["replies"]:
                            self._send_message_direct(conn, reply)
                        self._drain_session_outbound(conn, prepared["replies"])
                        continue
                    if prepared.get("ack") is not None:
                        self._send_message_direct(conn, prepared["ack"])
                        self._drain_session_outbound(conn, [prepared["ack"]])
                    queued = False
                    with self._action_condition:
                        if len(self._action_queue) < self.action_capacity:
                            self._action_queue.append((conn, prepared))
                            self._action_condition.notify_all()
                            queued = True
                    if not queued:
                        with self._lock:
                            self.metrics["actions_dropped_backpressure"] += 1
                        error = {
                            "schema": "phoenix.agent/1",
                            "type": "execution_error",
                            "session_id": getattr(self.session, "session_id", ""),
                            "sequence": self._next_sequence(),
                            "task_id": prepared.get("task_id", ""),
                            "generation": getattr(self.session, "generation", 0),
                            "payload": {
                                "action_id": prepared.get("action_id", ""),
                                "code": "backpressure",
                                "message": "action queue is full",
                            },
                        }
                        self._send_message_direct(conn, error)
                    continue
                if kind in ("interrupt", "supersede_task"):
                    with self._lock:
                        self.metrics["interrupts_received"] += 1
                    with self._screen_queue.condition:
                        if any(composite for _frames, composite
                               in self._screen_queue.items):
                            self.request_screen_resync(
                                "composite sight dropped on interrupt")
                    self._screen_queue.clear()
                    self._audio_queue.clear()
                try:
                    replies = self.session.handle_message(header)
                except Exception as exc:
                    self._send_message_direct(
                        conn, self._protocol_error(header, exc))
                    continue
                for reply in replies:
                    self._send_message_direct(conn, reply)
                self._drain_session_outbound(conn, replies)
                if kind == "session_close":
                    return
        finally:
            self._disconnect(conn)

    def state(self) -> Dict[str, Any]:
        with self._lock:
            connected = self._conn is not None
            pending = len(self._pending)
            metrics = dict(self.metrics)
            resync = self._screen_resync_needed
        with self._control_condition:
            control_depth = len(self._control_queue)
        with self._action_condition:
            action_depth = len(self._action_queue)
        return {
            "transport": "direct binary streaming",
            "host": self.host, "port": self.port,
            "connected": connected,
            "authenticated": connected,
            "pending_connections": pending,
            "control_queue_depth": control_depth,
            "control_queue_capacity": self.control_capacity,
            "action_queue_depth": action_depth,
            "action_queue_capacity": self.action_capacity,
            "send_timeout_s": self.send_timeout_s,
            "screen_queue_dropped_stale": self._screen_queue.dropped,
            "screen_batches_dropped": self._screen_batches_dropped,
            "screen_resync_needed": resync,
            "audio_queue_dropped_stale": self._audio_queue.dropped,
            "metrics": metrics,
            "session": self.session.state(),
        }


class DirectTransportClient:
    """Reference Muse side client for the direct transport.

    A reader thread receives pushed observations and results the
    moment they exist. Action submission waits on the matching
    verification frame, never on polling.
    """

    def __init__(self, host: str = "127.0.0.1", port: int = 8767,
                 auth_token: str = "", agent_name: str = "Muse",
                 send_timeout_s: float = DEFAULT_SEND_TIMEOUT_S,
                 resume_session_id: str = "",
                 last_acked_sequence: int = -1) -> None:
        self.host = host
        self.port = port
        self.auth_token = auth_token
        self.agent_name = agent_name
        self.send_timeout_s = _valid_timeout(send_timeout_s)
        if not isinstance(resume_session_id, str) \
                or len(resume_session_id) > 128 \
                or isinstance(last_acked_sequence, bool) \
                or not isinstance(last_acked_sequence, int) \
                or last_acked_sequence < -1:
            raise TransportError("resume fields are invalid")
        self.resume_session_id = resume_session_id
        self.last_acked_sequence = last_acked_sequence
        self.session_id = ""
        self.generation = 0
        self._sequence = 0
        self._conn: Optional[socket.socket] = None
        self._send_lock = threading.Lock()
        self._lock = threading.RLock()
        self._waiters: Dict[str, threading.Event] = {}
        self._interrupt_acks: Dict[int, threading.Event] = {}
        self._results: Dict[str, Dict[str, Any]] = {}
        self._acks: Dict[str, Dict[str, Any]] = {}
        self.latest_screen: Optional[Dict[str, Any]] = None
        self.latest_audio: Optional[Dict[str, Any]] = None
        self.screen_frames_received = 0
        self.audio_frames_received = 0
        self.transcripts: deque = deque(maxlen=128)
        self.transcripts_received = 0
        self.last_received_sequence = -1
        self.heartbeats_sent = 0
        self.heartbeat_acks = 0
        self.last_heartbeat_ack_ns = 0
        self._screen_condition = threading.Condition()
        self._audio_condition = threading.Condition()
        self._transcript_condition = threading.Condition()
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
        self._heartbeat_stop = threading.Event()
        self._heartbeat_thread: Optional[threading.Thread] = None

    @property
    def connected(self) -> bool:
        return bool(self._running and self._conn is not None
                    and self.welcome and not self.welcome.get("error"))

    def connect(self, timeout: float = 5.0) -> Dict[str, Any]:
        timeout = _valid_operation_timeout(timeout)
        if self._conn is not None:
            raise TransportError("already connected")
        with self._lock:
            self.session_id = ""
            self.generation = 0
            self._sequence = 0
            self.welcome = None
            self._waiters.clear()
            self._results.clear()
            self._acks.clear()
            # A reconnect must never satisfy a waiter with sight,
            # sound or words from the previous connection.
            self.latest_screen = None
            self.latest_audio = None
            self.latest_composite = None
            self.screen_frames_received = 0
            self.audio_frames_received = 0
            self.transcripts.clear()
            self.transcripts_received = 0
            self._resync_requested_for = -1
            if CompositeAssembler is not None:
                self.assembler = CompositeAssembler()
        conn = socket.create_connection((self.host, self.port),
                                        timeout=timeout)
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        conn.settimeout(None)
        _apply_send_timeout(conn, self.send_timeout_s)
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
                        "agent_name": self.agent_name,
                        "resume_session_id": self.resume_session_id,
                        "last_acked_sequence": self.last_acked_sequence},
        }
        try:
            self._send("hello", hello)
            deadline = time.monotonic() + timeout
            while self.welcome is None and time.monotonic() < deadline:
                time.sleep(0.002)
            if self.welcome is None:
                raise TransportError("welcome not received")
        except Exception:
            self.close()
            raise
        if self.welcome.get("error"):
            error = dict(self.welcome)
            self.close()
            self.welcome = error
            return error
        self._start_heartbeat()
        return self.welcome

    def _start_heartbeat(self) -> None:
        interval = (self.welcome or {}).get("heartbeat_interval_s", 5)
        if isinstance(interval, bool) \
                or not isinstance(interval, (int, float)) \
                or not math.isfinite(float(interval)):
            interval = 5.0
        interval = max(0.05, min(60.0, float(interval)))
        self._heartbeat_stop.clear()
        thread = threading.Thread(
            target=self._heartbeat_loop, args=(interval,), daemon=True)
        self._heartbeat_thread = thread
        thread.start()

    def _heartbeat_loop(self, interval: float) -> None:
        while not self._heartbeat_stop.wait(interval):
            if self._conn is None or not self.welcome \
                    or self.welcome.get("error"):
                return
            try:
                self._send("heartbeat", {
                    "schema": "phoenix.agent/1", "type": "heartbeat",
                    "session_id": self.session_id, "sequence": 0,
                    "task_id": "", "generation": self.generation,
                    "payload": {},
                })
                self.heartbeats_sent += 1
            except Exception:
                return

    def _wake_waiters(self, code: str) -> None:
        with self._lock:
            waiters = list(self._waiters.items())
            for action_id, _waiter in waiters:
                self._results.setdefault(action_id, {
                    "type": "execution_error",
                    "payload": {"action_id": action_id, "code": code,
                                "message": "transport closed"},
                })
        for _action_id, waiter in waiters:
            waiter.set()

    def _cleanup_waiter(self, action_id: str) -> None:
        with self._lock:
            self._waiters.pop(action_id, None)
            self._results.pop(action_id, None)
            self._acks.pop(action_id, None)

    def close(self) -> None:
        self._heartbeat_stop.set()
        self._running = False
        conn, self._conn = self._conn, None
        self._wake_waiters("transport_closed")
        if conn is not None:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            conn.close()
        with self._screen_condition:
            self._screen_condition.notify_all()
        with self._composite_condition:
            self._composite_condition.notify_all()
        with self._audio_condition:
            self._audio_condition.notify_all()
        with self._transcript_condition:
            self._transcript_condition.notify_all()

    def _next_sequence(self) -> int:
        with self._lock:
            self._sequence += 1
            return self._sequence

    def _send(self, kind: str, message: Dict[str, Any],
              payload: bytes = b"") -> float:
        conn = self._conn
        if conn is None:
            raise TransportError("not connected")
        generation = message.get("generation", self.generation)
        started = time.perf_counter()
        try:
            with self._send_lock:
                # Sequence allocation and wire order are one step, so
                # heartbeat, interrupt and action frames cannot cross.
                sequence = self._next_sequence()
                message["sequence"] = sequence
                frame = encode_frame(kind, sequence, generation,
                                     message, payload)
                conn.sendall(frame)
        except OSError as exc:
            raise TransportError("send failed or timed out") from exc
        return started

    def _read_loop(self) -> None:
        conn = self._conn
        if conn is None:
            return
        try:
            self._read_frames(conn)
        finally:
            if self._conn is conn:
                self._running = False
                self._conn = None
                self._heartbeat_stop.set()
            try:
                conn.close()
            except OSError:
                pass
            self._wake_waiters("transport_closed")
            with self._screen_condition:
                self._screen_condition.notify_all()
            with self._composite_condition:
                self._composite_condition.notify_all()
            with self._audio_condition:
                self._audio_condition.notify_all()
            with self._transcript_condition:
                self._transcript_condition.notify_all()

    def _read_frames(self, conn: socket.socket) -> None:
        while self._running and self._conn is conn:
            try:
                frame = decode_frame(conn)
            except (TransportError, OSError):
                return
            kind = frame["type"]
            header = frame["header"]
            authenticated = bool(self.welcome
                                 and not self.welcome.get("error"))
            if kind in ("screen_observation", "audio_observation",
                        "transcript_observation") and not authenticated:
                continue
            generation = header.get("generation")
            if authenticated and isinstance(generation, int) \
                    and not isinstance(generation, bool) and generation >= 0:
                self.generation = max(self.generation, generation)
            wire_sequence = frame.get("sequence", 0)
            if isinstance(wire_sequence, int) \
                    and not isinstance(wire_sequence, bool):
                self.last_received_sequence = max(
                    self.last_received_sequence, wire_sequence)
            if kind == "screen_observation":
                captured = header.get("captured_monotonic_ns",
                                      frame["sent_monotonic_ns"])
                if isinstance(captured, bool) \
                        or not isinstance(captured, (int, float)) \
                        or not math.isfinite(float(captured)):
                    captured = frame["sent_monotonic_ns"]
                frame["frame_age_ms"] = round(max(
                    0.0, (frame["received_monotonic_ns"]
                          - float(captured)) / 1e6), 3)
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
                captured = header.get("captured_monotonic_ns",
                                      frame["sent_monotonic_ns"])
                if isinstance(captured, bool) \
                        or not isinstance(captured, (int, float)) \
                        or not math.isfinite(float(captured)):
                    captured = frame["sent_monotonic_ns"]
                frame["audio_age_ms"] = round(max(
                    0.0, (frame["received_monotonic_ns"]
                          - float(captured)) / 1e6), 3)
                with self._audio_condition:
                    self.latest_audio = frame
                    self.audio_frames_received += 1
                    self._audio_condition.notify_all()
            elif kind == "pong":
                self._last_pong = (frame["sequence"],
                                   frame["received_monotonic_ns"])
            elif kind == "heartbeat_ack":
                self.heartbeat_acks += 1
                self.last_heartbeat_ack_ns = \
                    frame["received_monotonic_ns"]
            elif kind == "transcript_observation":
                with self._transcript_condition:
                    self.transcripts.append(header)
                    self.transcripts_received += 1
                    self._transcript_condition.notify_all()
            elif kind == "welcome":
                payload = header.get("payload")
                if not isinstance(payload, dict):
                    payload = {}
                session_id = header.get("session_id", "")
                self.session_id = session_id if isinstance(session_id, str) else ""
                if isinstance(generation, int) \
                        and not isinstance(generation, bool) \
                        and generation >= 0:
                    self.generation = generation
                self.welcome = payload
            elif kind in ("action_ack", "verification_result",
                          "execution_error", "protocol_error"):
                payload = header.get("payload")
                if not isinstance(payload, dict):
                    payload = {}
                action_id = payload.get("action_id", "")
                if not isinstance(action_id, str):
                    action_id = ""
                if kind == "action_ack" and payload.get(
                        "acknowledged") in ("interrupt", "supersede_task"):
                    result = payload.get("result")
                    gen = result.get("generation") if isinstance(
                        result, dict) else None
                    with self._lock:
                        ack_event = self._interrupt_acks.get(gen)
                    if ack_event is not None:
                        ack_event.set()
                if kind == "action_ack" and action_id:
                    with self._lock:
                        if action_id in self._waiters:
                            self._acks[action_id] = header
                            while len(self._acks) > 256:
                                self._acks.pop(next(iter(self._acks)))
                if kind in ("verification_result", "execution_error",
                            "protocol_error") and action_id:
                    with self._lock:
                        waiter = self._waiters.get(action_id)
                        if waiter is not None:
                            self._results[action_id] = header
                    if waiter is not None:
                        waiter.set()
                if kind == "protocol_error" and self.welcome is None:
                    self.welcome = {"error": payload}

    def wait_screen(self, after_sequence: int = 0,
                    timeout: float = 5.0) -> Optional[Dict[str, Any]]:
        if isinstance(after_sequence, bool) \
                or not isinstance(after_sequence, int):
            raise TransportError("after sequence must be an integer")
        deadline = time.monotonic() + _valid_operation_timeout(timeout)
        with self._screen_condition:
            while True:
                frame = self.latest_screen
                sequence = frame["header"].get("sequence", 0) if frame else 0
                if isinstance(sequence, bool) \
                        or not isinstance(sequence, int):
                    sequence = 0
                if frame is not None and sequence > after_sequence:
                    return frame
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._screen_condition.wait(remaining)

    def wait_audio(self, after_count: int = 0,
                   timeout: float = 5.0) -> Optional[Dict[str, Any]]:
        """Block for the next audio chunk past a received count."""
        if isinstance(after_count, bool) \
                or not isinstance(after_count, int) or after_count < 0:
            raise TransportError("after count must be a nonnegative integer")
        deadline = time.monotonic() + _valid_operation_timeout(timeout)
        with self._audio_condition:
            while True:
                if self.audio_frames_received > after_count \
                        and self.latest_audio is not None:
                    return self.latest_audio
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not self._running:
                    return None
                self._audio_condition.wait(remaining)

    def wait_transcript(self, after_count: int = 0,
                        timeout: float = 5.0) -> Optional[Dict[str, Any]]:
        """Block for the next transcript observation past a count."""
        if isinstance(after_count, bool) \
                or not isinstance(after_count, int) or after_count < 0:
            raise TransportError("after count must be a nonnegative integer")
        deadline = time.monotonic() + _valid_operation_timeout(timeout)
        with self._transcript_condition:
            while True:
                if self.transcripts_received > after_count \
                        and self.transcripts:
                    return self.transcripts[-1]
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not self._running:
                    return None
                self._transcript_condition.wait(remaining)

    def mark_handoff(self, stage: str) -> int:
        """Stamp a host side handoff stage in monotonic ns.

        Stages: tool_start, image_injected, decision_start,
        decision_submit. Combined with captured, transport received
        and observation ready stamps this separates delivery
        overhead from actual model inference.
        """
        if stage not in ("tool_start", "image_injected",
                         "decision_start", "decision_submit"):
            raise TransportError("unknown handoff stage")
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
        if isinstance(after_composite_sequence, bool) \
                or not isinstance(after_composite_sequence, int):
            raise TransportError("after sequence must be an integer")
        deadline = time.monotonic() + _valid_operation_timeout(timeout)
        with self._composite_condition:
            while True:
                current = self.latest_composite
                sequence = current["metadata"].get(
                    "composite_sequence", 0) if current else 0
                if isinstance(sequence, bool) \
                        or not isinstance(sequence, int):
                    sequence = 0
                if current is not None and sequence > after_composite_sequence:
                    return current
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._composite_condition.wait(remaining)

    def submit_actions(self, actions: List[Dict[str, Any]],
                       task_id: str = "",
                       timeout: float = 10.0) -> List[Dict[str, Any]]:
        """Pipeline a batch of safe actions, verify every one.

        Waiters are removed on success, timeout, send failure and
        transport close. A late result for a timed out action is
        ignored instead of accumulating in client state.
        """
        timeout = _valid_operation_timeout(timeout)
        if not isinstance(actions, list) or not actions \
                or len(actions) > MAX_ACTION_QUEUE:
            raise TransportError("action batch size is invalid")
        if not isinstance(task_id, str) or len(task_id) > 256:
            raise TransportError("task id is invalid")
        safe = {"move", "click", "double_click", "scroll", "drag",
                "type_text", "press_key", "hotkey", "paste",
                "clipboard_set", "wait"}
        aliases = {"type": "type_text", "key": "press_key"}
        normalized = []
        for action in actions:
            if not isinstance(action, dict):
                raise TransportError("action must be an object")
            kind = aliases.get(action.get("type"), action.get("type"))
            if kind not in safe:
                raise TransportError("action type does not batch")
            normalized.append(dict(action, type=kind))
        waiters: Dict[str, threading.Event] = {}
        started: Dict[str, float] = {}
        ids: List[str] = []
        try:
            for action in normalized:
                action_id = "act_%d" % self._next_sequence()
                waiter = threading.Event()
                with self._lock:
                    if action_id in self._waiters:
                        raise TransportError("duplicate action id")
                    self._waiters[action_id] = waiter
                ids.append(action_id)
                waiters[action_id] = waiter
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
                    result = self._results.get(action_id, {})
                    ack = self._acks.get(action_id)
                results.append({
                    "action_id": action_id,
                    "ack": ack,
                    "result": result,
                    "round_trip_ms": round(
                        (time.perf_counter() - started[action_id]) * 1000, 3),
                })
            return results
        finally:
            for action_id in ids:
                self._cleanup_waiter(action_id)

    def submit_action(self, action: Dict[str, Any], task_id: str = "",
                      action_id: str = "",
                      timeout: float = 10.0) -> Dict[str, Any]:
        timeout = _valid_operation_timeout(timeout)
        if not isinstance(action, dict):
            raise TransportError("action must be an object")
        if not isinstance(task_id, str) or len(task_id) > 256:
            raise TransportError("task id is invalid")
        if not isinstance(action_id, str) or len(action_id) > 128:
            raise TransportError("action id is invalid")
        action_id = action_id or ("act_%d" % self._next_sequence())
        waiter = threading.Event()
        with self._lock:
            if action_id in self._waiters:
                raise TransportError("duplicate action id")
            self._waiters[action_id] = waiter
        try:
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
                result = self._results.get(action_id, {})
                ack = self._acks.get(action_id)
            return {"action_id": action_id, "ack": ack,
                    "result": result, "send_ms": round(sent_ms, 3),
                    "round_trip_ms": round(total_ms, 3)}
        finally:
            self._cleanup_waiter(action_id)

    def interrupt(self, reason: str = "interrupt",
                  supersede: bool = False, new_task_id: str = "",
                  disarm: bool = False) -> None:
        if not isinstance(reason, str) or len(reason) > 512 \
                or not isinstance(new_task_id, str) \
                or len(new_task_id) > 256 \
                or not isinstance(supersede, bool) \
                or not isinstance(disarm, bool):
            raise TransportError("interrupt fields are invalid")
        kind = "supersede_task" if supersede else "interrupt"
        previous = self.generation
        self.generation += 1
        message = {
            "schema": "phoenix.agent/1", "type": kind,
            "session_id": self.session_id,
            "sequence": self._next_sequence(),
            "task_id": new_task_id, "generation": self.generation,
            "payload": {"reason": reason, "new_task_id": new_task_id,
                        "disarm": disarm},
        }
        ack_event = threading.Event()
        with self._lock:
            self._interrupt_acks[self.generation] = ack_event
        try:
            self._send(kind, message)
        except Exception:
            with self._lock:
                self._interrupt_acks.pop(self.generation, None)
            self.generation = previous
            raise
        # Interrupt is only real once the body acknowledges the new
        # generation. Returning earlier lets an executing action
        # finish as success after the caller asked to stop it.
        ack_event.wait(timeout=2.0)
        with self._lock:
            self._interrupt_acks.pop(self.generation, None)

    def ping(self, timeout: float = 5.0) -> float:
        """Wire round trip in milliseconds, measured on pong echo."""
        timeout = _valid_operation_timeout(timeout)
        if self._conn is None or not self.welcome \
                or self.welcome.get("error"):
            raise TransportError("not authenticated")
        started_ns = time.monotonic_ns()
        conn = self._conn
        sequence = 0
        try:
            with self._send_lock:
                sequence = self._next_sequence()
                frame = encode_frame("ping", sequence, self.generation,
                                     {"sent_ns": started_ns}, b"")
                conn.sendall(frame)
        except OSError as exc:
            raise TransportError("send failed or timed out") from exc
        deadline = time.monotonic() + timeout
        try:
            while time.monotonic() < deadline:
                pong = getattr(self, "_last_pong", None)
                if pong is not None and pong[0] == sequence:
                    return round((pong[1] - started_ns) / 1e6, 3)
                time.sleep(0.0005)
            raise TransportError("pong not received")
        finally:
            pong = getattr(self, "_last_pong", None)
            if pong is not None and pong[0] == sequence:
                self._last_pong = None

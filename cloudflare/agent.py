#!/usr/bin/env python3
"""Relay agent between the gated worker and the local Phoenix Vision app.

Control responses have priority over audio, and audio has priority over
frames. Only the newest unsent frame is retained. Every local request and
websocket send is time bounded, so a stalled stream reconnects instead of
blocking control or accumulating obsolete sight.
"""

import argparse
import asyncio
import hashlib
import base64
import itertools
import json
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


GET_ENGINE_ROUTES = (
    "/health",
    "/state",
    "/windows",
    "/elements",
    "/find",
    "/active",
    "/elements_diff",
    "/settings",
    "/context",
    "/tile_delta",
    "/frame_delta",
    "/audio_tokens",
    "/agent/state",
    "/agent/outbound",
    "/microphone_state",
    "/transcript_events",
    "/visual_state",
    "/concurrent_state",
    "/controller_state",
    "/controller/tray",
    "/temporal",
    "/frame",
)

# Arm and settings stay local. The relay can disarm and stop, and
# it can act only inside a session Zenas armed on the computer in
# a mode Zenas chose there.
POST_ENGINE_ROUTES = (
    "/disarm",
    "/stop",
    "/action",
    "/batch",
    "/speak",
    "/listen",
    "/privacy",
    "/overlay",
    "/wait_change",
    "/browser",
    "/assert",
    "/verify_target",
    "/calibration",
    "/frame_pump/start",
    "/frame_pump/stop",
    "/speak/interrupt",
    "/draw",
    "/point",
    "/visual_crop",
    "/temporal_mark",
    "/intent",
    "/plan_cancel",
    "/concurrent/start",
    "/concurrent/stop",
    "/concurrent/instruction",
    "/concurrent/action",
    "/concurrent/interrupt",
    "/controller/instruction",
    "/controller/action",
    "/controller/interrupt",
    "/controller/heartbeat",
    "/controller/update_check",
    "/controller/relay_health",
    "/agent/message",
    "/agent/observation",
    "/transcript_ack",
    "/clear_overlay",
)

# Streaming routes stay out on purpose. A relay request returns one whole
# response, so an open ended stream can never finish through this path.
ALLOWED_ROUTES = frozenset(
    [("GET", "/")]
    + [("GET", "/api" + route) for route in GET_ENGINE_ROUTES]
    + [("POST", "/api" + route) for route in POST_ENGINE_ROUTES]
)

FORBIDDEN_QUERY_KEYS = frozenset(
    ("token", "access_token", "gate", "authorization", "api_key", "password")
)

MAX_REQUEST_BYTES = 1024 * 1024
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
MAX_PENDING_REQUESTS = 32
USER_AGENT = "Mozilla/5.0 PhoenixVision/1.0"


def validate_route(method, raw_path):
    """Return the path and query when the pair is allowed, else raise."""
    if not isinstance(method, str) or not isinstance(raw_path, str):
        raise ValueError("method and path must be text")
    if not raw_path or raw_path != raw_path.strip():
        raise ValueError("path is invalid")
    if any(ord(char) < 32 or ord(char) == 127 for char in raw_path):
        raise ValueError("path is invalid")
    if "\\" in raw_path or "#" in raw_path:
        raise ValueError("path is invalid")
    parsed = urllib.parse.urlsplit(raw_path)
    if parsed.scheme or parsed.netloc:
        raise ValueError("path must stay local")
    if not parsed.path.startswith("/") or parsed.path.startswith("//"):
        raise ValueError("path is invalid")
    if urllib.parse.unquote(parsed.path) != parsed.path:
        raise ValueError("encoded paths are not accepted")
    if (method, parsed.path) not in ALLOWED_ROUTES:
        raise ValueError("route is not allowed")
    for key, _value in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True):
        if key.casefold() in FORBIDDEN_QUERY_KEYS:
            raise ValueError("query credentials are not accepted")
    if parsed.query:
        return parsed.path + "?" + parsed.query
    return parsed.path


def is_allowed_route(method, raw_path):
    try:
        validate_route(method, raw_path)
    except ValueError:
        return False
    return True


def validate_loopback_base(value, label):
    parsed = urllib.parse.urlsplit(value)
    if parsed.scheme != "http":
        raise ValueError(label + " must use http on this machine")
    if parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError(label + " must stay on this machine")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError(label + " is invalid")
    if parsed.path not in ("", "/"):
        raise ValueError(label + " must name only the local origin")
    return value.rstrip("/")


def validate_relay_url(value):
    parsed = urllib.parse.urlsplit(value)
    loopback = parsed.hostname in ("127.0.0.1", "localhost", "::1")
    if parsed.scheme != "wss" and not (parsed.scheme == "ws" and loopback):
        raise ValueError("relay must use wss")
    if not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("relay is invalid")
    if parsed.query or parsed.fragment:
        raise ValueError("relay query values are not accepted")
    base = value.rstrip("/")
    if parsed.path.rstrip("/") == "/agent":
        return base
    return base + "/agent"


def backoff_delay(attempt, cap=60.0):
    base = min(cap, 0.5 * (2 ** min(attempt, 10)))
    return base + random.uniform(0, base * 0.25)


class RelayCounters:
    """Exact stream counters shared by every relay task."""

    FIELDS = (
        "frame_captured", "frame_sent", "frame_rejected_local",
        "frame_dropped_obsolete", "frame_send_stalls",
        "audio_captured", "audio_sent", "audio_rejected_local",
        "audio_dropped_obsolete", "audio_send_stalls",
        "transcript_captured", "transcript_sent", "transcript_acked",
        "transcript_rejected_local",
        "control_sent", "control_send_stalls", "reconnects",
    )

    def __init__(self):
        self.values = {field: 0 for field in self.FIELDS}

    def add(self, field, amount=1):
        self.values[field] = int(self.values.get(field, 0)) + amount

    def snapshot(self):
        return dict(self.values)


class _SenderQueueView:
    """Join and size view over the sender pending work."""

    def __init__(self, sender):
        self._sender = sender

    def qsize(self):
        return self._sender._pending_count()

    async def join(self):
        await self._sender._idle.wait()


class RelaySender:
    """Priority websocket sender with latest only stream replacement.

    Priority zero is control, one is audio and two is frame. Each
    stream kind owns exactly one pending slot, so a newer frame or
    audio batch replaces the pending one in place and obsolete work
    never accumulates behind a stalled send. The earlier priority
    queue kept every replaced frame as an inactive entry, filled up
    during a stall, and then dropped the newest frame itself, so the
    relay served one stale frame and nothing fresher. Control work
    stays first in first out and bounded. The worker owns the socket
    send, so producers do not wait behind a slow frame. A send
    timeout raises and the outer connection loop reconnects cleanly.
    """

    CONTROL = 0
    AUDIO = 1
    FRAME = 2
    MAX_PENDING_CONTROL = 64

    def __init__(self, websocket, counters=None, send_timeout=2.0):
        self.websocket = websocket
        self.counters = counters or RelayCounters()
        self.send_timeout = float(send_timeout)
        self.queue = _SenderQueueView(self)
        self._control = []
        self._slots = {}
        self._wake = asyncio.Event()
        self._idle = asyncio.Event()
        self._idle.set()
        self._inflight = False
        self.worker_task = None
        self.closed = False

    async def start(self):
        if self.worker_task is None:
            self.worker_task = asyncio.create_task(self._worker())

    async def close(self):
        self.closed = True
        self._wake.set()
        if self.worker_task is not None:
            self.worker_task.cancel()
            await asyncio.gather(self.worker_task, return_exceptions=True)
            self.worker_task = None

    def _pending_count(self):
        return len(self._control) + len(self._slots)

    def _enqueue(self, priority, payload, stream_kind=None):
        if self.closed:
            raise RuntimeError("relay sender is closed")
        if stream_kind:
            if stream_kind in self._slots:
                self.counters.add(stream_kind + "_dropped_obsolete")
            self._slots[stream_kind] = (priority, payload, stream_kind)
        else:
            if len(self._control) >= self.MAX_PENDING_CONTROL:
                raise RuntimeError("relay control queue is full")
            self._control.append((priority, payload, None))
        self._idle.clear()
        self._wake.set()
        return True

    async def send_json(self, payload, priority=None, stream_kind=None):
        kind = stream_kind or payload.get("type")
        if priority is None:
            if kind == "frame":
                priority = self.FRAME
                stream_kind = "frame"
            elif kind == "audio_tokens":
                priority = self.AUDIO
                stream_kind = "audio"
            else:
                priority = self.CONTROL
                stream_kind = None
        if isinstance(payload, dict):
            payload = dict(payload)
            payload["relay_stats"] = self.counters.snapshot()
        return self._enqueue(priority, payload, stream_kind)

    def _pop_next(self):
        candidates = []
        if self._control:
            candidates.append(self._control[0])
        candidates.extend(self._slots.values())
        if not candidates:
            return None
        chosen = min(candidates, key=lambda item: item[0])
        if chosen[2] is None:
            self._control.pop(0)
        else:
            del self._slots[chosen[2]]
        return chosen

    async def _worker(self):
        while True:
            item = self._pop_next()
            if item is None:
                if not self._inflight:
                    self._idle.set()
                self._wake.clear()
                await self._wake.wait()
                if self.closed and self._pending_count() == 0:
                    return
                continue
            _priority, payload, stream_kind = item
            self._inflight = True
            try:
                text = json.dumps(payload, separators=(",", ":"))
                try:
                    await asyncio.wait_for(
                        self.websocket.send(text),
                        timeout=self.send_timeout)
                except asyncio.TimeoutError as exc:
                    field = (stream_kind or "control") + "_send_stalls"
                    self.counters.add(field)
                    raise RuntimeError(
                        "relay websocket send stalled") from exc
                if stream_kind == "frame":
                    self.counters.add("frame_sent")
                elif stream_kind == "audio":
                    self.counters.add("audio_sent")
                else:
                    self.counters.add("control_sent")
            finally:
                self._inflight = False
                if self._pending_count() == 0:
                    self._idle.set()

def http_request(url, method="GET", data=None, headers=None, timeout=25):
    """Blocking call. Callers always run this through asyncio.to_thread."""
    request = urllib.request.Request(
        url, data=data, method=method, headers=headers or {}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read(MAX_RESPONSE_BYTES + 1)
            if len(body) > MAX_RESPONSE_BYTES:
                raise ValueError("local response is too large")
            return (
                response.status,
                body,
                response.headers.get("content-type", "application/json"),
            )
    except urllib.error.HTTPError as error:
        body = error.read(MAX_RESPONSE_BYTES + 1)
        if len(body) > MAX_RESPONSE_BYTES:
            raise ValueError("local response is too large") from error
        content_type = "application/json"
        if error.headers is not None:
            content_type = error.headers.get("content-type", content_type)
        return error.code, body, content_type

_CSRF_CACHE = {}
_CSRF_PATTERN = re.compile(
    rb'<meta[^>]+name=[\'"]csrf[\'"][^>]+content=[\'"]([^\'"]+)[\'"]',
    re.IGNORECASE)


def console_csrf(local_base, force=False):
    """Read the current console CSRF token locally.

    The gated relay authenticates Phoenix before forwarding. The relay
    agent then performs the same local console handshake as the browser
    page, so control POST requests carry X Phoenix CSRF without exposing
    the token to the relay or the network.
    """
    if not force and _CSRF_CACHE.get(local_base):
        return _CSRF_CACHE[local_base]
    status, body, _content_type = http_request(
        local_base + "/", "GET", None,
        {"User-Agent": USER_AGENT}, 5)
    match = _CSRF_PATTERN.search(body or b"")
    if status != 200 or not match:
        raise RuntimeError("local console CSRF handshake failed")
    token = match.group(1).decode("ascii")
    _CSRF_CACHE[local_base] = token
    return token


def response_payload(request_id, status, body, content_type):
    main_type = (content_type or "application/json").split(";")[0].strip().lower()
    text_types = (
        "application/json",
        "application/javascript",
        "application/xml",
        "text/html",
        "text/plain",
        "text/xml",
    )
    payload = {"id": request_id, "status": status, "content_type": content_type}
    if main_type in text_types or main_type.startswith("text/"):
        payload["body"] = body.decode(errors="replace")
    else:
        payload["body"] = base64.b64encode(body).decode("ascii")
        payload["body_encoding"] = "base64"
    return payload


async def frame_loop(sender, engine_base, engine_headers, sequence,
                     counters=None, request_timeout=3.0):
    counters = counters or sender.counters
    attempt = 0
    url = engine_base + "/frame?format=jpeg&quality=64&max_width=1024"
    while True:
        started = time.monotonic()
        try:
            status, data, content_type = await asyncio.wait_for(
                asyncio.to_thread(
                    http_request, url, "GET", None, engine_headers,
                    request_timeout),
                timeout=request_timeout + 0.5)
            # Stamp only after capture and encode have completed. The
            # old start stamp made a slow local capture look stale to
            # the relay even when the returned frame was fresh.
            captured_at_ms = int(time.time() * 1000)
            if status != 200 or not data or \
                    "image/jpeg" not in str(content_type).lower():
                counters.add("frame_rejected_local")
                raise ValueError("local frame response was rejected")
        except Exception:
            await asyncio.sleep(backoff_delay(attempt, cap=15))
            attempt += 1
            continue
        attempt = 0
        counters.add("frame_captured")
        await sender.send_json(
            {
                "type": "frame",
                "format": "jpeg",
                "data": base64.b64encode(data).decode("ascii"),
                "captured_at_ms": captured_at_ms,
                "capture_completed_at_ms": captured_at_ms,
                "capture_duration_ms": round(
                    (time.monotonic() - started) * 1000, 3),
                "sequence": next(sequence),
            },
            priority=RelaySender.FRAME,
            stream_kind="frame",
        )
        elapsed = time.monotonic() - started
        await asyncio.sleep(max(0.02, 0.083 - elapsed))


async def audio_loop(sender, engine_base, engine_headers, sequence,
                     counters=None, request_timeout=3.0):
    counters = counters or sender.counters
    attempt = 0
    url = engine_base + "/audio_tokens?seconds=2&require_wake=0"
    while True:
        started = time.monotonic()
        try:
            status, body, _content_type = await asyncio.wait_for(
                asyncio.to_thread(
                    http_request, url, "GET", None, engine_headers,
                    request_timeout),
                timeout=request_timeout + 0.5)
            captured_at_ms = int(time.time() * 1000)
            if status != 200:
                counters.add("audio_rejected_local")
                raise ValueError("local audio response was rejected")
            payload = json.loads(body)
            if not isinstance(payload, dict):
                counters.add("audio_rejected_local")
                raise ValueError("audio payload is invalid")
        except Exception:
            await asyncio.sleep(backoff_delay(attempt, cap=30))
            attempt += 1
            continue
        tokens = payload.get("tokens") or []
        transcript = payload.get("transcript") or {}
        if tokens or transcript.get("partial_text") or \
                transcript.get("final_text"):
            attempt = 0
            counters.add("audio_captured")
            await sender.send_json(
                {
                    "type": "audio_tokens",
                    "tokens": tokens,
                    "count": len(tokens),
                    "transport": payload.get("transport", "pcm_stream"),
                    "microphone": payload.get("microphone"),
                    "browser_microphone": payload.get(
                        "browser_microphone"),
                    "transcript": transcript,
                    "transcript_events":
                        payload.get("transcript_events") or [],
                    "source": payload.get("source"),
                    "acoustic_features_are_speech_tokens": False,
                    "captured_at_ms": captured_at_ms,
                    "capture_completed_at_ms": captured_at_ms,
                    "capture_duration_ms": round(
                        (time.monotonic() - started) * 1000, 3),
                    "sequence": next(sequence),
                },
                priority=RelaySender.AUDIO,
                stream_kind="audio",
            )
            await asyncio.sleep(0.05)
        elif not payload.get("available"):
            await asyncio.sleep(backoff_delay(attempt, cap=30))
            attempt += 1
        else:
            attempt = 0
            await asyncio.sleep(0.25)


async def transcript_loop(sender, engine_base, engine_headers,
                          counters=None, request_timeout=3.0,
                          poll_seconds=0.2, resend_seconds=10.0):
    """Relay queued partial and final transcript events in order.

    The engine queue is persistent and returns only events past its
    acknowledgement cursor. Each event goes as its own control
    priority message, never as a replaceable stream batch, so a newer
    partial can never erase an unsent final. The worker stores the
    event and acknowledges it back, and only then does the agent
    advance the engine cursor. An unacknowledged event is resent
    after a bounded wait and the worker deduplicates by event id.
    """
    counters = counters or sender.counters
    attempt = 0
    sent_at = {}
    url = engine_base + "/transcript_events?limit=50"
    while True:
        try:
            status, body, _content_type = await asyncio.wait_for(
                asyncio.to_thread(
                    http_request, url, "GET", None, engine_headers,
                    request_timeout),
                timeout=request_timeout + 0.5)
            if status != 200:
                counters.add("transcript_rejected_local")
                raise ValueError("local transcript response was rejected")
            payload = json.loads(body)
            events = payload.get("events") if isinstance(payload, dict) \
                else None
            if not isinstance(events, list):
                counters.add("transcript_rejected_local")
                raise ValueError("transcript payload is invalid")
        except asyncio.CancelledError:
            raise
        except Exception:
            await asyncio.sleep(backoff_delay(attempt, cap=15))
            attempt += 1
            continue
        attempt = 0
        now = time.monotonic()
        live_ids = set()
        for event in events:
            if not isinstance(event, dict):
                continue
            event_id = str(event.get("event_id", ""))
            if not event_id or event.get("kind") not in ("partial", "final"):
                continue
            live_ids.add(event_id)
            if event_id in sent_at and \
                    now - sent_at[event_id] < resend_seconds:
                continue
            counters.add("transcript_captured")
            accepted = await sender.send_json(
                {
                    "type": "transcript_event",
                    "event": event,
                    "captured_at_ms": int(time.time() * 1000),
                },
                priority=RelaySender.CONTROL)
            if accepted is not False:
                sent_at[event_id] = now
                counters.add("transcript_sent")
        sent_at = {key: value for key, value in sent_at.items()
                   if key in live_ids}
        await asyncio.sleep(poll_seconds)


async def handle_transcript_ack(message, engine_base, engine_headers,
                                counters=None):
    """Advance the engine cursor after the worker stored an event."""
    sequence = message.get("sequence")
    event_id = message.get("event_id")
    if isinstance(sequence, bool) or not isinstance(sequence, int) \
            or sequence < 0:
        return False
    if not isinstance(event_id, str) or not event_id.strip() \
            or len(event_id) > 120:
        return False
    data = json.dumps({
        "sequence": sequence,
        "event_id": event_id.strip(),
        "relay_sequence": message.get("relay_sequence"),
    }).encode("utf-8")
    headers = dict(engine_headers)
    headers["Content-Type"] = "application/json"
    status, _body, _content_type = await asyncio.wait_for(
        asyncio.to_thread(
            http_request, engine_base + "/transcript_ack", "POST", data,
            headers, 3),
        timeout=3.5)
    if status == 200 and counters is not None:
        counters.add("transcript_acked")
    return status == 200


# Executed relay command records, bounded. A replayed request id
# returns the stored acknowledgement and never executes twice.
# The engine also keeps its own persistent command record for
# action commands, so protection survives an agent restart there.
_EXECUTED_REQUESTS = {}
_EXECUTED_REQUEST_ORDER = []


def _remember_request(request_id, record):
    if request_id not in _EXECUTED_REQUESTS:
        _EXECUTED_REQUEST_ORDER.append(request_id)
        while len(_EXECUTED_REQUEST_ORDER) > 512:
            oldest = _EXECUTED_REQUEST_ORDER.pop(0)
            if oldest != request_id:
                _EXECUTED_REQUESTS.pop(oldest, None)
    _EXECUTED_REQUESTS[request_id] = record


async def handle_request(sender, local_base, message, semaphore):
    request_id = message.get("id")
    claim_id = ""
    fingerprint = ""
    try:
        method = message.get("method")
        path = validate_route(method, message.get("path"))
        body = message.get("body")
        if body is None:
            data = b"{}" if method == "POST" else None
        elif isinstance(body, str):
            data = body.encode("utf-8")
            if method == "POST" and not data:
                data = b"{}"
        else:
            raise ValueError("body must be text")
        if data is not None and len(data) > MAX_REQUEST_BYTES:
            raise ValueError("request body is too large")
        content_type = message.get("content_type") or "application/json"
        main_type = str(content_type).split(";")[0].strip().lower()
        if method == "POST" and main_type != "application/json":
            raise ValueError("content type is not allowed")
        if method == "POST" and isinstance(request_id, str) \
                and request_id:
            claim_id = request_id
            fingerprint = hashlib.sha256(
                (method + "\n" + path + "\n").encode("utf-8")
                + (data or b"")).hexdigest()
            record = _EXECUTED_REQUESTS.get(claim_id)
            if record is not None:
                if record.get("fingerprint") != fingerprint:
                    await sender.send_json(
                        {
                            "id": request_id,
                            "status": 409,
                            "body": json.dumps({
                                "ok": False,
                                "error": "command id was already used "
                                         "for a different command",
                                "duplicate": True}),
                            "content_type": "application/json",
                        },
                        priority=RelaySender.CONTROL)
                    return
                if record.get("response") is None:
                    await sender.send_json(
                        {
                            "id": request_id,
                            "status": 409,
                            "body": json.dumps({
                                "ok": False,
                                "error": "duplicate command is "
                                         "already in progress",
                                "duplicate": True}),
                            "content_type": "application/json",
                        },
                        priority=RelaySender.CONTROL)
                    return
                await sender.send_json(
                    dict(record["response"]),
                    priority=RelaySender.CONTROL)
                return
            _remember_request(claim_id, {
                "fingerprint": fingerprint, "response": None})
        headers = {"Content-Type": "application/json", "User-Agent": USER_AGENT}
        async with semaphore:
            if method == "POST":
                headers["X-Phoenix-CSRF"] = await asyncio.to_thread(
                    console_csrf, local_base)
            status, response_body, response_type = await asyncio.wait_for(
                asyncio.to_thread(
                    http_request, local_base + path, method, data,
                    headers, 10),
                timeout=10.5)
            if method == "POST" and status == 403 and \
                    b"csrf refused" in response_body.lower():
                # Console restarted and rotated its token. The refused
                # request did not execute, so one retry is safe.
                headers["X-Phoenix-CSRF"] = await asyncio.to_thread(
                    console_csrf, local_base, True)
                status, response_body, response_type = await asyncio.wait_for(
                    asyncio.to_thread(
                        http_request, local_base + path, method, data,
                        headers, 10),
                    timeout=10.5)
        payload = response_payload(
            request_id, status, response_body, response_type)
        if claim_id:
            _remember_request(claim_id, {
                "fingerprint": fingerprint, "response": payload})
        await sender.send_json(
            payload, priority=RelaySender.CONTROL)
    except ValueError as error:
        await sender.send_json(
            {
                "id": request_id,
                "status": 400,
                "body": json.dumps({"ok": False, "error": str(error)}),
                "content_type": "application/json",
            }
        )
    except Exception as error:
        payload = {
            "id": request_id,
            "status": 502,
            "body": json.dumps({"ok": False, "error": str(error)}),
            "content_type": "application/json",
        }
        if claim_id:
            # Outcome is uncertain after a transport failure, so
            # the claim stays executed. A replay gets this record
            # instead of running the command a second time.
            _remember_request(claim_id, {
                "fingerprint": fingerprint, "response": payload})
        await sender.send_json(payload)


async def serve_connection(websocket, local_base, engine_base,
                           engine_headers, counters=None):
    counters = counters or RelayCounters()
    sender = RelaySender(websocket, counters=counters)
    await sender.start()
    semaphore = asyncio.Semaphore(8)
    background = {
        asyncio.create_task(frame_loop(
            sender, engine_base, engine_headers, itertools.count(1),
            counters)),
        asyncio.create_task(audio_loop(
            sender, engine_base, engine_headers, itertools.count(1),
            counters)),
        asyncio.create_task(transcript_loop(
            sender, engine_base, engine_headers, counters)),
    }
    if sender.worker_task is not None:
        background.add(sender.worker_task)
    pending = set()
    ack_lock = asyncio.Lock()

    async def ack_in_order(message):
        async with ack_lock:
            await handle_transcript_ack(
                message, engine_base, engine_headers, counters)

    receive_task = asyncio.create_task(websocket.recv())
    try:
        while True:
            watched = background | pending | {receive_task}
            done, _waiting = await asyncio.wait(
                watched, return_when=asyncio.FIRST_COMPLETED
            )
            for task in done:
                if task is receive_task:
                    continue
                if task in background:
                    if task.cancelled():
                        raise RuntimeError("a relay stream task stopped")
                    error = task.exception()
                    if error is not None:
                        raise error
                    raise RuntimeError("a relay stream task stopped")
                if not task.cancelled() and task.exception() is not None:
                    raise task.exception()
            pending = {task for task in pending if not task.done()}
            if receive_task not in done:
                continue
            raw = receive_task.result()
            receive_task = asyncio.create_task(websocket.recv())
            try:
                message = json.loads(raw)
            except (TypeError, ValueError):
                continue
            if not isinstance(message, dict):
                continue
            if message.get("type") == "transcript_ack":
                task = asyncio.create_task(ack_in_order(message))
                pending.add(task)
                continue
            if not message.get("id"):
                continue
            if len(pending) >= MAX_PENDING_REQUESTS:
                await sender.send_json(
                    {
                        "id": message["id"],
                        "status": 503,
                        "body": json.dumps(
                            {"ok": False,
                             "error": "too many pending requests"}
                        ),
                        "content_type": "application/json",
                    },
                    priority=RelaySender.CONTROL)
                continue
            task = asyncio.create_task(
                handle_request(sender, local_base, message, semaphore)
            )
            pending.add(task)
    finally:
        receive_task.cancel()
        for task in background | pending:
            task.cancel()
        await asyncio.gather(
            receive_task, *(background | pending), return_exceptions=True
        )
        await sender.close()


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--relay", required=True)
    parser.add_argument("--token-file", required=True)
    parser.add_argument("--local", default="http://127.0.0.1:8766")
    parser.add_argument("--engine", default="http://127.0.0.1:8765")
    parser.add_argument("--engine-token-file", required=True)
    args = parser.parse_args()

    relay_url = validate_relay_url(args.relay)
    local_base = validate_loopback_base(args.local, "local")
    engine_base = validate_loopback_base(args.engine, "engine")
    gate = Path(args.token_file).read_text(encoding="utf-8-sig").strip()
    engine_token = Path(args.engine_token_file).read_text(
        encoding="utf-8-sig"
    ).strip()
    if not gate or not engine_token:
        raise ValueError("token files must not be empty")
    headers = {"Authorization": "Bearer " + gate, "User-Agent": USER_AGENT}
    engine_headers = {
        "Authorization": "Bearer " + engine_token,
        "User-Agent": USER_AGENT,
    }

    import websockets

    attempt = 0
    counters = RelayCounters()
    while True:
        connected_at = None
        try:
            async with websockets.connect(
                relay_url,
                additional_headers=headers,
                ping_interval=10,
                ping_timeout=20,
                max_size=MAX_RESPONSE_BYTES,
            ) as websocket:
                connected_at = time.monotonic()
                await serve_connection(
                    websocket, local_base, engine_base, engine_headers,
                    counters)
        except asyncio.CancelledError:
            raise
        except Exception:
            counters.add("reconnects")
        if connected_at is not None and time.monotonic() - connected_at >= 30:
            attempt = 0
        await asyncio.sleep(backoff_delay(attempt, cap=60))
        attempt += 1


if __name__ == "__main__":
    asyncio.run(main())

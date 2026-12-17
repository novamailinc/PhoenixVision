#!/usr/bin/env python3
"""Visible Playwright browser control for Phoenix Vision.

Phoenix remains the agent and model. This module only gives Phoenix a real
browser with visible mouse movement, keyboard input, page elements, tabs,
screenshots, downloads, uploads, and verification.

Safety policy in this module is fail closed. Navigation and document
requests may use http, https, or about blank only. Local and private hosts
need an explicit approved local network flag for the call or for the
controller. That flag never allows file, chrome, data, javascript, or other
schemes. Uploads need explicit approval and a bounded filesystem root.
Downloads are cancelled unless a download directory was configured when the
controller was created.
"""

from __future__ import annotations

import base64
import inspect
import ipaddress
import json
import math
import os
import re
import socket
import threading
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import parse_qsl, urlencode, urlparse, urlunsplit


MAX_URL_CHARS = 8192
MAX_PAYLOAD_CHARS = 1000000
MAX_TEXT_CHARS = 100000
MAX_SCRIPT_CHARS = 50000
MAX_SELECTOR_CHARS = 2000
MAX_EVENTS = 200
MAX_EVENT_CHARS = 500
MAX_SCREENSHOT_BYTES = 25 * 1024 * 1024
MAX_EVALUATE_RESULT_CHARS = 100000
DEFAULT_QUEUE_SIZE = 32
DEFAULT_MAX_TABS = 20
DEFAULT_MAX_UPLOAD_FILES = 10
DEFAULT_MAX_UPLOAD_BYTES = 50 * 1024 * 1024
DEFAULT_MAX_DOWNLOAD_BYTES = 50 * 1024 * 1024
DEFAULT_MAX_DOWNLOADS = 20

_LOCAL_SUFFIXES = (
    ".localhost",
    ".local",
    ".internal",
    ".home",
    ".lan",
    ".intranet",
    ".corp",
    ".home.arpa",
    ".localdomain",
)
_SENSITIVE_KEY_RE = re.compile(
    r"(password|passwd|pwd|secret|token|api[ _]?key|authorization|cookie|"
    r"session|otp|one[ _]?time|credit|card|cvv|cvc|ssn|private[ _]?key)",
    re.IGNORECASE,
)
_SENSITIVE_NAME_RE = re.compile(
    r"(password|passwd|pwd|secret|token|api[ _]?key|otp|one[ _]?time|"
    r"credit|card|cvv|cvc|ssn|auth)",
    re.IGNORECASE,
)
_KEY_VALUE_RE = re.compile(
    r"\b(password|passwd|pwd|secret|token|api[ _]?key|authorization|cookie|"
    r"session|otp|code)\b(\s*[:=]\s*)[^\s,;]+",
    re.IGNORECASE,
)
_BEARER_RE = re.compile(r"\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=]+", re.IGNORECASE)
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b")
_URL_IN_TEXT_RE = re.compile(
    r"\b(?:https?|wss?|file|chrome|data|javascript|blob):[^\s'\"<>]+",
    re.IGNORECASE,
)
_NUMERIC_HOST_RE = re.compile(
    r"^(?:0x[0-9a-f]+|\d+)(?:\.(?:0x[0-9a-f]+|\d+))*$", re.IGNORECASE
)
_HOST_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$", re.IGNORECASE)
_CHANNEL_RE = re.compile(r"^[A-Za-z0-9_-]{0,32}$")
_KEY_RE = re.compile(r"^[A-Za-z0-9_+.\- ]{1,100}$")
_ROLE_RE = re.compile(r"^[A-Za-z]{1,40}$")
_SENSITIVE_FILE_RE = re.compile(
    r"(password|passwd|secret|token|credential|private[ _]?key)",
    re.IGNORECASE,
)


def _is_sensitive_key(key: Any) -> bool:
    text = str(key).strip().lower()
    if text in ("code", "value", "password", "secret", "token"):
        return True
    return bool(_SENSITIVE_KEY_RE.search(text))


def _redact_url(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    if text == "about:blank":
        return text
    try:
        parsed = urlparse(text)
    except Exception:
        return "[redacted url]"
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https", "ws", "wss"):
        return scheme + ":[redacted]" if scheme else "[redacted url]"
    host = parsed.hostname or ""
    try:
        port = parsed.port
    except Exception:
        port = None
    if ":" in host and not host.startswith("["):
        netloc = "[" + host + "]"
    else:
        netloc = host
    if port:
        netloc += ":" + str(port)
    segments = []
    for segment in parsed.path.split("/"):
        if (
            len(segment) >= 32
            and re.fullmatch(r"[A-Za-z0-9_-]+", segment)
            and any(ch.isdigit() for ch in segment)
            and any(ch.isalpha() for ch in segment)
        ):
            segments.append("[redacted]")
        else:
            segments.append(segment)
    path = "/".join(segments)
    query_items = []
    for key, value in parse_qsl(parsed.query, keep_blank_values=True):
        if _is_sensitive_key(key) or len(value) > 80:
            value = "[redacted]"
        query_items.append((key, value))
    fragment = parsed.fragment
    if fragment and (
        len(fragment) > 80
        or _SENSITIVE_KEY_RE.search(fragment)
        or not re.fullmatch(r"[A-Za-z0-9._~-]+", fragment)
    ):
        fragment = "[redacted]"
    return urlunsplit((scheme, netloc, path, urlencode(query_items), fragment))


def _redact_text(raw: Any, secrets: Sequence[str] = (), limit: int = 10000) -> str:
    text = str(raw or "")[: max(limit * 2, limit)]
    for secret in sorted({str(item) for item in secrets if len(str(item)) >= 3},
                         key=len, reverse=True):
        text = text.replace(secret, "[redacted]")
    text = _URL_IN_TEXT_RE.sub(lambda match: _redact_url(match.group(0)), text)
    text = _BEARER_RE.sub(r"\1 [redacted]", text)
    text = _KEY_VALUE_RE.sub(lambda match: match.group(1) + "=[redacted]", text)
    text = _JWT_RE.sub("[redacted]", text)
    return text[:limit]


def _scrub_result(value: Any, secrets: Sequence[str], depth: int = 0) -> Any:
    if depth > 12:
        return "[redacted]"
    if value is None or isinstance(value, (bool, int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return value
    if isinstance(value, str):
        return _redact_text(value, secrets, limit=10000)
    if isinstance(value, dict):
        scrubbed: Dict[str, Any] = {}
        for key, item in list(value.items())[:500]:
            clean_key = str(key)[:200]
            if _is_sensitive_key(clean_key):
                scrubbed[clean_key] = "[redacted]"
            else:
                scrubbed[clean_key] = _scrub_result(item, secrets, depth + 1)
        return scrubbed
    if isinstance(value, (list, tuple)):
        return [_scrub_result(item, secrets, depth + 1) for item in list(value)[:1000]]
    return _redact_text(str(value), secrets, limit=1000)


def validate_browser_url(
    raw: Any,
    approved_local_network: bool = False,
    resolver: Optional[Callable[[str], Iterable[Any]]] = None,
) -> str:
    """Return a normalized URL or raise when policy blocks it.

    The approved local flag only relaxes host locality. It never allows a
    blocked scheme, embedded credentials, or a malformed host.
    """
    if not isinstance(raw, str):
        raise ValueError("url must be text")
    url = raw.strip()
    if url == "about:blank":
        return url
    if not url or len(url) > MAX_URL_CHARS:
        raise ValueError("url length is outside the allowed bound")
    if "\\" in url or any(ord(ch) <= 32 or ord(ch) == 127 for ch in url):
        raise ValueError("url contains a blocked character")
    if url.startswith("//"):
        url = "https:" + url
    elif "://" not in url:
        if re.match(r"^(?:\[[0-9A-Fa-f:]+\]|[A-Za-z0-9.-]+):\d+(?:[/?#]|$)", url):
            url = "https://" + url
        elif re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", url):
            raise PermissionError("url scheme is blocked")
        else:
            url = "https://" + url
    try:
        parsed = urlparse(url)
    except Exception as exc:
        raise ValueError("url could not be parsed") from exc
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise PermissionError("url scheme is blocked")
    if parsed.username or parsed.password:
        raise PermissionError("url credentials are blocked")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host or "%" in host or "_" in host or len(host) > 253:
        raise ValueError("url host is invalid")
    try:
        port = parsed.port
    except Exception as exc:
        raise ValueError("url port is invalid") from exc
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("url port is outside the allowed bound")

    ip = None
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        mapped = getattr(ip, "ipv4_mapped", None)
        effective = mapped if mapped is not None else ip
        if not effective.is_global and not approved_local_network:
            raise PermissionError("local or private network host is blocked")
        netloc_host = "[" + host + "]" if ":" in host else host
    else:
        if _NUMERIC_HOST_RE.match(host):
            raise PermissionError("noncanonical numeric host is blocked")
        labels = host.split(".")
        if any(not label or len(label) > 63 for label in labels):
            raise ValueError("url host is invalid")
        local_host = (
            host == "localhost"
            or len(labels) == 1
            or host.endswith(_LOCAL_SUFFIXES)
        )
        if local_host and not approved_local_network:
            raise PermissionError("local or private network host is blocked")
        try:
            idna_host = host.encode("idna").decode("ascii").lower()
        except Exception as exc:
            raise ValueError("url host is invalid") from exc
        if any(not _HOST_LABEL_RE.match(label) for label in idna_host.split(".")):
            raise ValueError("url host is invalid")
        if resolver is not None and not approved_local_network:
            try:
                resolved = list(resolver(idna_host))
            except Exception as exc:
                raise PermissionError("url host resolution failed closed") from exc
            if not resolved:
                raise PermissionError("url host resolution failed closed")
            for item in resolved:
                try:
                    resolved_ip = ipaddress.ip_address(str(item).split("%")[0])
                except Exception as exc:
                    raise PermissionError(
                        "url host resolution failed closed"
                    ) from exc
                mapped = getattr(resolved_ip, "ipv4_mapped", None)
                effective = mapped if mapped is not None else resolved_ip
                if not effective.is_global:
                    raise PermissionError(
                        "local or private network host is blocked"
                    )
        netloc_host = idna_host
    netloc = netloc_host + ((":" + str(port)) if port else "")
    return urlunsplit(
        (scheme, netloc, parsed.path, parsed.query, parsed.fragment)
    )


def _path_within(path: Path, root: Path) -> bool:
    try:
        return os.path.commonpath([str(path), str(root)]) == str(root)
    except Exception:
        return False


def _check_bounded_int(value: Any, name: str, low: int, high: int) -> int:
    if isinstance(value, bool):
        raise ValueError(name + " must be a whole number")
    if isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            raise ValueError(name + " must be a whole number")
        value = int(value)
    if not isinstance(value, int):
        raise ValueError(name + " must be a whole number")
    if value < low or value > high:
        raise ValueError(name + " is outside the allowed bound")
    return value


def _check_bounded_float(value: Any, name: str, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(name + " must be a number")
    number = float(value)
    if not math.isfinite(number) or number < low or number > high:
        raise ValueError(name + " is outside the allowed bound")
    return number


class _WorkItem:
    __slots__ = ("action", "payload", "done", "box", "cancelled", "running")

    def __init__(self, action: str, payload: Dict[str, Any]) -> None:
        self.action = action
        self.payload = payload
        self.done = threading.Event()
        self.box: Dict[str, Any] = {}
        self.cancelled = False
        self.running = False


class _BoundedWorkQueue:
    """Bounded FIFO queue with cancellation of work that has not started."""

    def __init__(self, maxsize: int) -> None:
        self.maxsize = maxsize
        self._items: deque = deque()
        self._condition = threading.Condition()

    def qsize(self) -> int:
        with self._condition:
            return len(self._items)

    def has_close(self) -> bool:
        with self._condition:
            return any(item.action == "close" for item in self._items)

    def put(self, item: _WorkItem, priority: bool = False) -> None:
        with self._condition:
            if not priority and len(self._items) >= self.maxsize:
                raise RuntimeError("browser queue is full")
            if priority:
                self._items.appendleft(item)
            else:
                self._items.append(item)
            self._condition.notify()

    def get(self, timeout: float) -> Optional[_WorkItem]:
        deadline = time.monotonic() + timeout
        with self._condition:
            while not self._items:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._condition.wait(remaining)
            item = self._items.popleft()
            item.running = True
            return item

    def cancel(self, item: _WorkItem) -> bool:
        with self._condition:
            if item in self._items:
                self._items.remove(item)
                item.cancelled = True
                item.box["error"] = "browser action was cancelled before it started"
                item.done.set()
                return True
            item.cancelled = True
            return False

    def cancel_pending(
        self, reason: str = "browser action was cancelled", include_close: bool = False
    ) -> int:
        cancelled = 0
        with self._condition:
            kept: deque = deque()
            for item in self._items:
                if item.action == "close" and not include_close:
                    kept.append(item)
                    continue
                item.cancelled = True
                item.box["error"] = reason
                item.done.set()
                cancelled += 1
            self._items = kept
            self._condition.notify_all()
        return cancelled


class BrowserController:
    """Run Playwright on one dedicated thread.

    Playwright objects stay on that thread. The bridge sends work through a
    bounded queue and waits for a result, which keeps the HTTP server
    responsive and avoids cross thread browser object use. Work that has not
    started can be cancelled by timeout, by cancel_pending, or by close. A
    synchronous Playwright call that has already started cannot be safely
    interrupted from another thread, so its caller can time out while the
    worker later finishes or fails that one call and then drains the queue.
    """

    def __init__(
        self,
        profile_dir: Optional[Path] = None,
        headless: bool = False,
        channel: str = "",
        playwright_factory: Optional[Callable[[], Any]] = None,
        *,
        approved_local_network: bool = False,
        resolve_hostnames: Optional[bool] = None,
        hostname_resolver: Optional[Callable[[str], Iterable[Any]]] = None,
        upload_roots: Optional[Sequence[Any]] = None,
        download_dir: Optional[Any] = None,
        queue_size: int = DEFAULT_QUEUE_SIZE,
        max_tabs: int = DEFAULT_MAX_TABS,
        max_upload_files: int = DEFAULT_MAX_UPLOAD_FILES,
        max_upload_bytes: int = DEFAULT_MAX_UPLOAD_BYTES,
        max_download_bytes: int = DEFAULT_MAX_DOWNLOAD_BYTES,
        max_downloads: int = DEFAULT_MAX_DOWNLOADS,
    ) -> None:
        if not isinstance(headless, bool):
            raise ValueError("headless must be a boolean")
        if not isinstance(channel, str) or not _CHANNEL_RE.match(channel):
            raise ValueError("browser channel is invalid")
        if not isinstance(approved_local_network, bool):
            raise ValueError("approved local network flag must be a boolean")
        if resolve_hostnames is not None and not isinstance(resolve_hostnames, bool):
            raise ValueError("resolve hostnames flag must be a boolean")
        self.profile_dir = Path(profile_dir) if profile_dir is not None else None
        self.headless = headless
        self.channel = channel
        self.playwright_factory = playwright_factory
        self.approved_local_network = approved_local_network
        # Real browser launches resolve hostnames and fail closed when a
        # public name resolves to a nonpublic address. Injected factories
        # are test doubles with no network, so they opt in explicitly.
        self.resolve_hostnames = (
            playwright_factory is None
            if resolve_hostnames is None
            else resolve_hostnames
        )
        self.hostname_resolver = hostname_resolver
        self.upload_roots = tuple(Path(item) for item in (upload_roots or ()))
        self.download_dir = Path(download_dir) if download_dir is not None else None
        if self.download_dir is not None:
            resolved_download = self.download_dir.expanduser().resolve()
            if str(resolved_download) == resolved_download.anchor or (
                resolved_download == Path.home().resolve()
            ):
                raise ValueError("download directory scope is too broad")
            self.download_dir = resolved_download
        self.queue_size = _check_bounded_int(queue_size, "queue size", 1, 128)
        self.max_tabs = _check_bounded_int(max_tabs, "max tabs", 1, 50)
        self.max_upload_files = _check_bounded_int(
            max_upload_files, "max upload files", 1, 50
        )
        self.max_upload_bytes = _check_bounded_int(
            max_upload_bytes, "max upload bytes", 1024, 500 * 1024 * 1024
        )
        self.max_download_bytes = _check_bounded_int(
            max_download_bytes, "max download bytes", 1024, 500 * 1024 * 1024
        )
        self.max_downloads = _check_bounded_int(
            max_downloads, "max downloads", 1, 200
        )
        self._queue = _BoundedWorkQueue(self.queue_size)
        self._thread: Optional[threading.Thread] = None
        self._started = threading.Event()
        self._start_error = ""
        self._closed = False
        self._closing = False
        self._state_lock = threading.RLock()
        self._events_lock = threading.Lock()
        self._policy_lock = threading.Lock()
        self._dns_cache: Dict[str, Tuple[float, Tuple[str, ...]]] = {}
        self._attached_page_ids = set()
        self._session_approved_local = False
        self._active_approved_local = False
        self._blocked_navigation_count = 0
        self._download_count = 0
        self._popup_blocked_count = 0
        self.last_action = ""
        self.action_count = 0
        self.events: List[Dict[str, Any]] = []

    def _validate_call(
        self, action: Any, payload: Optional[Dict[str, Any]], timeout: float
    ) -> Tuple[str, Dict[str, Any], float]:
        if not isinstance(action, str):
            raise ValueError("browser action must be text")
        clean_action = action.strip().lower()
        if clean_action not in set(browser_action_names()):
            raise ValueError("unknown browser action: " + clean_action[:80])
        if payload is None:
            clean_payload: Dict[str, Any] = {}
        elif isinstance(payload, dict):
            clean_payload = self._copy_payload(payload)
        else:
            raise ValueError("browser payload must be an object")
        try:
            encoded = json.dumps(clean_payload, default=str)
        except Exception as exc:
            raise ValueError("browser payload could not be encoded") from exc
        if len(encoded) > MAX_PAYLOAD_CHARS:
            raise ValueError("browser payload is outside the allowed bound")
        clean_timeout = _check_bounded_float(timeout, "browser timeout", 0.01, 300)
        return clean_action, clean_payload, clean_timeout

    def _copy_payload(self, value: Any, depth: int = 0) -> Any:
        if depth > 20:
            raise ValueError("browser payload is outside the allowed bound")
        if value is None or isinstance(value, (bool, int, float, str, Path)):
            return value
        if isinstance(value, dict):
            if len(value) > 500:
                raise ValueError("browser payload is outside the allowed bound")
            copied: Dict[str, Any] = {}
            for key, item in value.items():
                if not isinstance(key, str) or len(key) > 200:
                    raise ValueError("browser payload keys must be short text")
                copied[key] = self._copy_payload(item, depth + 1)
            return copied
        if isinstance(value, (list, tuple)):
            if len(value) > 1000:
                raise ValueError("browser payload is outside the allowed bound")
            return [self._copy_payload(item, depth + 1) for item in value]
        raise ValueError("browser payload contains an unsupported value")

    def _is_running(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    def start(self) -> Dict[str, Any]:
        with self._state_lock:
            if self._is_running():
                if self._closing:
                    raise RuntimeError("browser is closing")
                thread = self._thread
                queue = self._queue
            else:
                self._closed = False
                self._closing = False
                self._start_error = ""
                self._started.clear()
                self._queue = _BoundedWorkQueue(self.queue_size)
                queue = self._queue
                self._session_approved_local = False
                self._active_approved_local = False
                self._attached_page_ids = set()
                thread = threading.Thread(
                    target=self._run,
                    args=(queue,),
                    name="phoenixbrowser",
                    daemon=True,
                )
                self._thread = thread
                thread.start()
        if thread is not None and thread is not threading.current_thread():
            if not self._started.wait(30):
                with self._state_lock:
                    self._closing = True
                queue.cancel_pending("browser start timed out")
                if not queue.has_close():
                    queue.put(_WorkItem("close", {}), priority=True)
                raise TimeoutError("Playwright browser did not start in time")
            if self._start_error:
                thread.join(timeout=2)
                with self._state_lock:
                    if not thread.is_alive() and self._thread is thread:
                        self._thread = None
                        self._closing = False
                raise RuntimeError(self._start_error)
        return self.call("status")

    def close(self, timeout: float = 15) -> Dict[str, Any]:
        clean_timeout = _check_bounded_float(timeout, "browser close timeout", 0.01, 120)
        with self._state_lock:
            thread = self._thread
            if thread is None or not thread.is_alive():
                self._thread = None
                self._closing = False
                self._closed = True
                return {"ok": True, "running": False}
            if thread is threading.current_thread():
                raise RuntimeError("browser worker cannot close itself")
            self._closing = True
            queue = self._queue
        queue.cancel_pending("browser action was cancelled by close")
        item: Optional[_WorkItem] = None
        if not queue.has_close():
            item = _WorkItem("close", {})
            queue.put(item, priority=True)
        deadline = time.monotonic() + clean_timeout
        while time.monotonic() < deadline:
            if item is not None and item.done.wait(0.05):
                break
            if not thread.is_alive():
                break
        thread.join(timeout=max(0.0, deadline - time.monotonic()))
        if thread.is_alive():
            raise TimeoutError(
                "browser close timed out and the worker is still running"
            )
        with self._state_lock:
            if self._thread is thread:
                self._thread = None
            self._closing = False
            self._closed = True
        if item is not None and "result" in item.box:
            return item.box["result"]
        return {"ok": True, "running": False}

    def cancel_pending(self) -> Dict[str, Any]:
        return {"ok": True, "cancelled": self._queue.cancel_pending()}

    def call(
        self,
        action: str,
        payload: Optional[Dict[str, Any]] = None,
        timeout: float = 60,
    ) -> Dict[str, Any]:
        clean_action, clean_payload, clean_timeout = self._validate_call(
            action, payload, timeout
        )
        if clean_action == "close":
            return self.close(timeout=min(clean_timeout, 120))
        if clean_action in ("navigate", "new_tab"):
            raw_url = self._payload_text(
                clean_payload, "url", "", MAX_URL_CHARS
            ).strip()
            if raw_url or clean_action == "navigate":
                self._validate_url(
                    raw_url,
                    approved_local_network=self._payload_approved_local(
                        clean_payload
                    ),
                )
        with self._state_lock:
            running = self._is_running()
            closing = self._closing
            thread = self._thread
        if closing:
            raise RuntimeError("browser is closing")
        if not running:
            if clean_action == "status":
                return {
                    "ok": True,
                    "running": False,
                    "action_count": self.action_count,
                    "queue_depth": self._queue.qsize(),
                    "queue_size": self.queue_size,
                }
            self.start()
            with self._state_lock:
                thread = self._thread
                queue = self._queue
        else:
            queue = self._queue
        if thread is threading.current_thread():
            raise RuntimeError("browser worker cannot call itself")
        item = _WorkItem(clean_action, clean_payload)
        queue.put(item)
        if not item.done.wait(clean_timeout):
            cancelled = queue.cancel(item)
            if cancelled:
                raise TimeoutError(
                    "browser action timed out and was cancelled before it started: "
                    + clean_action
                )
            raise TimeoutError(
                "browser action timed out while it was running: " + clean_action
            )
        if "error" in item.box:
            message = str(item.box["error"])
            error_type = item.box.get("error_type")
            if error_type == "PermissionError":
                raise PermissionError(message)
            if error_type == "ValueError":
                raise ValueError(message)
            if error_type == "TimeoutError":
                raise TimeoutError(message)
            raise RuntimeError(message)
        return item.box.get("result", {"ok": True})

    def _resolve_hostname(self, host: str) -> Tuple[str, ...]:
        now = time.monotonic()
        with self._policy_lock:
            cached = self._dns_cache.get(host)
            if cached and cached[0] > now:
                return cached[1]
        if self.hostname_resolver is not None:
            resolved = tuple(str(item).split("%")[0] for item in self.hostname_resolver(host))
        else:
            infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
            resolved = tuple(sorted({str(info[4][0]).split("%")[0] for info in infos}))
        with self._policy_lock:
            if len(self._dns_cache) >= 512:
                self._dns_cache = {
                    key: value
                    for key, value in self._dns_cache.items()
                    if value[0] > now
                }
                if len(self._dns_cache) >= 512:
                    self._dns_cache.clear()
            self._dns_cache[host] = (now + 60, resolved)
        return resolved

    def _validate_url(self, raw: Any, approved_local_network: bool = False) -> str:
        approved = bool(
            approved_local_network
            or self.approved_local_network
            or self._session_approved_local
            or self._active_approved_local
        )
        resolver = self._resolve_hostname if self.resolve_hostnames else None
        return validate_browser_url(
            raw, approved_local_network=approved, resolver=resolver
        )

    def _payload_approved_local(self, payload: Dict[str, Any]) -> bool:
        value = payload.get("approved_local_network", False)
        if not isinstance(value, bool):
            raise ValueError("approved local network flag must be a boolean")
        return value

    def _run(self, queue: _BoundedWorkQueue) -> None:
        playwright = None
        browser = None
        context = None
        page = None
        try:
            if self.playwright_factory is not None:
                playwright = self.playwright_factory()
            else:
                try:
                    from playwright.sync_api import sync_playwright
                except Exception as exc:
                    raise RuntimeError(
                        "Playwright is not installed on this PC. Run the installer with the browser option."
                    ) from exc
                playwright = sync_playwright().start()
            browser_type = playwright.chromium
            launch_options: Dict[str, Any] = {
                "headless": self.headless,
                "args": [
                    "--start-maximized",
                    "--no-first-run",
                    "--disable-extensions",
                ],
            }
            context_options: Dict[str, Any] = {
                "accept_downloads": self.download_dir is not None,
                "service_workers": "block",
                "ignore_https_errors": False,
                "bypass_csp": False,
            }
            if self.download_dir is not None:
                self.download_dir.mkdir(parents=True, exist_ok=True)
            channels = [self.channel] if self.channel else ["msedge", "chrome", ""]
            last_error: Optional[Exception] = None
            for channel in channels:
                browser = None
                context = None
                try:
                    options = dict(launch_options)
                    if channel:
                        options["channel"] = channel
                    if self.profile_dir is not None:
                        self.profile_dir.mkdir(parents=True, exist_ok=True)
                        context = browser_type.launch_persistent_context(
                            str(self.profile_dir), **options, **context_options
                        )
                    else:
                        browser = browser_type.launch(**options)
                        try:
                            context = browser.new_context(**context_options)
                        except TypeError:
                            # Older test doubles accept no context options.
                            # Real Playwright accepts every option above.
                            context = browser.new_context()
                    break
                except Exception as exc:
                    last_error = exc
                    try:
                        if context is not None:
                            context.close()
                    except Exception:
                        pass
                    try:
                        if browser is not None and hasattr(browser, "close"):
                            browser.close()
                    except Exception:
                        pass
                    context = None
                    browser = None
            if context is None:
                raise RuntimeError(
                    "could not launch Edge, Chrome, or Chromium: %s"
                    % _redact_text(str(last_error), limit=500)
                )
            self._install_context_guards(context)
            pages = list(getattr(context, "pages", []) or [])
            for tab in pages:
                self._attach_page_events(tab, context)
            page = pages[0] if pages else context.new_page()
            if not pages:
                self._attach_page_events(page, context)
            try:
                page = self._enforce_tab_policy(context, page)
            except PermissionError:
                # A restored blocked tab was blanked. Startup can continue
                # on that same tab instead of failing the whole browser.
                pass
            if hasattr(page, "set_default_timeout"):
                page.set_default_timeout(15000)
            self._started.set()
            while True:
                item = queue.get(timeout=0.25)
                if item is None:
                    if self._closing and not queue.has_close():
                        break
                    continue
                if item.cancelled:
                    item.done.set()
                    continue
                try:
                    result, page = self._dispatch_checked(
                        item.action, item.payload, context, page
                    )
                    item.box["result"] = result
                    self.last_action = item.action
                    self.action_count += 1
                    item.done.set()
                    if item.action == "close":
                        break
                except Exception as exc:
                    item.box["error"] = self._safe_error(exc, item.payload)
                    item.box["error_type"] = exc.__class__.__name__
                    item.done.set()
                    if item.action == "close":
                        break
        except Exception as exc:
            self._start_error = self._safe_error(exc, {})
            self._started.set()
        finally:
            queue.cancel_pending(
                self._start_error or "browser stopped", include_close=True
            )
            try:
                if context is not None:
                    context.close()
            except Exception:
                pass
            try:
                if browser is not None and hasattr(browser, "close"):
                    browser.close()
            except Exception:
                pass
            try:
                if playwright is not None and hasattr(playwright, "stop"):
                    playwright.stop()
            except Exception:
                pass
            self._started.set()

    def _safe_error(self, exc: Exception, payload: Dict[str, Any]) -> str:
        secrets = []
        for key in ("value", "text", "script", "selector", "label", "placeholder"):
            value = payload.get(key)
            if isinstance(value, str) and value:
                secrets.append(value)
        files = payload.get("files")
        if isinstance(files, list):
            secrets.extend(str(item) for item in files)
        return _redact_text(str(exc), secrets, limit=1000) or exc.__class__.__name__

    def _record_event(self, kind: str, detail: str) -> None:
        clean = _redact_text(detail, limit=MAX_EVENT_CHARS)
        with self._events_lock:
            self.events.append(
                {"kind": str(kind)[:80], "detail": clean, "time": time.time()}
            )
            self.events = self.events[-MAX_EVENTS:]

    def _install_context_guards(self, context: Any) -> None:
        if hasattr(context, "route"):
            context.route(
                "**/*",
                lambda route, request=None: self._route_guard(route, request),
            )
        if hasattr(context, "route_web_socket"):
            context.route_web_socket(
                "**/*",
                lambda websocket: self._websocket_guard(websocket),
            )
        if hasattr(context, "on"):
            context.on("page", lambda popup: self._on_popup(context, popup))

    def _route_guard(self, route: Any, request: Any = None) -> None:
        req = request if request is not None else getattr(route, "request", None)
        url = str(getattr(req, "url", "") or "")
        resource = str(getattr(req, "resource_type", "") or "")
        navigation = False
        checker = getattr(req, "is_navigation_request", None)
        if callable(checker):
            try:
                navigation = bool(checker())
            except Exception:
                navigation = resource == "document"
        else:
            navigation = resource == "document"
        allowed = False
        try:
            if url == "about:blank":
                allowed = True
            else:
                scheme = urlparse(url).scheme.lower()
                if scheme in ("data", "blob") and not navigation:
                    # Page generated subresources such as images and fonts
                    # stay usable. Document navigation to these schemes is
                    # blocked below by the strict URL policy.
                    allowed = True
                elif scheme in ("ws", "wss"):
                    mapped = ("https" if scheme == "wss" else "http") + url[len(scheme):]
                    self._validate_url(mapped)
                    allowed = True
                else:
                    self._validate_url(url)
                    allowed = True
        except Exception:
            allowed = False
        if allowed:
            continuer = getattr(route, "continue_", None)
            if callable(continuer):
                continuer()
            return
        if navigation:
            with self._policy_lock:
                self._blocked_navigation_count += 1
        self._record_event(
            "route_blocked", (resource or "request") + " " + _redact_url(url)
        )
        aborter = getattr(route, "abort", None)
        if callable(aborter):
            try:
                aborter("blockedbyclient")
            except TypeError:
                aborter()

    def _websocket_guard(self, websocket: Any) -> None:
        url = str(getattr(websocket, "url", "") or "")
        try:
            scheme = urlparse(url).scheme.lower()
            if scheme not in ("ws", "wss"):
                raise PermissionError("websocket scheme is blocked")
            mapped = ("https" if scheme == "wss" else "http") + url[len(scheme):]
            self._validate_url(mapped)
        except Exception:
            self._record_event("websocket_blocked", _redact_url(url))
            closer = getattr(websocket, "close", None)
            if callable(closer):
                try:
                    closer(code=1008, reason="blocked by policy")
                except TypeError:
                    closer()
            return
        connector = getattr(websocket, "connect_to_server", None)
        if callable(connector):
            connector()

    def _on_popup(self, context: Any, popup: Any) -> None:
        self._attach_page_events(popup, context)
        pages = list(getattr(context, "pages", []) or [])
        blocked = False
        if len(pages) > self.max_tabs:
            blocked = True
        else:
            url = str(getattr(popup, "url", "") or "")
            if url and url != "about:blank":
                try:
                    self._validate_url(url)
                except Exception:
                    blocked = True
        if blocked:
            with self._policy_lock:
                self._popup_blocked_count += 1
            self._record_event(
                "popup_blocked", _redact_url(str(getattr(popup, "url", "") or ""))
            )
            try:
                popup.close()
            except Exception:
                pass
            self._attached_page_ids.discard(id(popup))
            return
        self._record_event(
            "popup_opened", _redact_url(str(getattr(popup, "url", "") or ""))
        )

    def _safe_download_name(self, raw: Any) -> str:
        name = Path(str(raw or "download")).name
        name = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._")
        if not name:
            name = "download"
        return name[:120]

    def _on_download(self, download: Any) -> None:
        with self._policy_lock:
            self._download_count += 1
            count = self._download_count
        filename = self._safe_download_name(
            getattr(download, "suggested_filename", "download")
        )
        url = str(getattr(download, "url", "") or "")
        cancel = getattr(download, "cancel", None)

        def cancel_download() -> None:
            if callable(cancel):
                try:
                    cancel()
                except Exception:
                    pass

        if count > self.max_downloads or self.download_dir is None:
            cancel_download()
            self._record_event("download_blocked", filename)
            return
        try:
            scheme = urlparse(url).scheme.lower()
            if scheme in ("http", "https"):
                self._validate_url(url)
            elif scheme not in ("blob", "data"):
                raise PermissionError("download scheme is blocked")
            self.download_dir.mkdir(parents=True, exist_ok=True)
            stem = Path(filename).stem[:80] or "download"
            suffix = Path(filename).suffix[:20]
            target = self.download_dir / (
                "%s_%d_%d_%s%s"
                % (stem, int(time.time()), count, uuid.uuid4().hex, suffix)
            )
            if target.exists() or target.is_symlink():
                raise PermissionError("download target already exists")
            if not _path_within(target.resolve(), self.download_dir):
                raise PermissionError("download path escaped its directory")
            download.save_as(str(target))
            size = target.stat().st_size
            if size > self.max_download_bytes:
                target.unlink()
                self._record_event("download_blocked", filename + " too large")
                return
            self._record_event(
                "download_saved", "%s %d bytes" % (filename, size)
            )
        except Exception as exc:
            cancel_download()
            self._record_event(
                "download_failed", filename + " " + _redact_text(str(exc), limit=200)
            )

    def _attach_page_events(self, page: Any, context: Any = None) -> None:
        if id(page) in self._attached_page_ids:
            return
        self._attached_page_ids.add(id(page))
        if not hasattr(page, "on"):
            return
        try:
            page.on(
                "console",
                lambda message: self._record_event(
                    "console",
                    str(getattr(message, "type", "log") or "log")[:40],
                ),
            )
            page.on(
                "pageerror",
                lambda error: self._record_event(
                    "pageerror", error.__class__.__name__
                ),
            )
            page.on(
                "requestfailed",
                lambda request: self._record_event(
                    "requestfailed", str(getattr(request, "url", request))
                ),
            )
            page.on("download", lambda download: self._on_download(download))
            page.on("dialog", lambda dialog: self._on_dialog(dialog))
            page.on(
                "close",
                lambda closed_page=page: self._attached_page_ids.discard(
                    id(closed_page)
                ),
            )
            if context is not None and not hasattr(context, "on"):
                page.on("popup", lambda popup: self._on_popup(context, popup))
        except Exception:
            pass

    def _on_dialog(self, dialog: Any) -> None:
        kind = str(getattr(dialog, "type", "dialog") or "dialog")[:40]
        self._record_event("dialog_dismissed", kind)
        dismiss = getattr(dialog, "dismiss", None)
        if callable(dismiss):
            try:
                dismiss()
            except Exception:
                pass

    def _sensitive_values(self, page: Any) -> Tuple[str, ...]:
        script = """
        () => {
          const pattern = /(password|passwd|pwd|secret|token|api.?key|otp|one.?time|credit|card|cvv|cvc|ssn|auth)/i;
          const values = [];
          for (const node of document.querySelectorAll('input,textarea,select,[contenteditable="true"]')) {
            const type = String(node.getAttribute('type') || '').toLowerCase();
            const auto = String(node.getAttribute('autocomplete') || '').toLowerCase();
            const label = [node.name, node.id, node.getAttribute('aria-label') || ''].join(' ');
            const sensitive = type === 'password' || auto.includes('password') ||
              auto === 'one-time-code' || auto.startsWith('cc-') || pattern.test(label);
            if (!sensitive) continue;
            const value = node.value == null
              ? String(node.textContent || '')
              : String(node.value);
            if (value) values.push(value.slice(0, 500));
            if (node.tagName === 'SELECT' && node.selectedOptions.length) {
              const text = String(node.selectedOptions[0].textContent || '');
              if (text) values.push(text.slice(0, 500));
            }
            if (values.length >= 50) break;
          }
          return values;
        }
        """
        try:
            result = page.evaluate(script)
        except Exception:
            return ()
        if not isinstance(result, list):
            return ()
        values = []
        for item in result[:50]:
            if isinstance(item, str) and len(item) >= 3:
                values.append(item[:500])
        return tuple(dict.fromkeys(values))

    def _page_title(self, page: Any, secrets: Sequence[str]) -> str:
        try:
            title = page.title()
        except Exception:
            title = ""
        return _redact_text(str(title or ""), secrets, limit=500)

    def _status(self, context: Any, page: Any) -> Dict[str, Any]:
        secrets = self._sensitive_values(page)
        tabs = []
        for index, tab in enumerate(list(getattr(context, "pages", []) or [])):
            try:
                tabs.append(
                    {
                        "index": index,
                        "url": _redact_url(str(getattr(tab, "url", "") or "")),
                        "title": self._page_title(tab, secrets),
                        "active": tab is page,
                    }
                )
            except Exception:
                tabs.append(
                    {"index": index, "url": "", "title": "", "active": tab is page}
                )
        viewport = {}
        try:
            raw_viewport = page.viewport_size or {}
            if isinstance(raw_viewport, dict):
                viewport = {
                    "width": _check_bounded_int(
                        raw_viewport.get("width", 0), "viewport width", 0, 20000
                    ),
                    "height": _check_bounded_int(
                        raw_viewport.get("height", 0), "viewport height", 0, 20000
                    ),
                }
        except Exception:
            viewport = {}
        return {
            "ok": True,
            "running": True,
            "url": _redact_url(str(getattr(page, "url", "") or "")),
            "title": self._page_title(page, secrets),
            "tabs": tabs,
            "viewport": viewport,
            "action_count": self.action_count,
            "last_action": self.last_action,
            "queue_depth": self._queue.qsize(),
            "queue_size": self.queue_size,
            "max_tabs": self.max_tabs,
            "downloads_seen": self._download_count,
            "popups_blocked": self._popup_blocked_count,
            "approved_local_network": bool(
                self.approved_local_network
                or (
                    (self._session_approved_local or self._active_approved_local)
                    and self._is_local_url(str(getattr(page, "url", "") or ""))
                )
            ),
        }

    def _payload_int(
        self, payload: Dict[str, Any], key: str, default: int, low: int, high: int
    ) -> int:
        return _check_bounded_int(payload.get(key, default), key, low, high)

    def _payload_float(
        self,
        payload: Dict[str, Any],
        key: str,
        default: float,
        low: float,
        high: float,
    ) -> float:
        return _check_bounded_float(payload.get(key, default), key, low, high)

    def _payload_text(
        self,
        payload: Dict[str, Any],
        key: str,
        default: str = "",
        limit: int = MAX_TEXT_CHARS,
    ) -> str:
        value = payload.get(key, default)
        if not isinstance(value, str):
            raise ValueError(key + " must be text")
        if len(value) > limit:
            raise ValueError(key + " is outside the allowed bound")
        return value

    def _payload_bool(
        self, payload: Dict[str, Any], key: str, default: bool = False
    ) -> bool:
        value = payload.get(key, default)
        if not isinstance(value, bool):
            raise ValueError(key + " must be a boolean")
        return value

    def _payload_enum(
        self,
        payload: Dict[str, Any],
        key: str,
        default: str,
        allowed: Sequence[str],
    ) -> str:
        value = self._payload_text(payload, key, default, limit=80).strip().lower()
        if value not in allowed:
            raise ValueError(key + " is invalid")
        return value

    def _locator(self, page: Any, payload: Dict[str, Any]) -> Any:
        selector = self._payload_text(
            payload, "selector", "", MAX_SELECTOR_CHARS
        ).strip()
        role = self._payload_text(payload, "role", "", 40).strip()
        label = self._payload_text(payload, "label", "", 500).strip()
        placeholder = self._payload_text(payload, "placeholder", "", 500).strip()
        if role or not (selector or label or placeholder):
            text = self._payload_text(payload, "text", "", 500).strip()
        else:
            text = ""
        if role and not _ROLE_RE.match(role):
            raise ValueError("role is invalid")
        if selector:
            locator = page.locator(selector)
        elif role:
            locator = page.get_by_role(role, name=text or None)
        elif label:
            locator = page.get_by_label(label)
        elif placeholder:
            locator = page.get_by_placeholder(placeholder)
        elif text:
            locator = page.get_by_text(text)
        else:
            raise ValueError(
                "browser action needs selector, text, role, label, or placeholder"
            )
        index = self._payload_int(payload, "index", 0, 0, 1000)
        return locator.nth(index) if index else locator.first

    def _viewport(self, page: Any) -> Tuple[int, int]:
        try:
            viewport = page.viewport_size or {}
            width = int(viewport.get("width", 0))
            height = int(viewport.get("height", 0))
            if 0 < width <= 20000 and 0 < height <= 20000:
                return width, height
        except Exception:
            pass
        return 16384, 16384

    def _coordinate(
        self, page: Any, payload: Dict[str, Any], x_key: str, y_key: str
    ) -> Tuple[float, float]:
        if x_key not in payload or y_key not in payload:
            raise ValueError("browser coordinates are incomplete")
        width, height = self._viewport(page)
        x = self._payload_float(payload, x_key, 0, 0, float(width))
        y = self._payload_float(payload, y_key, 0, 0, float(height))
        return x, y

    def _visible_move(self, page: Any, x: float, y: float) -> None:
        width, height = self._viewport(page)
        x = min(max(float(x), 0.0), float(width))
        y = min(max(float(y), 0.0), float(height))
        try:
            current = page.evaluate(
                "() => window.__phoenixCursor || {x: innerWidth / 2, y: innerHeight / 2}"
            )
            start_x = float(current.get("x", 0))
            start_y = float(current.get("y", 0))
            if not math.isfinite(start_x) or not math.isfinite(start_y):
                start_x, start_y = 0, 0
        except Exception:
            start_x, start_y = 0, 0
        start_x = min(max(start_x, 0.0), float(width))
        start_y = min(max(start_y, 0.0), float(height))
        distance = math.hypot(x - start_x, y - start_y)
        steps = max(10, min(70, round(distance / 16)))
        for index in range(1, steps + 1):
            raw = index / steps
            eased = raw * raw * (3 - 2 * raw)
            next_x = start_x + (x - start_x) * eased
            next_y = start_y + (y - start_y) * eased
            page.mouse.move(next_x, next_y)
            try:
                page.evaluate(
                    "point => { window.__phoenixCursor = point; }",
                    {"x": next_x, "y": next_y},
                )
            except Exception:
                pass
            time.sleep(0.012)

    def _move_to_locator(self, page: Any, locator: Any) -> None:
        try:
            box = locator.bounding_box()
        except Exception:
            box = None
        if not isinstance(box, dict):
            return
        try:
            x = float(box["x"]) + float(box["width"]) / 2
            y = float(box["y"]) + float(box["height"]) / 2
            width = float(box["width"])
            height = float(box["height"])
        except Exception:
            return
        if not all(math.isfinite(item) for item in (x, y, width, height)):
            return
        if width <= 0 or height <= 0 or width > 20000 or height > 20000:
            return
        self._visible_move(page, x, y)

    def _elements(self, page: Any, limit: int = 250) -> List[Dict[str, Any]]:
        limit = _check_bounded_int(limit, "elements limit", 1, 1000)
        script = """
        limit => {
          const pattern = /(password|passwd|pwd|secret|token|api.?key|otp|one.?time|credit|card|cvv|cvc|ssn|auth)/i;
          const nodes = Array.from(document.querySelectorAll(
            'a,button,input,textarea,select,[role="button"],[role="link"],[contenteditable="true"]'
          ));
          const visible = nodes.filter(node => {
            const rect = node.getBoundingClientRect();
            const style = getComputedStyle(node);
            return rect.width > 0 && rect.height > 0 &&
              style.visibility !== 'hidden' && style.display !== 'none';
          }).slice(0, limit);
          return visible.map((node, index) => {
            const rect = node.getBoundingClientRect();
            const tag = node.tagName.toLowerCase();
            const type = String(node.getAttribute('type') || '').toLowerCase();
            const auto = String(node.getAttribute('autocomplete') || '').toLowerCase();
            const field = tag === 'input' || tag === 'textarea' || tag === 'select' ||
              node.getAttribute('contenteditable') === 'true';
            const label = [node.name, node.id, node.getAttribute('aria-label') || ''].join(' ');
            const sensitive = field && (type === 'password' ||
              auto.includes('password') || auto === 'one-time-code' ||
              auto.startsWith('cc-') || pattern.test(label));
            let name = node.getAttribute('aria-label') || '';
            if (!name && field) {
              name = node.placeholder || node.name || node.id || '';
            }
            if (!name && !field) {
              name = node.innerText || node.title || node.id || '';
            }
            return {
              index,
              tag,
              role: node.getAttribute('role') || '',
              name: String(name).trim().slice(0, 160),
              type,
              sensitive,
              href: tag === 'a' ? (node.href || '') : '',
              left: rect.left, top: rect.top,
              right: rect.right, bottom: rect.bottom,
              center_x: rect.left + rect.width / 2,
              center_y: rect.top + rect.height / 2,
              enabled: !node.disabled
            };
          });
        }
        """
        raw_elements = page.evaluate(script, limit)
        secrets = self._sensitive_values(page)
        if not isinstance(raw_elements, list):
            return []
        elements: List[Dict[str, Any]] = []
        for raw in raw_elements[:limit]:
            if not isinstance(raw, dict):
                continue
            element: Dict[str, Any] = {}
            for key in ("index", "tag", "role", "name", "type", "href"):
                value = raw.get(key, "" if key != "index" else len(elements))
                element[key] = value
            element["index"] = _check_bounded_int(
                element["index"], "element index", 0, 100000
            ) if isinstance(element["index"], (int, float)) and not isinstance(
                element["index"], bool
            ) else len(elements)
            for key in ("tag", "role", "type"):
                element[key] = _redact_text(str(element[key] or ""), secrets, 80)
            element["name"] = _redact_text(
                str(element["name"] or ""), secrets, 160
            ).strip()
            element["href"] = _redact_url(str(element["href"] or ""))
            element["sensitive"] = bool(raw.get("sensitive", False)) or (
                str(element["type"]).lower() == "password"
            )
            if element["sensitive"] and _SENSITIVE_NAME_RE.search(element["name"]):
                # A label such as Password is useful and is not a value.
                # Exact sensitive values were already scrubbed above.
                pass
            for key in ("left", "top", "right", "bottom", "center_x", "center_y"):
                try:
                    number = float(raw.get(key, 0))
                except Exception:
                    number = 0.0
                element[key] = number if math.isfinite(number) else 0.0
            element["enabled"] = bool(raw.get("enabled", True))
            elements.append(element)
        return elements

    def _is_local_url(self, url: str) -> bool:
        if not url or url == "about:blank":
            return False
        try:
            validate_browser_url(url, approved_local_network=False, resolver=None)
            return False
        except Exception:
            try:
                validate_browser_url(url, approved_local_network=True, resolver=None)
                return True
            except Exception:
                return False

    def _enforce_tab_policy(self, context: Any, page: Any) -> Any:
        pages = list(getattr(context, "pages", []) or [])
        if len(pages) > self.max_tabs:
            kept = 0
            for tab in list(pages):
                if tab is page:
                    kept += 1
                    continue
                if kept < self.max_tabs:
                    kept += 1
                    continue
                try:
                    tab.close()
                except Exception:
                    pass
                self._attached_page_ids.discard(id(tab))
                with self._policy_lock:
                    self._popup_blocked_count += 1
            pages = list(getattr(context, "pages", []) or [])
        active_blocked = False
        for tab in pages:
            url = str(getattr(tab, "url", "") or "")
            if not url or url == "about:blank":
                continue
            try:
                self._validate_url(url)
                continue
            except Exception:
                pass
            self._record_event("tab_blocked", _redact_url(url))
            if tab is page:
                active_blocked = True
                try:
                    tab.goto("about:blank", wait_until="commit")
                except Exception:
                    try:
                        tab.goto("about:blank")
                    except Exception:
                        pass
            else:
                try:
                    tab.close()
                except Exception:
                    pass
                self._attached_page_ids.discard(id(tab))
        if active_blocked:
            raise PermissionError("browser tab url is blocked by policy")
        remaining = list(getattr(context, "pages", []) or [])
        if page not in remaining and remaining:
            page = remaining[-1]
        return page

    def _dispatch_checked(
        self, action: str, payload: Dict[str, Any], context: Any, page: Any
    ) -> Any:
        approved_local = self._payload_approved_local(payload)
        with self._policy_lock:
            blocked_before = self._blocked_navigation_count
        self._active_approved_local = approved_local
        try:
            result, page = self._dispatch(action, payload, context, page)
        except Exception:
            self._active_approved_local = approved_local
            try:
                page = self._enforce_tab_policy(context, page)
            except PermissionError:
                raise
            except Exception:
                pass
            finally:
                self._active_approved_local = False
            with self._policy_lock:
                blocked_after = self._blocked_navigation_count
            if blocked_after > blocked_before:
                raise PermissionError(
                    "browser navigation was blocked by policy"
                ) from None
            raise
        try:
            if action in ("navigate", "new_tab", "back", "forward", "reload"):
                final_url = str(getattr(page, "url", "") or "")
                if self._is_local_url(final_url):
                    if approved_local or self.approved_local_network:
                        self._session_approved_local = True
                elif final_url and final_url != "about:blank":
                    self._session_approved_local = False
            if action != "close":
                page = self._enforce_tab_policy(context, page)
        finally:
            self._active_approved_local = False
        with self._policy_lock:
            blocked_after = self._blocked_navigation_count
        navigation_actions = {
            "navigate",
            "new_tab",
            "back",
            "forward",
            "reload",
            "click",
            "key",
            "fill",
            "type",
            "insert_text",
            "select",
            "check",
        }
        if blocked_after > blocked_before and action in navigation_actions:
            raise PermissionError("browser navigation was blocked by policy")
        return result, page

    def _navigation_kwargs(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        kwargs: Dict[str, Any] = {
            "wait_until": self._payload_enum(
                payload,
                "wait_until",
                "domcontentloaded",
                ("commit", "domcontentloaded", "load", "networkidle"),
            )
        }
        if "timeout_ms" in payload:
            kwargs["timeout"] = self._payload_int(
                payload, "timeout_ms", 15000, 100, 120000
            )
        return kwargs

    def _call_navigation(self, method: Any, payload: Dict[str, Any], *args: Any) -> Any:
        kwargs = self._navigation_kwargs(payload)
        try:
            parameters = inspect.signature(method).parameters
        except Exception:
            parameters = {}
        accepts_kwargs = any(
            parameter.kind == inspect.Parameter.VAR_KEYWORD
            for parameter in parameters.values()
        )
        if "timeout" in kwargs and not accepts_kwargs and "timeout" not in parameters:
            raise ValueError("navigation timeout is not supported by this browser")
        filtered = {
            key: value
            for key, value in kwargs.items()
            if accepts_kwargs or key in parameters or not parameters
        }
        return method(*args, **filtered)

    def _validate_upload_files(self, payload: Dict[str, Any]) -> List[str]:
        if payload.get("approved_upload") is not True:
            raise PermissionError("upload needs explicit approved_upload approval")
        files = payload.get("files", [])
        if not isinstance(files, list) or not files:
            raise ValueError("upload needs files")
        if len(files) > self.max_upload_files:
            raise ValueError("upload file count is outside the allowed bound")
        payload_root = payload.get("upload_root")
        roots: List[Path] = []
        if self.upload_roots:
            roots = [root.expanduser().resolve() for root in self.upload_roots]
            if payload_root is not None:
                if not isinstance(payload_root, (str, Path)):
                    raise ValueError("upload root must be a path")
                requested = Path(payload_root).expanduser().resolve()
                if not any(
                    requested == root or _path_within(requested, root)
                    for root in roots
                ):
                    raise PermissionError(
                        "upload root cannot widen the configured filesystem scope"
                    )
                roots = [requested]
        else:
            if payload_root is None:
                raise PermissionError(
                    "upload needs a configured root or an approved upload_root scope"
                )
            if not isinstance(payload_root, (str, Path)):
                raise ValueError("upload root must be a path")
            roots = [Path(payload_root).expanduser().resolve()]
        for root in roots:
            if str(root) == root.anchor or root == Path.home().resolve():
                raise PermissionError("upload root scope is too broad")
            if not root.is_dir():
                raise ValueError("upload root must be an existing directory")
        sensitive_suffixes = {".pem", ".key", ".p12", ".pfx", ".keystore"}
        sensitive_names = {
            "credentials",
            "cookies",
            "login data",
            "web data",
            "local state",
            "id_rsa",
            "id_ed25519",
            "id_ecdsa",
            "id_dsa",
        }
        validated: List[str] = []
        seen = set()
        total = 0
        for item in files:
            if not isinstance(item, (str, Path)):
                raise ValueError("upload files must be paths")
            text = str(item)
            if not text or len(text) > 4096 or "\x00" in text:
                raise ValueError("upload file path is invalid")
            try:
                resolved = Path(text).expanduser().resolve(strict=True)
            except Exception as exc:
                raise ValueError("upload file does not exist") from exc
            if resolved in seen:
                raise ValueError("upload files must not repeat")
            seen.add(resolved)
            if not any(_path_within(resolved, root) for root in roots):
                raise PermissionError("upload file is outside the approved scope")
            if self.profile_dir is not None:
                profile = self.profile_dir.expanduser().resolve()
                if resolved == profile or _path_within(resolved, profile):
                    raise PermissionError("browser profile files cannot be uploaded")
            if not resolved.is_file():
                raise ValueError("upload file must be a regular file")
            name = resolved.name.lower()
            if (
                name.startswith(".env")
                or name in sensitive_names
                or resolved.suffix.lower() in sensitive_suffixes
                or _SENSITIVE_FILE_RE.search(name)
                or any(part in (".ssh", ".aws", ".gnupg") for part in resolved.parts)
            ):
                raise PermissionError("sensitive file cannot be uploaded")
            size = resolved.stat().st_size
            total += size
            if size > self.max_upload_bytes or total > self.max_upload_bytes:
                raise ValueError("upload size is outside the allowed bound")
            validated.append(str(resolved))
        return validated

    def _page_text(self, page: Any, limit: int) -> str:
        try:
            result = page.evaluate(
                "() => document.body ? document.body.innerText.slice(0, %d) : ''"
                % int(limit)
            )
        except Exception:
            result = None
        if isinstance(result, str):
            return result[:limit]
        return str(page.locator("body").inner_text(timeout=10000) or "")[:limit]

    def _dispatch(
        self, action: str, payload: Dict[str, Any], context: Any, page: Any
    ) -> Any:
        if action == "status":
            return self._status(context, page), page
        if action == "events":
            secrets = self._sensitive_values(page)
            with self._events_lock:
                stored = list(self.events)
            events = [
                {
                    "kind": event.get("kind", ""),
                    "detail": _redact_text(
                        str(event.get("detail", "")), secrets, MAX_EVENT_CHARS
                    ),
                    "time": event.get("time", 0),
                }
                for event in stored[-MAX_EVENTS:]
            ]
            return {"ok": True, "events": events}, page
        if action == "close":
            return {"ok": True, "running": False}, page
        if action == "navigate":
            approved_local = self._payload_approved_local(payload)
            url = self._validate_url(
                self._payload_text(payload, "url", "", MAX_URL_CHARS),
                approved_local_network=approved_local,
            )
            response = self._call_navigation(page.goto, payload, url)
            result = self._status(context, page)
            status_code = getattr(response, "status", None)
            if isinstance(status_code, int) and not isinstance(status_code, bool):
                result["navigation_status"] = status_code
            return result, page
        if action == "back":
            self._call_navigation(page.go_back, payload)
            return self._status(context, page), page
        if action == "forward":
            self._call_navigation(page.go_forward, payload)
            return self._status(context, page), page
        if action == "reload":
            self._call_navigation(page.reload, payload)
            return self._status(context, page), page
        if action == "new_tab":
            pages = list(getattr(context, "pages", []) or [])
            if len(pages) >= self.max_tabs:
                raise ValueError("browser tab count is outside the allowed bound")
            raw_url = self._payload_text(payload, "url", "", MAX_URL_CHARS).strip()
            url = ""
            if raw_url:
                url = self._validate_url(
                    raw_url,
                    approved_local_network=self._payload_approved_local(payload),
                )
            previous_page = page
            with self._policy_lock:
                blocked_before = self._blocked_navigation_count
            page = context.new_page()
            self._attach_page_events(page, context)
            try:
                if url:
                    self._call_navigation(page.goto, payload, url)
                    with self._policy_lock:
                        blocked_after = self._blocked_navigation_count
                    if blocked_after > blocked_before:
                        raise PermissionError(
                            "browser navigation was blocked by policy"
                        )
            except Exception:
                try:
                    page.close()
                except Exception:
                    pass
                self._attached_page_ids.discard(id(page))
                page = previous_page
                try:
                    page.bring_to_front()
                except Exception:
                    pass
                raise
            return self._status(context, page), page
        if action == "select_tab":
            pages = list(getattr(context, "pages", []) or [])
            index = self._payload_int(payload, "index", 0, 0, max(0, len(pages) - 1))
            if index >= len(pages):
                raise ValueError("tab index is outside the tab list")
            page = pages[index]
            page.bring_to_front()
            return self._status(context, page), page
        if action == "close_tab":
            pages = list(getattr(context, "pages", []) or [])
            if len(pages) <= 1:
                raise ValueError("cannot close the only browser tab")
            if "index" in payload:
                index = self._payload_int(
                    payload, "index", 0, 0, max(0, len(pages) - 1)
                )
                target = pages[index]
            else:
                target = page
            target.close()
            self._attached_page_ids.discard(id(target))
            remaining = list(getattr(context, "pages", []) or [])
            if target is page:
                page = remaining[-1] if remaining else page
            if remaining:
                page.bring_to_front()
            return self._status(context, page), page
        if action == "elements":
            limit = self._payload_int(payload, "limit", 250, 1, 1000)
            secrets = self._sensitive_values(page)
            return {
                "ok": True,
                "url": _redact_url(str(getattr(page, "url", "") or "")),
                "title": self._page_title(page, secrets),
                "elements": self._elements(page, limit),
            }, page
        if action == "text":
            secrets = self._sensitive_values(page)
            text = self._page_text(page, 30000)
            return {
                "ok": True,
                "url": _redact_url(str(getattr(page, "url", "") or "")),
                "title": self._page_title(page, secrets),
                "text": _redact_text(text, secrets, limit=30000),
            }, page
        if action == "snapshot":
            limit = self._payload_int(payload, "limit", 250, 1, 1000)
            secrets = self._sensitive_values(page)
            return {
                "ok": True,
                "url": _redact_url(str(getattr(page, "url", "") or "")),
                "title": self._page_title(page, secrets),
                "elements": self._elements(page, limit),
                "text": _redact_text(
                    self._page_text(page, 20000), secrets, limit=20000
                ),
            }, page
        if action == "screenshot":
            image_format = self._payload_enum(
                payload, "format", "jpeg", ("jpeg", "png")
            )
            quality = self._payload_int(payload, "quality", 72, 1, 100)
            full_page = self._payload_bool(payload, "full_page", False)
            mask_locator = None
            sensitive_selector = (
                "input[type='password'], "
                "input[autocomplete*='password'], "
                "input[autocomplete='one-time-code'], "
                "input[autocomplete^='cc-'], "
                "[name*='password' i], [id*='password' i], "
                "[name*='token' i], [id*='token' i], "
                "[name*='secret' i], [id*='secret' i], "
                "[name*='card' i], [id*='card' i], "
                "[contenteditable='true'][aria-label*='password' i], "
                "[contenteditable='true'][aria-label*='token' i], "
                "[contenteditable='true'][aria-label*='secret' i]"
            )
            try:
                mask_locator = page.locator(sensitive_selector)
            except Exception:
                mask_locator = None
            kwargs: Dict[str, Any] = {"full_page": full_page}
            try:
                parameters = inspect.signature(page.screenshot).parameters
            except Exception:
                parameters = {}
            accepts_kwargs = any(
                parameter.kind == inspect.Parameter.VAR_KEYWORD
                for parameter in parameters.values()
            )

            def supported(name: str) -> bool:
                return accepts_kwargs or name in parameters or not parameters

            if supported("type"):
                kwargs["type"] = image_format
            if image_format == "jpeg" and supported("quality"):
                kwargs["quality"] = quality
            if mask_locator is not None and supported("mask"):
                kwargs["mask"] = [mask_locator]
                if supported("mask_color"):
                    kwargs["mask_color"] = "#000000"
            elif mask_locator is not None:
                counter = getattr(mask_locator, "count", None)
                if callable(counter):
                    try:
                        if int(counter()) > 0:
                            raise PermissionError(
                                "screenshot masking is unavailable for sensitive fields"
                            )
                    except PermissionError:
                        raise
                    except Exception:
                        pass
            image = page.screenshot(**kwargs)
            if not isinstance(image, (bytes, bytearray)):
                raise RuntimeError("browser screenshot did not return image bytes")
            if len(image) > MAX_SCREENSHOT_BYTES:
                raise ValueError("browser screenshot is outside the allowed bound")
            secrets = self._sensitive_values(page)
            return {
                "ok": True,
                "url": _redact_url(str(getattr(page, "url", "") or "")),
                "title": self._page_title(page, secrets),
                "format": image_format,
                "png_base64": base64.b64encode(bytes(image)).decode("ascii"),
            }, page
        if action == "click":
            button = self._payload_enum(
                payload, "button", "left", ("left", "right", "middle")
            )
            count = self._payload_int(payload, "count", 1, 1, 3)
            if "x" in payload or "y" in payload:
                if "x" not in payload or "y" not in payload:
                    raise ValueError("click needs both x and y")
                x, y = self._coordinate(page, payload, "x", "y")
                self._visible_move(page, x, y)
                page.mouse.click(x, y, button=button, click_count=count)
            else:
                locator = self._locator(page, payload)
                self._move_to_locator(page, locator)
                locator.click(button=button, click_count=count)
            return self._status(context, page), page
        if action == "hover":
            if "x" in payload or "y" in payload:
                if "x" not in payload or "y" not in payload:
                    raise ValueError("hover needs both x and y")
                x, y = self._coordinate(page, payload, "x", "y")
                self._visible_move(page, x, y)
                page.mouse.move(x, y)
            else:
                locator = self._locator(page, payload)
                self._move_to_locator(page, locator)
                locator.hover()
            return self._status(context, page), page
        if action == "fill":
            value = self._payload_text(payload, "value", "", MAX_TEXT_CHARS)
            locator = self._locator(page, payload)
            locator.click()
            locator.fill(value)
            return {"ok": True, "chars": len(value)}, page
        if action in ("type", "insert_text"):
            text = self._payload_text(payload, "text", "", MAX_TEXT_CHARS)
            if payload.get("selector") or payload.get("label") or payload.get("placeholder"):
                locator = self._locator(page, payload)
                locator.click()
            if action == "insert_text":
                if hasattr(page.keyboard, "insert_text"):
                    page.keyboard.insert_text(text)
                else:
                    page.keyboard.type(text, delay=0)
                return {"ok": True, "chars": len(text), "mode": "fast"}, page
            delay = self._payload_int(payload, "delay_ms", 24, 0, 1000)
            page.keyboard.type(text, delay=delay)
            return {"ok": True, "chars": len(text)}, page
        if action == "key":
            keys = self._payload_text(payload, "keys", "Enter", 100)
            if not _KEY_RE.match(keys):
                raise ValueError("keys value is invalid")
            page.keyboard.press(keys)
            return self._status(context, page), page
        if action == "scroll":
            delta_x = self._payload_float(payload, "delta_x", 0, -100000, 100000)
            delta_y = self._payload_float(payload, "delta_y", 600, -100000, 100000)
            page.mouse.wheel(delta_x, delta_y)
            return self._status(context, page), page
        if action == "drag":
            start_x, start_y = self._coordinate(
                page, payload, "start_x", "start_y"
            )
            end_x, end_y = self._coordinate(page, payload, "end_x", "end_y")
            self._visible_move(page, start_x, start_y)
            page.mouse.down()
            try:
                self._visible_move(page, end_x, end_y)
            finally:
                page.mouse.up()
            return self._status(context, page), page
        if action == "select":
            value = self._payload_text(payload, "value", "", 2000)
            locator = self._locator(page, payload)
            values = locator.select_option(value)
            selected = len(values) if isinstance(values, (list, tuple)) else 1
            return {"ok": True, "selected": selected}, page
        if action == "check":
            checked = self._payload_bool(payload, "checked", True)
            locator = self._locator(page, payload)
            if checked:
                locator.check()
            else:
                locator.uncheck()
            return self._status(context, page), page
        if action == "upload":
            validated_files = self._validate_upload_files(payload)
            locator = self._locator(page, payload)
            locator.set_input_files(validated_files)
            total_bytes = sum(Path(item).stat().st_size for item in validated_files)
            return {
                "ok": True,
                "files": len(validated_files),
                "total_bytes": total_bytes,
            }, page
        if action == "wait":
            seconds = self._payload_float(payload, "seconds", 1, 0, 60)
            page.wait_for_timeout(seconds * 1000)
            return self._status(context, page), page
        if action == "wait_for":
            state = self._payload_enum(
                payload,
                "state",
                "visible",
                ("attached", "detached", "visible", "hidden"),
            )
            timeout_ms = self._payload_int(payload, "timeout_ms", 15000, 0, 120000)
            locator = self._locator(page, payload)
            locator.wait_for(state=state, timeout=timeout_ms)
            return self._status(context, page), page
        if action == "evaluate":
            if payload.get("approved") is not True:
                raise PermissionError(
                    "browser script evaluation needs explicit approval"
                )
            script = self._payload_text(payload, "script", "", MAX_SCRIPT_CHARS)
            if not script.strip():
                raise ValueError("evaluate needs a script")
            secrets_before = self._sensitive_values(page)
            result = page.evaluate(script)
            secrets = tuple(
                dict.fromkeys(secrets_before + self._sensitive_values(page))
            )
            scrubbed = _scrub_result(result, secrets)
            try:
                encoded = json.dumps(scrubbed, default=str)
            except Exception:
                scrubbed = _redact_text(str(scrubbed), secrets, limit=10000)
                encoded = scrubbed
            if len(encoded) > MAX_EVALUATE_RESULT_CHARS:
                return {
                    "ok": True,
                    "result": "[redacted result outside the allowed bound]",
                    "truncated": True,
                }, page
            return {"ok": True, "result": scrubbed}, page
        raise ValueError("unknown browser action: " + action)


def browser_action_names() -> List[str]:
    return [
        "status",
        "navigate",
        "back",
        "forward",
        "reload",
        "new_tab",
        "select_tab",
        "close_tab",
        "elements",
        "text",
        "snapshot",
        "events",
        "screenshot",
        "click",
        "hover",
        "fill",
        "type",
        "insert_text",
        "key",
        "scroll",
        "drag",
        "select",
        "check",
        "upload",
        "wait",
        "wait_for",
        "evaluate",
        "close",
    ]

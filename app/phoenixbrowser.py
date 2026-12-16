#!/usr/bin/env python3
"""Visible Playwright browser control for Phoenix Vision.

Phoenix remains the agent and model. This module only gives Phoenix a real
browser with visible mouse movement, keyboard input, page elements, tabs,
screenshots, downloads, uploads, and verification.
"""

from __future__ import annotations

import base64
import json
import math
import queue
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional


class BrowserController:
    """Run Playwright on one dedicated thread.

    Playwright objects stay on that thread. The bridge sends work through a
    queue and waits for a result, which keeps the HTTP server responsive and
    avoids cross thread browser object use.
    """

    def __init__(
        self,
        profile_dir: Optional[Path] = None,
        headless: bool = False,
        channel: str = "",
        playwright_factory: Optional[Callable[[], Any]] = None,
    ) -> None:
        self.profile_dir = profile_dir
        self.headless = headless
        self.channel = channel
        self.playwright_factory = playwright_factory
        self._queue: "queue.Queue[Any]" = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._started = threading.Event()
        self._start_error = ""
        self._closed = False
        self.last_action = ""
        self.action_count = 0
        self.events: List[Dict[str, Any]] = []

    def start(self) -> Dict[str, Any]:
        if self._thread is not None and self._thread.is_alive():
            return self.call("status")
        self._closed = False
        self._started.clear()
        self._thread = threading.Thread(
            target=self._run, name="phoenixbrowser", daemon=True
        )
        self._thread.start()
        if not self._started.wait(30):
            raise RuntimeError("Playwright browser did not start in time")
        if self._start_error:
            raise RuntimeError(self._start_error)
        return self.call("status")

    def close(self) -> Dict[str, Any]:
        if self._thread is None:
            return {"ok": True, "running": False}
        try:
            result = self.call("close", timeout=15)
        finally:
            self._closed = True
            self._thread.join(timeout=5)
            self._thread = None
        return result

    def call(self, action: str, payload: Optional[Dict[str, Any]] = None, timeout: float = 60) -> Dict[str, Any]:
        if self._thread is None or not self._thread.is_alive():
            if action == "status":
                return {"ok": True, "running": False, "action_count": self.action_count}
            self.start()
        done = threading.Event()
        box: Dict[str, Any] = {}
        self._queue.put((action, payload or {}, done, box))
        if not done.wait(timeout):
            raise TimeoutError("browser action timed out: " + action)
        if "error" in box:
            raise RuntimeError(str(box["error"]))
        return box.get("result", {"ok": True})

    def _run(self) -> None:
        playwright = None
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
                "args": ["--start-maximized"],
            }
            channels = [self.channel] if self.channel else ["msedge", "chrome", ""]
            last_error: Optional[Exception] = None
            for channel in channels:
                try:
                    options = dict(launch_options)
                    if channel:
                        options["channel"] = channel
                    if self.profile_dir is not None:
                        self.profile_dir.mkdir(parents=True, exist_ok=True)
                        context = browser_type.launch_persistent_context(
                            str(self.profile_dir), **options
                        )
                    else:
                        browser = browser_type.launch(**options)
                        context = browser.new_context()
                    break
                except Exception as exc:
                    last_error = exc
                    context = None
            if context is None:
                raise RuntimeError("could not launch Edge, Chrome, or Chromium: %s" % last_error)
            page = context.pages[0] if context.pages else context.new_page()
            page.set_default_timeout(15000)
            self._attach_page_events(page)
            self._started.set()
            while not self._closed:
                try:
                    action, payload, done, box = self._queue.get(timeout=0.25)
                except queue.Empty:
                    continue
                try:
                    result, page = self._dispatch(action, payload, context, page)
                    box["result"] = result
                    self.last_action = action
                    self.action_count += 1
                    if action == "close":
                        done.set()
                        break
                except Exception as exc:
                    box["error"] = str(exc)
                finally:
                    done.set()
        except Exception as exc:
            self._start_error = str(exc)
            self._started.set()
        finally:
            try:
                if context is not None:
                    context.close()
            except Exception:
                pass
            try:
                if playwright is not None and hasattr(playwright, "stop"):
                    playwright.stop()
            except Exception:
                pass

    def _record_event(self, kind: str, detail: str) -> None:
        self.events.append(
            {"kind": kind, "detail": detail[:500], "time": time.time()}
        )
        self.events = self.events[-200:]

    def _attach_page_events(self, page: Any) -> None:
        if not hasattr(page, "on"):
            return
        try:
            page.on(
                "console",
                lambda message: self._record_event(
                    "console", str(getattr(message, "text", message))
                ),
            )
            page.on(
                "pageerror",
                lambda error: self._record_event("pageerror", str(error)),
            )
            page.on(
                "requestfailed",
                lambda request: self._record_event(
                    "requestfailed", str(getattr(request, "url", request))
                ),
            )
            page.on(
                "download",
                lambda download: self._record_event(
                    "download",
                    str(
                        getattr(download, "suggested_filename", "download")
                    ),
                ),
            )
        except Exception:
            pass

    def _status(self, context: Any, page: Any) -> Dict[str, Any]:
        tabs = []
        for index, tab in enumerate(context.pages):
            try:
                tabs.append(
                    {
                        "index": index,
                        "url": tab.url,
                        "title": tab.title(),
                        "active": tab is page,
                    }
                )
            except Exception:
                tabs.append({"index": index, "url": "", "title": "", "active": tab is page})
        viewport = {}
        try:
            viewport = page.viewport_size or {}
        except Exception:
            viewport = {}
        return {
            "ok": True,
            "running": True,
            "url": page.url,
            "title": page.title(),
            "tabs": tabs,
            "viewport": viewport,
            "action_count": self.action_count,
            "last_action": self.last_action,
        }

    def _locator(self, page: Any, payload: Dict[str, Any]) -> Any:
        selector = str(payload.get("selector", "")).strip()
        text = str(payload.get("text", "")).strip()
        role = str(payload.get("role", "")).strip()
        label = str(payload.get("label", "")).strip()
        placeholder = str(payload.get("placeholder", "")).strip()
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
            raise ValueError("browser action needs selector, text, role, label, or placeholder")
        index = int(payload.get("index", 0))
        return locator.nth(index) if index else locator.first

    def _visible_move(self, page: Any, x: float, y: float) -> None:
        try:
            current = page.evaluate(
                "() => window.__phoenixCursor || {x: innerWidth / 2, y: innerHeight / 2}"
            )
            start_x = float(current.get("x", 0))
            start_y = float(current.get("y", 0))
        except Exception:
            start_x, start_y = 0, 0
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

    def _elements(self, page: Any, limit: int = 250) -> List[Dict[str, Any]]:
        script = """
        limit => {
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
            const name = node.getAttribute('aria-label') || node.innerText ||
              node.value || node.placeholder || node.name || node.id || '';
            return {
              index,
              tag: node.tagName.toLowerCase(),
              role: node.getAttribute('role') || '',
              name: String(name).trim().slice(0, 160),
              type: node.getAttribute('type') || '',
              href: node.href || '',
              left: rect.left, top: rect.top,
              right: rect.right, bottom: rect.bottom,
              center_x: rect.left + rect.width / 2,
              center_y: rect.top + rect.height / 2,
              enabled: !node.disabled
            };
          });
        }
        """
        return page.evaluate(script, limit)

    def _dispatch(
        self, action: str, payload: Dict[str, Any], context: Any, page: Any
    ) -> Any:
        if action == "status":
            return self._status(context, page), page
        if action == "events":
            return {"ok": True, "events": list(self.events)}, page
        if action == "close":
            return {"ok": True, "running": False}, page
        if action == "navigate":
            url = str(payload.get("url", "")).strip()
            if not url:
                raise ValueError("navigate needs a url")
            if "://" not in url:
                url = "https://" + url
            page.goto(url, wait_until=str(payload.get("wait_until", "domcontentloaded")))
            return self._status(context, page), page
        if action == "back":
            page.go_back(wait_until="domcontentloaded")
            return self._status(context, page), page
        if action == "forward":
            page.go_forward(wait_until="domcontentloaded")
            return self._status(context, page), page
        if action == "reload":
            page.reload(wait_until="domcontentloaded")
            return self._status(context, page), page
        if action == "new_tab":
            page = context.new_page()
            self._attach_page_events(page)
            url = str(payload.get("url", "")).strip()
            if url:
                if "://" not in url:
                    url = "https://" + url
                page.goto(url, wait_until="domcontentloaded")
            return self._status(context, page), page
        if action == "select_tab":
            index = int(payload.get("index", 0))
            if index < 0 or index >= len(context.pages):
                raise ValueError("tab index is outside the tab list")
            page = context.pages[index]
            page.bring_to_front()
            return self._status(context, page), page
        if action == "close_tab":
            if len(context.pages) <= 1:
                raise ValueError("cannot close the only browser tab")
            page.close()
            page = context.pages[-1]
            page.bring_to_front()
            return self._status(context, page), page
        if action == "elements":
            return {
                "ok": True,
                "url": page.url,
                "title": page.title(),
                "elements": self._elements(page, int(payload.get("limit", 250))),
            }, page
        if action == "text":
            text = page.locator("body").inner_text(timeout=10000)
            return {"ok": True, "url": page.url, "title": page.title(), "text": text[:30000]}, page
        if action == "snapshot":
            return {
                "ok": True,
                "url": page.url,
                "title": page.title(),
                "elements": self._elements(page, int(payload.get("limit", 250))),
                "text": page.locator("body").inner_text(timeout=10000)[:20000],
            }, page
        if action == "screenshot":
            try:
                image = page.screenshot(
                    full_page=bool(payload.get("full_page", False)),
                    type=str(payload.get("format", "jpeg")),
                    quality=int(payload.get("quality", 72)),
                )
            except TypeError:
                image = page.screenshot(full_page=bool(payload.get("full_page", False)))
            return {
                "ok": True,
                "url": page.url,
                "title": page.title(),
                "png_base64": base64.b64encode(image).decode("ascii"),
            }, page
        if action == "click":
            if "x" in payload and "y" in payload:
                x, y = float(payload["x"]), float(payload["y"])
                self._visible_move(page, x, y)
                page.mouse.click(
                    x,
                    y,
                    button=str(payload.get("button", "left")),
                    click_count=int(payload.get("count", 1)),
                )
            else:
                locator = self._locator(page, payload)
                box = locator.bounding_box()
                if box:
                    self._visible_move(
                        page, box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
                    )
                locator.click(
                    button=str(payload.get("button", "left")),
                    click_count=int(payload.get("count", 1)),
                )
            return self._status(context, page), page
        if action == "hover":
            locator = self._locator(page, payload)
            box = locator.bounding_box()
            if box:
                self._visible_move(
                    page, box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
                )
            locator.hover()
            return self._status(context, page), page
        if action == "fill":
            locator = self._locator(page, payload)
            locator.click()
            locator.fill(str(payload.get("value", "")))
            return {"ok": True, "chars": len(str(payload.get("value", "")))}, page
        if action == "type":
            text = str(payload.get("text", ""))
            if payload.get("selector") or payload.get("label") or payload.get("placeholder"):
                locator = self._locator(page, payload)
                locator.click()
            page.keyboard.type(text, delay=int(payload.get("delay_ms", 24)))
            return {"ok": True, "chars": len(text)}, page
        if action == "insert_text":
            text = str(payload.get("text", ""))
            if payload.get("selector") or payload.get("label") or payload.get("placeholder"):
                locator = self._locator(page, payload)
                locator.click()
            if hasattr(page.keyboard, "insert_text"):
                page.keyboard.insert_text(text)
            else:
                page.keyboard.type(text, delay=0)
            return {"ok": True, "chars": len(text), "mode": "fast"}, page
        if action == "key":
            page.keyboard.press(str(payload.get("keys", "Enter")))
            return self._status(context, page), page
        if action == "scroll":
            delta_x = float(payload.get("delta_x", 0))
            delta_y = float(payload.get("delta_y", 600))
            page.mouse.wheel(delta_x, delta_y)
            return self._status(context, page), page
        if action == "drag":
            start_x, start_y = float(payload["start_x"]), float(payload["start_y"])
            end_x, end_y = float(payload["end_x"]), float(payload["end_y"])
            self._visible_move(page, start_x, start_y)
            page.mouse.down()
            try:
                self._visible_move(page, end_x, end_y)
            finally:
                page.mouse.up()
            return self._status(context, page), page
        if action == "select":
            locator = self._locator(page, payload)
            values = locator.select_option(str(payload.get("value", "")))
            return {"ok": True, "values": values}, page
        if action == "check":
            locator = self._locator(page, payload)
            if bool(payload.get("checked", True)):
                locator.check()
            else:
                locator.uncheck()
            return self._status(context, page), page
        if action == "upload":
            locator = self._locator(page, payload)
            files = payload.get("files", [])
            if not isinstance(files, list) or not files:
                raise ValueError("upload needs files")
            locator.set_input_files([str(item) for item in files])
            return {"ok": True, "files": len(files)}, page
        if action == "wait":
            seconds = float(payload.get("seconds", 1))
            if seconds < 0 or seconds > 60:
                raise ValueError("wait seconds must be from 0 to 60")
            page.wait_for_timeout(seconds * 1000)
            return self._status(context, page), page
        if action == "wait_for":
            locator = self._locator(page, payload)
            locator.wait_for(
                state=str(payload.get("state", "visible")),
                timeout=int(payload.get("timeout_ms", 15000)),
            )
            return self._status(context, page), page
        if action == "evaluate":
            if not bool(payload.get("approved", False)):
                raise PermissionError("browser script evaluation needs explicit approval")
            result = page.evaluate(str(payload.get("script", "")))
            return {"ok": True, "result": result}, page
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

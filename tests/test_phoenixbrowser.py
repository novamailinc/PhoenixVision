import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine"))

from phoenixbrowser import BrowserController, validate_browser_url  # noqa: E402


SECRET = "correct horse battery staple"


class FakeMouse:
    def __init__(self):
        self.moves = []
        self.clicks = []

    def move(self, x, y):
        self.moves.append((x, y))

    def click(self, x, y, button="left", click_count=1):
        self.clicks.append((x, y, button, click_count))

    def wheel(self, x, y):
        self.clicks.append(("wheel", x, y))

    def down(self):
        self.clicks.append(("down",))

    def up(self):
        self.clicks.append(("up",))


class FakeKeyboard:
    def __init__(self):
        self.typed = ""
        self.keys = []

    def type(self, text, delay=0):
        self.typed += text

    def insert_text(self, text):
        self.typed += text

    def press(self, keys):
        self.keys.append(keys)


class FakeLocator:
    def __init__(self, page, selector=""):
        self.page = page
        self.selector = selector
        self.first = self

    def nth(self, index):
        return self

    def bounding_box(self):
        return {"x": 100, "y": 120, "width": 80, "height": 40}

    def click(self, button="left", click_count=1):
        self.page.clicked.append(self.selector)

    def hover(self):
        self.page.clicked.append("hover")

    def fill(self, value):
        self.page.filled = value

    def inner_text(self, timeout=0):
        return self.page.body_text

    def wait_for(self, state="visible", timeout=0):
        return None

    def select_option(self, value):
        return [SECRET]

    def check(self):
        self.page.clicked.append("check")

    def uncheck(self):
        self.page.clicked.append("uncheck")

    def set_input_files(self, files):
        self.page.uploaded = list(files)

    def count(self):
        if "password" in self.selector:
            return self.page.sensitive_count
        return 1


class FakeRequest:
    def __init__(self, url, resource_type="document", navigation=True):
        self.url = url
        self.resource_type = resource_type
        self.navigation = navigation

    def is_navigation_request(self):
        return self.navigation


class FakeRoute:
    def __init__(self, request):
        self.request = request
        self.aborted = False
        self.continued = False

    def abort(self, error_code=None):
        self.aborted = True

    def continue_(self):
        self.continued = True


class FakeResponse:
    status = 200


class FakePage:
    def __init__(self, context=None):
        self.context = context
        self.url = "about:blank"
        self.mouse = FakeMouse()
        self.keyboard = FakeKeyboard()
        self.clicked = []
        self.filled = ""
        self.uploaded = []
        self.viewport_size = {"width": 1280, "height": 720}
        self.cursor = {"x": 10, "y": 10}
        self.handlers = {}
        self.goto_calls = []
        self.redirects = {}
        self.back_url = "https://example.com/back"
        self.body_text = "Rehearsal page text"
        self.page_title = "Rehearsal page"
        self.sensitive_values = []
        self.sensitive_count = 0
        self.evaluate_result = {"ok": True}
        self.screenshot_kwargs = None
        self.wait_gate = None
        self.wait_started = None
        self.closed = False
        self.elements = [
            {
                "index": 0,
                "tag": "button",
                "role": "",
                "name": "Continue",
                "type": "",
                "href": "",
                "left": 100,
                "top": 120,
                "right": 180,
                "bottom": 160,
                "center_x": 140,
                "center_y": 140,
                "enabled": True,
            }
        ]

    def on(self, event, handler):
        self.handlers[event] = handler

    def title(self):
        return self.page_title

    def set_default_timeout(self, timeout):
        self.timeout = timeout

    def goto(self, url, wait_until="domcontentloaded", timeout=None):
        self.goto_calls.append(url)
        chain = self.redirects.get(url, [url])
        for target in chain:
            if self.context is not None and self.context.route_handler is not None:
                route = FakeRoute(FakeRequest(target))
                self.context.route_handler(route, route.request)
                if route.aborted:
                    self.url = "about:blank"
                    raise RuntimeError("blocked by client")
            self.url = target
        return FakeResponse()

    def go_back(self, wait_until="domcontentloaded", timeout=None):
        self.url = self.back_url
        return FakeResponse()

    def go_forward(self, wait_until="domcontentloaded", timeout=None):
        self.url = "https://example.com/forward"
        return FakeResponse()

    def reload(self, wait_until="domcontentloaded", timeout=None):
        return FakeResponse()

    def bring_to_front(self):
        return None

    def close(self):
        self.closed = True
        if self.context is not None and self in self.context.pages:
            self.context.pages.remove(self)
        handler = self.handlers.get("close")
        if handler is not None:
            handler()

    def locator(self, selector):
        return FakeLocator(self, selector)

    def get_by_role(self, role, name=None):
        return FakeLocator(self, role + ":" + str(name))

    def get_by_label(self, label):
        return FakeLocator(self, label)

    def get_by_placeholder(self, placeholder):
        return FakeLocator(self, placeholder)

    def get_by_text(self, text):
        return FakeLocator(self, text)

    def evaluate(self, script, arg=None):
        if isinstance(arg, dict) and "x" in arg:
            self.cursor = arg
            return None
        if "values.push" in script:
            return list(self.sensitive_values)
        if "visible.map" in script:
            return list(self.elements)
        if "__phoenixCursor" in script:
            return self.cursor
        return self.evaluate_result

    def screenshot(
        self, full_page=False, type="jpeg", quality=72, mask=None, mask_color=None
    ):
        self.screenshot_kwargs = {
            "full_page": full_page,
            "type": type,
            "quality": quality,
            "mask": mask,
            "mask_color": mask_color,
        }
        return b"\xff\xd8\xff\xe0fake"

    def wait_for_timeout(self, milliseconds):
        if self.wait_gate is not None:
            if self.wait_started is not None:
                self.wait_started.set()
            self.wait_gate.wait(5)
        return None


class FakeContext:
    def __init__(self, factory):
        self.factory = factory
        self.pages = [FakePage(self)]
        self.handlers = {}
        self.route_handler = None
        self.websocket_handler = None
        self.closed = False
        factory.contexts.append(self)

    def new_page(self):
        page = FakePage(self)
        self.pages.append(page)
        return page

    def on(self, event, handler):
        self.handlers[event] = handler

    def route(self, pattern, handler):
        self.route_handler = handler

    def route_web_socket(self, pattern, handler):
        self.websocket_handler = handler

    def emit_popup(self, url="about:blank"):
        page = FakePage(self)
        page.url = url
        self.pages.append(page)
        handler = self.handlers.get("page")
        if handler is not None:
            handler(page)
        return page

    def close(self):
        self.closed = True


class FakeBrowser:
    def __init__(self, factory):
        self.factory = factory

    def new_context(self, **options):
        self.factory.context_options = options
        return FakeContext(self.factory)

    def close(self):
        return None


class FakeBrowserType:
    def __init__(self, factory):
        self.factory = factory

    def launch(self, **options):
        self.factory.launch_options = options
        return FakeBrowser(self.factory)

    def launch_persistent_context(self, profile, **options):
        self.factory.launch_options = options
        return FakeContext(self.factory)


class FakePlaywright:
    def __init__(self, factory):
        self.chromium = FakeBrowserType(factory)

    def stop(self):
        return None


class FakeFactory:
    def __init__(self):
        self.contexts = []
        self.launch_options = {}
        self.context_options = {}

    def __call__(self):
        return FakePlaywright(self)

    @property
    def context(self):
        return self.contexts[-1]

    @property
    def page(self):
        return self.context.pages[0]


class FakeDownload:
    def __init__(self, filename="report.txt", url="https://example.com/report.txt", content=b"hello"):
        self.suggested_filename = filename
        self.url = url
        self.content = content
        self.cancelled = False
        self.saved_path = ""

    def cancel(self):
        self.cancelled = True

    def save_as(self, path):
        self.saved_path = path
        Path(path).write_bytes(self.content)


class FakeWebSocket:
    def __init__(self, url):
        self.url = url
        self.closed = False
        self.connected = False

    def close(self, code=None, reason=None):
        self.closed = True

    def connect_to_server(self):
        self.connected = True


class PhoenixBrowserTests(unittest.TestCase):
    def make_controller(self, **kwargs):
        factory = FakeFactory()
        controller = BrowserController(playwright_factory=factory, **kwargs)
        self.addCleanup(controller.close)
        controller.start()
        return controller, factory

    def test_url_policy_blocks_schemes_and_local_hosts(self):
        blocked = [
            "file:///etc/passwd",
            "chrome://settings",
            "chrome-extension://abc/page.html",
            "data:text/html,hello",
            "javascript:alert(1)",
            "blob:https://example.com/id",
            "view-source:https://example.com",
            "ftp://example.com/file",
            "https://localhost/admin",
            "https://app.localhost/admin",
            "http://127.0.0.1/admin",
            "http://127.1/admin",
            "http://2130706433/admin",
            "http://0x7f000001/admin",
            "http://0177.0.0.1/admin",
            "http://10.0.0.5/admin",
            "http://172.16.0.5/admin",
            "http://192.168.1.5/admin",
            "http://169.254.169.254/latest/meta-data",
            "http://[::1]/admin",
            "http://[fe80::1]/admin",
            "http://[fd00::1]/admin",
            "https://metadata.google.internal/",
            "https://printer.local/",
            "https://intranet/",
            "https://user:pass@example.com/",
            "https://example.com:99999/",
        ]
        for url in blocked:
            with self.subTest(url=url):
                with self.assertRaises((ValueError, PermissionError)):
                    validate_browser_url(url)
        self.assertEqual(
            validate_browser_url("example.com/path"),
            "https://example.com/path",
        )
        self.assertEqual(
            validate_browser_url("https://8.8.8.8/path"),
            "https://8.8.8.8/path",
        )
        self.assertEqual(validate_browser_url("about:blank"), "about:blank")
        self.assertEqual(
            validate_browser_url(
                "http://localhost:8080/app", approved_local_network=True
            ),
            "http://localhost:8080/app",
        )
        with self.assertRaises(PermissionError):
            validate_browser_url(
                "file:///etc/passwd", approved_local_network=True
            )

    def test_navigate_policy_and_approved_local_session(self):
        controller, factory = self.make_controller()
        with self.assertRaises((RuntimeError, PermissionError, ValueError)):
            controller.call("navigate", {"url": "http://127.0.0.1:8080/"})
        self.assertEqual(factory.page.goto_calls, [])
        result = controller.call(
            "navigate",
            {
                "url": "http://localhost:8080/app",
                "approved_local_network": True,
            },
        )
        self.assertEqual(result["url"], "http://localhost:8080/app")
        self.assertTrue(result["approved_local_network"])
        result = controller.call("navigate", {"url": "example.com"})
        self.assertFalse(result["approved_local_network"])
        with self.assertRaises((RuntimeError, PermissionError, ValueError)):
            controller.call("navigate", {"url": "http://localhost:8080/app"})

    def test_dns_resolution_fails_closed_for_private_answers(self):
        controller, factory = self.make_controller(
            resolve_hostnames=True,
            hostname_resolver=lambda host: ["10.0.0.5"],
        )
        with self.assertRaises((RuntimeError, PermissionError, ValueError)):
            controller.call("navigate", {"url": "https://example.com/"})
        self.assertEqual(factory.page.goto_calls, [])

        def broken_resolver(host):
            raise OSError("no dns")

        controller2, factory2 = self.make_controller(
            resolve_hostnames=True, hostname_resolver=broken_resolver
        )
        with self.assertRaises((RuntimeError, PermissionError, ValueError)):
            controller2.call("navigate", {"url": "https://example.com/"})
        self.assertEqual(factory2.page.goto_calls, [])

        controller3, _factory3 = self.make_controller(
            resolve_hostnames=True,
            hostname_resolver=lambda host: ["93.184.216.34"],
        )
        result = controller3.call("navigate", {"url": "https://example.com/"})
        self.assertEqual(result["url"], "https://example.com/")

    def test_redirect_recheck_blocks_private_and_allows_public(self):
        controller, factory = self.make_controller()
        factory.page.redirects["https://example.com/start"] = [
            "https://example.com/start",
            "http://169.254.169.254/latest/meta-data",
        ]
        with self.assertRaises(PermissionError):
            controller.call("navigate", {"url": "https://example.com/start"})
        self.assertEqual(factory.page.url, "about:blank")
        factory.page.redirects["https://example.com/old"] = [
            "https://example.com/old",
            "https://example.com/new",
        ]
        result = controller.call("navigate", {"url": "https://example.com/old"})
        self.assertEqual(result["url"], "https://example.com/new")

    def test_route_guard_subresources_and_websockets(self):
        controller, factory = self.make_controller()
        handler = factory.context.route_handler
        self.assertIsNotNone(handler)
        private = FakeRoute(
            FakeRequest("http://192.168.1.1/data", "fetch", False)
        )
        handler(private, private.request)
        self.assertTrue(private.aborted)
        data_image = FakeRoute(
            FakeRequest("data:image/png;base64,abc", "image", False)
        )
        handler(data_image, data_image.request)
        self.assertTrue(data_image.continued)
        data_document = FakeRoute(FakeRequest("data:text/html,hello"))
        handler(data_document, data_document.request)
        self.assertTrue(data_document.aborted)
        websocket_handler = factory.context.websocket_handler
        blocked_socket = FakeWebSocket("ws://127.0.0.1:9000/socket")
        websocket_handler(blocked_socket)
        self.assertTrue(blocked_socket.closed)
        public_socket = FakeWebSocket("wss://example.com/socket")
        websocket_handler(public_socket)
        self.assertTrue(public_socket.connected)
        self.assertFalse(factory.context_options["accept_downloads"])
        self.assertEqual(factory.context_options["service_workers"], "block")

    def test_back_and_inactive_tab_policy(self):
        controller, factory = self.make_controller()
        controller.call("navigate", {"url": "https://example.com/"})
        factory.page.back_url = "http://127.0.0.1/private"
        with self.assertRaises(PermissionError):
            controller.call("back", {})
        self.assertEqual(factory.page.url, "about:blank")

        controller2, factory2 = self.make_controller()
        controller2.call("new_tab", {"url": "https://example.com/two"})
        controller2.call("select_tab", {"index": 0})
        factory2.context.pages[1].url = "file:///etc/passwd"
        controller2.call("status", {})
        self.assertEqual(len(factory2.context.pages), 1)

    def test_upload_scope_approval_and_sensitive_files(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "root"
            outside = Path(temp) / "outside"
            root.mkdir()
            outside.mkdir()
            good = root / "photo.txt"
            good.write_text("hello", encoding="utf-8")
            secret_file = root / ".env"
            secret_file.write_text("TOKEN=x", encoding="utf-8")
            outside_file = outside / "outside.txt"
            outside_file.write_text("outside", encoding="utf-8")
            controller, factory = self.make_controller()
            base = {"selector": "input[type=file]", "files": [str(good)]}
            with self.assertRaises((RuntimeError, PermissionError, ValueError)):
                controller.call("upload", dict(base))
            with self.assertRaises((RuntimeError, PermissionError, ValueError)):
                controller.call(
                    "upload", dict(base, approved_upload=True)
                )
            result = controller.call(
                "upload",
                dict(base, approved_upload=True, upload_root=str(root)),
            )
            self.assertEqual(result["files"], 1)
            self.assertEqual(factory.page.uploaded, [str(good.resolve())])
            for files in (
                [str(outside_file)],
                [str(secret_file)],
                [str(root)],
                [str(good), str(good)],
            ):
                with self.subTest(files=files):
                    with self.assertRaises((RuntimeError, PermissionError, ValueError)):
                        controller.call(
                            "upload",
                            {
                                "selector": "input[type=file]",
                                "files": files,
                                "approved_upload": True,
                                "upload_root": str(root),
                            },
                        )
            link = root / "link.txt"
            try:
                link.symlink_to(outside_file)
            except OSError:
                link = None
            if link is not None:
                with self.assertRaises((RuntimeError, PermissionError, ValueError)):
                    controller.call(
                        "upload",
                        {
                            "selector": "input[type=file]",
                            "files": [str(link)],
                            "approved_upload": True,
                            "upload_root": str(root),
                        },
                    )

    def test_upload_configured_root_cannot_be_widened_and_size_bound(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "root"
            root.mkdir()
            big = root / "big.bin"
            big.write_bytes(b"x" * 2048)
            controller, _factory = self.make_controller(
                upload_roots=[root], max_upload_bytes=1024
            )
            with self.assertRaises((RuntimeError, PermissionError, ValueError)):
                controller.call(
                    "upload",
                    {
                        "selector": "input[type=file]",
                        "files": [str(big)],
                        "approved_upload": True,
                        "upload_root": temp,
                    },
                )
            with self.assertRaises((RuntimeError, PermissionError, ValueError)):
                controller.call(
                    "upload",
                    {
                        "selector": "input[type=file]",
                        "files": [str(big)],
                        "approved_upload": True,
                    },
                )

    def test_sensitive_field_values_never_exposed(self):
        controller, factory = self.make_controller()
        page = factory.page
        page.sensitive_values = [SECRET]
        page.sensitive_count = 1
        page.page_title = "Login " + SECRET
        page.body_text = "Welcome " + SECRET + " token=abc123"
        page.elements = [
            {
                "index": 0,
                "tag": "input",
                "role": "",
                "name": SECRET,
                "type": "password",
                "value": SECRET,
                "sensitive": True,
                "href": "https://example.com/?token=" + SECRET,
                "left": 0,
                "top": 0,
                "right": 10,
                "bottom": 10,
                "center_x": 5,
                "center_y": 5,
                "enabled": True,
            }
        ]
        controller.call(
            "navigate",
            {"url": "https://example.com/login?token=abc123&next=/home"},
        )
        page.url = "https://example.com/login?token=abc123&next=/home"
        outputs = [
            controller.call("status", {}),
            controller.call("elements", {}),
            controller.call("text", {}),
            controller.call("snapshot", {}),
        ]
        page.evaluate_result = {
            "password": SECRET,
            "nested": [SECRET, "token=abc123"],
        }
        outputs.append(
            controller.call(
                "evaluate", {"approved": True, "script": "return value"}
            )
        )
        outputs.append(
            controller.call(
                "select", {"selector": "select", "value": SECRET}
            )
        )
        message = type("Message", (), {"text": SECRET + " token=abc123"})()
        page.handlers["console"](message)
        outputs.append(controller.call("events", {}))
        encoded = json.dumps(outputs)
        self.assertNotIn(SECRET, encoded)
        self.assertNotIn("abc123", encoded)
        self.assertNotIn("value", outputs[1]["elements"][0])
        shot = controller.call("screenshot", {})
        self.assertTrue(shot["png_base64"])
        self.assertEqual(len(page.screenshot_kwargs["mask"]), 1)
        self.assertEqual(page.screenshot_kwargs["mask_color"], "#000000")
        filled = controller.call(
            "fill", {"label": "Password", "value": SECRET}
        )
        self.assertEqual(filled, {"ok": True, "chars": len(SECRET)})

    def test_screenshot_refuses_unmasked_sensitive_field(self):
        controller, factory = self.make_controller()
        factory.page.sensitive_count = 1
        factory.page.screenshot = lambda full_page=False: b"image"
        with self.assertRaises((RuntimeError, PermissionError, ValueError)):
            controller.call("screenshot", {})

    def test_bounds_validation(self):
        controller, _factory = self.make_controller()
        cases = [
            ("click", {"x": -1, "y": 0}),
            ("click", {"x": 99999, "y": 0}),
            ("click", {"text": "Go", "button": "side"}),
            ("click", {"text": "Go", "count": 4}),
            ("elements", {"limit": 0}),
            ("elements", {"limit": 1001}),
            ("screenshot", {"format": "gif"}),
            ("screenshot", {"quality": 0}),
            ("wait", {"seconds": float("nan")}),
            ("wait", {"seconds": 61}),
            ("scroll", {"delta_y": float("inf")}),
            ("key", {"keys": "Enter\nx"}),
            ("fill", {"label": "Name", "value": "x" * 100001}),
            ("drag", {"start_x": 0, "start_y": 0}),
            ("select_tab", {"index": 99}),
            ("wait_for", {"selector": "#x", "state": "ready"}),
            ("wait_for", {"selector": "#x", "timeout_ms": -1}),
            ("evaluate", {"approved": True, "script": "x" * 50001}),
            ("navigate", {"url": "example.com", "wait_until": "soon"}),
            ("hover", {"x": 10}),
            ("check", {"selector": "#x", "checked": "yes"}),
        ]
        for action, payload in cases:
            with self.subTest(action=action, payload=str(payload)[:60]):
                with self.assertRaises((RuntimeError, ValueError)):
                    controller.call(action, payload)
        with self.assertRaises(ValueError):
            controller.call("status", {}, timeout=0)
        with self.assertRaises(ValueError):
            BrowserController(queue_size=0)
        with self.assertRaises(ValueError):
            BrowserController(max_tabs=0)

    def test_unknown_action_does_not_start_browser(self):
        factory = FakeFactory()
        controller = BrowserController(playwright_factory=factory)
        with self.assertRaises(ValueError):
            controller.call("launch_missiles", {})
        self.assertEqual(factory.contexts, [])
        self.assertFalse(controller.call("status", {})["running"])

    def test_downloads_default_cancel_and_configured_save_bounds(self):
        controller, factory = self.make_controller()
        download = FakeDownload()
        factory.page.handlers["download"](download)
        self.assertTrue(download.cancelled)
        events = controller.call("events", {})["events"]
        self.assertTrue(any(event["kind"] == "download_blocked" for event in events))

        with tempfile.TemporaryDirectory() as temp:
            download_dir = Path(temp) / "downloads"
            controller2, factory2 = self.make_controller(
                download_dir=download_dir,
                max_download_bytes=1024,
                max_downloads=2,
            )
            saved = FakeDownload(
                filename="../../evil.txt", content=b"hello"
            )
            factory2.page.handlers["download"](saved)
            self.assertFalse(saved.cancelled)
            saved_path = Path(saved.saved_path)
            self.assertEqual(saved_path.parent, download_dir.resolve())
            self.assertEqual(saved_path.read_bytes(), b"hello")
            oversize = FakeDownload(filename="big.bin", content=b"x" * 2048)
            factory2.page.handlers["download"](oversize)
            self.assertFalse(Path(oversize.saved_path).exists())
            third = FakeDownload(filename="third.txt", content=b"hi")
            factory2.page.handlers["download"](third)
            self.assertTrue(third.cancelled)

    def test_popups_and_tab_bounds(self):
        controller, factory = self.make_controller(max_tabs=2)
        allowed = factory.context.emit_popup("https://example.com/popup")
        self.assertFalse(allowed.closed)
        blocked = factory.context.emit_popup("https://example.com/extra")
        self.assertTrue(blocked.closed)
        self.assertEqual(len(factory.context.pages), 2)
        with self.assertRaises((RuntimeError, PermissionError, ValueError)):
            controller.call("new_tab", {"url": "https://example.com/extra"})
        status = controller.call("status", {})
        self.assertEqual(status["popups_blocked"], 1)

        controller2, factory2 = self.make_controller(max_tabs=5)
        private_popup = factory2.context.emit_popup("http://127.0.0.1/private")
        self.assertTrue(private_popup.closed)
        self.assertEqual(len(factory2.context.pages), 1)

    def start_blocking_wait(self, controller, factory):
        factory.page.wait_gate = threading.Event()
        factory.page.wait_started = threading.Event()
        outcome = {}

        def run_wait():
            try:
                outcome["result"] = controller.call(
                    "wait", {"seconds": 1}, timeout=5
                )
            except Exception as exc:
                outcome["error"] = exc

        thread = threading.Thread(target=run_wait, daemon=True)
        thread.start()
        self.assertTrue(factory.page.wait_started.wait(2))
        return thread, outcome

    def test_queue_timeout_cancels_pending_work(self):
        controller, factory = self.make_controller(queue_size=4)
        thread, outcome = self.start_blocking_wait(controller, factory)
        with self.assertRaises(TimeoutError):
            controller.call(
                "navigate", {"url": "https://example.com/cancelled"}, timeout=0.3
            )
        factory.page.wait_gate.set()
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertIn("result", outcome)
        self.assertEqual(factory.page.goto_calls, [])
        self.assertTrue(controller.call("status", {})["running"])

    def test_bounded_queue_rejects_overflow(self):
        controller, factory = self.make_controller(queue_size=2)
        thread, outcome = self.start_blocking_wait(controller, factory)
        pending = []

        def run_status():
            try:
                pending.append(controller.call("status", {}, timeout=5))
            except Exception as exc:
                pending.append(exc)

        workers = [
            threading.Thread(target=run_status, daemon=True) for _ in range(2)
        ]
        for worker in workers:
            worker.start()
        deadline = time.monotonic() + 2
        while controller._queue.qsize() < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(controller._queue.qsize(), 2)
        with self.assertRaises((RuntimeError, PermissionError, ValueError)):
            controller.call("status", {}, timeout=1)
        factory.page.wait_gate.set()
        thread.join(2)
        for worker in workers:
            worker.join(2)
        self.assertIn("result", outcome)
        self.assertEqual(len(pending), 2)
        self.assertTrue(all(isinstance(item, dict) for item in pending))

    def test_close_cancels_pending_and_restart_lifecycle(self):
        controller, factory = self.make_controller(queue_size=4)
        thread, outcome = self.start_blocking_wait(controller, factory)
        pending_outcome = {}

        def run_pending():
            try:
                pending_outcome["result"] = controller.call(
                    "navigate",
                    {"url": "https://example.com/pending"},
                    timeout=5,
                )
            except Exception as exc:
                pending_outcome["error"] = exc

        pending_thread = threading.Thread(target=run_pending, daemon=True)
        pending_thread.start()
        deadline = time.monotonic() + 2
        while controller._queue.qsize() < 1 and time.monotonic() < deadline:
            time.sleep(0.01)
        close_outcome = {}

        def run_close():
            try:
                close_outcome["result"] = controller.close(timeout=5)
            except Exception as exc:
                close_outcome["error"] = exc

        close_thread = threading.Thread(target=run_close, daemon=True)
        close_thread.start()
        pending_thread.join(2)
        self.assertIn("error", pending_outcome)
        factory.page.wait_gate.set()
        thread.join(2)
        close_thread.join(2)
        self.assertIn("result", outcome)
        self.assertEqual(close_outcome["result"], {"ok": True, "running": False})
        self.assertEqual(factory.page.goto_calls, [])
        self.assertFalse(controller.call("status", {})["running"])
        self.assertEqual(controller.close(), {"ok": True, "running": False})
        result = controller.call("navigate", {"url": "example.com"})
        self.assertEqual(result["url"], "https://example.com")
        self.assertTrue(controller.call("status", {})["running"])

    def test_error_messages_and_console_events_do_not_expose_secret(self):
        controller, factory = self.make_controller()
        page = factory.page
        page.sensitive_values = [SECRET]

        class BadLocator(FakeLocator):
            def fill(self, value):
                raise RuntimeError("fill failed for " + value)

        page.get_by_label = lambda label: BadLocator(page, label)
        with self.assertRaises(RuntimeError) as caught:
            controller.call("fill", {"label": "Password", "value": SECRET})
        self.assertNotIn(SECRET, str(caught.exception))
        message = type(
            "Message", (), {"text": SECRET, "type": "log"}
        )()
        page.handlers["console"](message)
        page.sensitive_values = []
        events = controller.call("events", {})
        self.assertNotIn(SECRET, json.dumps(events))

    def test_excess_tabs_closed_and_payload_is_copied(self):
        controller, factory = self.make_controller(max_tabs=2)
        for _ in range(3):
            factory.context.pages.append(FakePage(factory.context))
        self.assertEqual(len(factory.context.pages), 4)
        controller.call("status", {})
        self.assertEqual(len(factory.context.pages), 2)
        payload = {"url": "https://example.com/original"}
        result = controller.call("navigate", payload)
        payload["url"] = "https://example.com/changed"
        self.assertEqual(result["url"], "https://example.com/original")
        with self.assertRaises(ValueError):
            controller.call("status", {1: "bad key"})


if __name__ == "__main__":
    unittest.main()

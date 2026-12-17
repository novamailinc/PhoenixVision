import json
import sys
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from phoenix_console import make_console_handler  # noqa: E402


class ConsoleSecurityTests(unittest.TestCase):
    def setUp(self):
        self.seen = []

        outer = self

        class Bridge(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                outer.seen.append(("GET", self.path))
                body = json.dumps({"ok": True}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                outer.seen.append(
                    ("POST", self.path, self.rfile.read(length)))
                body = json.dumps({"ok": True}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.bridge = ThreadingHTTPServer(("127.0.0.1", 0), Bridge)
        threading.Thread(target=self.bridge.serve_forever,
                         daemon=True).start()
        bridge_url = "http://127.0.0.1:%d" % self.bridge.server_address[1]
        self.console = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            make_console_handler(bridge_url, "engine-token", "csrf-token"))
        threading.Thread(target=self.console.serve_forever,
                         daemon=True).start()
        self.url = "http://127.0.0.1:%d" % self.console.server_address[1]

    def tearDown(self):
        self.console.shutdown()
        self.bridge.shutdown()

    def request(self, path, data=None, headers=None):
        req = urllib.request.Request(
            self.url + path, data=data,
            headers=headers or {},
            method="POST" if data is not None else "GET")
        try:
            with urllib.request.urlopen(req, timeout=5) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def test_cross_origin_arm_refused(self):
        status, _ = self.request(
            "/api/arm", b"{}",
            {"Content-Type": "application/json",
             "Origin": "https://evil.example",
             "X-Phoenix-CSRF": "csrf-token"})
        self.assertEqual(status, 403)
        self.assertEqual(self.seen, [])

    def test_missing_csrf_refused(self):
        status, _ = self.request(
            "/api/arm", b"{}", {"Content-Type": "application/json"})
        self.assertEqual(status, 403)
        self.assertEqual(self.seen, [])

    def test_same_origin_csrf_allowed(self):
        status, _ = self.request(
            "/api/arm", b"{}",
            {"Content-Type": "application/json",
             "Origin": self.url,
             "X-Phoenix-CSRF": "csrf-token"})
        self.assertEqual(status, 200)
        self.assertEqual(self.seen[0][1], "/arm")

    def test_browser_microphone_route_allowed_with_csrf(self):
        status, _ = self.request(
            "/api/microphone/browser", b"{}",
            {"Content-Type": "application/json",
             "Origin": self.url,
             "X-Phoenix-CSRF": "csrf-token"})
        self.assertEqual(status, 200)
        self.assertEqual(self.seen[0][1], "/microphone/browser")

    def test_unknown_route_refused(self):
        status, _ = self.request("/api/token.txt")
        self.assertEqual(status, 404)

    def test_console_html_carries_csrf_and_disarmed(self):
        status, body = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn(b"csrf-token", body)
        self.assertIn(b"DISARMED", body)
        self.assertIn(b"getUserMedia", body)
        self.assertIn(b"enumerateDevices", body)
        self.assertIn(b"micDevice", body)
        self.assertIn(b"micLevel", body)
        self.assertIn(b"micWaveform", body)
        self.assertIn(b"pushWaveform", body)
        self.assertIn(b"waveBar", body)
        self.assertIn(b"/api/microphone/browser", body)


if __name__ == "__main__":
    unittest.main()

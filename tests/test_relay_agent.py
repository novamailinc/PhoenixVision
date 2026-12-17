import asyncio
import importlib.util
import itertools
import json
import time
import unittest
from pathlib import Path


AGENT_PATH = Path(__file__).resolve().parents[1] / "cloudflare" / "agent.py"
SPEC = importlib.util.spec_from_file_location("relay_agent_under_test", AGENT_PATH)
relay_agent = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(relay_agent)


class RelayAgentAllowlistTests(unittest.TestCase):
    def test_exact_console_and_engine_routes_are_allowed(self):
        allowed = (
            ("GET", "/"),
            ("GET", "/api/health"),
            ("GET", "/api/state"),
            ("GET", "/api/frame?format=jpeg&quality=72&max_width=1280"),
            ("GET", "/api/audio_tokens?seconds=2&require_wake=0"),
            ("GET", "/api/transcript_events?limit=50"),
            ("POST", "/api/transcript_ack"),
            ("GET", "/api/agent/state"),
            ("POST", "/api/action"),
            ("POST", "/api/batch"),
            ("POST", "/api/controller/action"),
            ("POST", "/api/frame_pump/start"),
            ("POST", "/api/disarm"),
            ("POST", "/api/stop"),
            ("GET", "/api/settings"),
        )
        for method, path in allowed:
            with self.subTest(method=method, path=path):
                self.assertTrue(relay_agent.is_allowed_route(method, path))
                self.assertEqual(relay_agent.validate_route(method, path), path)

    def test_arm_and_settings_authority_stays_local(self):
        for path in ("/api/arm", "/api/settings"):
            with self.subTest(path=path):
                self.assertFalse(
                    relay_agent.is_allowed_route("POST", path))

    def test_method_must_match_the_exact_path(self):
        refused = (
            ("POST", "/"),
            ("POST", "/api/health"),
            ("GET", "/api/action"),
            ("DELETE", "/api/state"),
            ("PUT", "/api/settings"),
            ("get", "/api/health"),
            ("post", "/api/action"),
        )
        for method, path in refused:
            with self.subTest(method=method, path=path):
                self.assertFalse(relay_agent.is_allowed_route(method, path))

    def test_unknown_and_near_miss_paths_are_refused(self):
        refused = (
            ("GET", "/health"),
            ("POST", "/action"),
            ("GET", "/api"),
            ("GET", "/api/"),
            ("GET", "/api/health/"),
            ("GET", "/api/health/extra"),
            ("GET", "/api/healthcheck"),
            ("POST", "/api/action/extra"),
            ("GET", "/api/unknown"),
            ("GET", "/api/stream"),
            ("GET", "/api/voice_stream"),
            ("GET", "/api/visual_stream"),
            ("GET", "/api/audio_stream"),
        )
        for method, path in refused:
            with self.subTest(method=method, path=path):
                self.assertFalse(relay_agent.is_allowed_route(method, path))

    def test_traversal_and_encoded_paths_are_refused(self):
        refused = (
            "/api/../api/health",
            "/api/%2e%2e/api/health",
            "/api%2fhealth",
            "/api%5chealth",
            "/api\\health",
            "//api/health",
            "api/health",
            "",
            " /api/health",
            "/api/health ",
            "/api/health#fragment",
        )
        for path in refused:
            with self.subTest(path=path):
                self.assertFalse(relay_agent.is_allowed_route("GET", path))

    def test_absolute_urls_are_refused(self):
        refused = (
            "http://127.0.0.1:8765/health",
            "https://example.com/api/health",
            "//example.com/api/health",
        )
        for path in refused:
            with self.subTest(path=path):
                self.assertFalse(relay_agent.is_allowed_route("GET", path))

    def test_query_credentials_are_refused(self):
        refused = (
            "/api/health?token=secret",
            "/api/health?access_token=secret",
            "/api/health?gate=secret",
            "/api/health?authorization=secret",
            "/api/health?api_key=secret",
            "/api/health?TOKEN=secret",
        )
        for path in refused:
            with self.subTest(path=path):
                self.assertFalse(relay_agent.is_allowed_route("GET", path))

    def test_ordinary_query_values_are_preserved(self):
        path = "/api/find?name=Save&control_type=Button"
        self.assertEqual(relay_agent.validate_route("GET", path), path)

    def test_non_text_method_or_path_is_refused(self):
        self.assertFalse(relay_agent.is_allowed_route(None, "/api/health"))
        self.assertFalse(relay_agent.is_allowed_route("GET", None))
        self.assertFalse(relay_agent.is_allowed_route("GET", 123))


class RelaySenderTests(unittest.IsolatedAsyncioTestCase):
    async def test_control_and_audio_beat_frame_latest_only(self):
        sent = []
        gate = asyncio.Event()

        class Socket:
            async def send(self, text):
                if not sent:
                    await gate.wait()
                sent.append(json.loads(text))

        counters = relay_agent.RelayCounters()
        sender = relay_agent.RelaySender(Socket(), counters)
        await sender.start()
        try:
            await sender.send_json(
                {"type": "frame", "sequence": 1},
                priority=sender.FRAME, stream_kind="frame")
            await asyncio.sleep(0.02)
            await sender.send_json(
                {"type": "frame", "sequence": 2},
                priority=sender.FRAME, stream_kind="frame")
            await sender.send_json(
                {"type": "frame", "sequence": 3},
                priority=sender.FRAME, stream_kind="frame")
            await sender.send_json(
                {"type": "audio_tokens", "sequence": 1},
                priority=sender.AUDIO, stream_kind="audio")
            await sender.send_json(
                {"id": "control", "status": 200},
                priority=sender.CONTROL)
            gate.set()
            await asyncio.wait_for(sender.queue.join(), timeout=2)
        finally:
            await sender.close()
        self.assertEqual(
            [item.get("id") or item.get("type") for item in sent],
            ["frame", "control", "audio_tokens", "frame"])
        self.assertEqual(sent[-1]["sequence"], 3)
        self.assertEqual(counters.values["frame_dropped_obsolete"], 1)
        self.assertEqual(counters.values["frame_sent"], 2)
        self.assertEqual(counters.values["control_sent"], 1)

    async def test_newest_frame_survives_a_long_stall(self):
        sent = []
        gate = asyncio.Event()

        class Socket:
            async def send(self, text):
                if not sent:
                    await gate.wait()
                sent.append(json.loads(text))

        counters = relay_agent.RelayCounters()
        sender = relay_agent.RelaySender(Socket(), counters)
        await sender.start()
        try:
            for sequence in range(1, 201):
                await sender.send_json(
                    {"type": "frame", "sequence": sequence},
                    priority=sender.FRAME, stream_kind="frame")
                await asyncio.sleep(0)
            # One pending slot only, however long the stall lasts.
            self.assertEqual(sender.queue.qsize(), 1)
            gate.set()
            await asyncio.wait_for(sender.queue.join(), timeout=2)
        finally:
            await sender.close()
        self.assertEqual(
            [item["sequence"] for item in sent], [1, 200])
        self.assertEqual(counters.values["frame_dropped_obsolete"], 198)
        self.assertEqual(counters.values["frame_sent"], 2)

    async def test_send_stall_raises_for_reconnect(self):
        class Socket:
            async def send(self, _text):
                await asyncio.sleep(10)

        counters = relay_agent.RelayCounters()
        sender = relay_agent.RelaySender(
            Socket(), counters, send_timeout=0.01)
        await sender.start()
        try:
            await sender.send_json(
                {"type": "frame", "sequence": 1},
                priority=sender.FRAME, stream_kind="frame")
            with self.assertRaises(RuntimeError):
                await asyncio.wait_for(sender.worker_task, timeout=2)
        finally:
            await sender.close()
        self.assertEqual(counters.values["frame_send_stalls"], 1)

    async def test_frame_timestamp_is_capture_completion(self):
        sent = []

        class Socket:
            async def send(self, text):
                sent.append(json.loads(text))

        def slow_request(*_args):
            time.sleep(0.05)
            return 200, b"jpeg", "image/jpeg"

        original = relay_agent.http_request
        relay_agent.http_request = slow_request
        counters = relay_agent.RelayCounters()
        sender = relay_agent.RelaySender(Socket(), counters)
        await sender.start()
        task = asyncio.create_task(relay_agent.frame_loop(
            sender, "http://127.0.0.1:8765", {},
            itertools.count(1), counters, request_timeout=1))
        try:
            deadline = time.time() + 2
            while not sent and time.time() < deadline:
                await asyncio.sleep(0.01)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await sender.close()
            relay_agent.http_request = original
        self.assertTrue(sent)
        self.assertGreaterEqual(sent[0]["capture_duration_ms"], 40)
        self.assertEqual(sent[0]["captured_at_ms"],
                         sent[0]["capture_completed_at_ms"])
        self.assertLess(abs(time.time() * 1000 -
                            sent[0]["captured_at_ms"]), 1000)


class RelayCsrfTests(unittest.IsolatedAsyncioTestCase):
    async def test_post_carries_local_console_csrf(self):
        sent=[]; calls=[]
        class Sender:
            CONTROL=0
            async def send_json(self,payload,priority=None): sent.append(payload)
        def fake_http(url,method='GET',data=None,headers=None,timeout=25):
            calls.append((url,method,dict(headers or {})))
            if url.endswith('/'):
                return 200,b'<meta name="csrf" content="local-token">','text/html'
            return 200,b'{"ok":true}','application/json'
        original=relay_agent.http_request; relay_agent.http_request=fake_http
        relay_agent._CSRF_CACHE.clear()
        try:
            await relay_agent.handle_request(Sender(),'http://127.0.0.1:8766',{'id':'csrf one','method':'POST','path':'/api/disarm','body':'{}','content_type':'application/json'},asyncio.Semaphore(1))
        finally:
            relay_agent.http_request=original; relay_agent._CSRF_CACHE.clear()
        self.assertEqual(sent[0]['status'],200)
        self.assertEqual(calls[-1][2]['X-Phoenix-CSRF'],'local-token')

    async def test_csrf_rotation_refreshes_once(self):
        sent=[]; posts=0; pages=0
        class Sender:
            CONTROL=0
            async def send_json(self,payload,priority=None): sent.append(payload)
        def fake_http(url,method='GET',data=None,headers=None,timeout=25):
            nonlocal posts,pages
            if url.endswith('/'):
                pages+=1;return 200,('<meta name="csrf" content="token-%d">'%pages).encode(),'text/html'
            posts+=1
            if posts==1:return 403,b'{"ok":false,"error":"csrf refused"}','application/json'
            return 200,b'{"ok":true}','application/json'
        original=relay_agent.http_request; relay_agent.http_request=fake_http
        relay_agent._CSRF_CACHE.clear()
        try:
            await relay_agent.handle_request(Sender(),'http://127.0.0.1:8766',{'id':'csrf two','method':'POST','path':'/api/action','body':'{"type":"move","x":1,"y":2}','content_type':'application/json'},asyncio.Semaphore(1))
        finally:
            relay_agent.http_request=original; relay_agent._CSRF_CACHE.clear()
        self.assertEqual(sent[0]['status'],200);self.assertEqual(posts,2);self.assertEqual(pages,2)

    async def test_duplicate_relay_request_returns_record(self):
        sent=[]; posts=0
        class Sender:
            CONTROL=0
            async def send_json(self,payload,priority=None): sent.append(payload)
        def fake_http(url,method='GET',data=None,headers=None,timeout=25):
            nonlocal posts
            if url.endswith('/'):
                return 200,b'<meta name="csrf" content="local-token">','text/html'
            posts+=1
            return 200,b'{"ok":true}','application/json'
        original=relay_agent.http_request; relay_agent.http_request=fake_http
        relay_agent._CSRF_CACHE.clear()
        relay_agent._EXECUTED_REQUESTS.clear()
        relay_agent._EXECUTED_REQUEST_ORDER.clear()
        message={'id':'duplicate command','method':'POST',
                 'path':'/api/action',
                 'body':'{"type":"click","x":1,"y":2}',
                 'content_type':'application/json'}
        try:
            await relay_agent.handle_request(
                Sender(),'http://127.0.0.1:8766',message,
                asyncio.Semaphore(1))
            await relay_agent.handle_request(
                Sender(),'http://127.0.0.1:8766',message,
                asyncio.Semaphore(1))
            changed=dict(message)
            changed['body']='{"type":"click","x":9,"y":9}'
            await relay_agent.handle_request(
                Sender(),'http://127.0.0.1:8766',changed,
                asyncio.Semaphore(1))
        finally:
            relay_agent.http_request=original
            relay_agent._CSRF_CACHE.clear()
            relay_agent._EXECUTED_REQUESTS.clear()
            relay_agent._EXECUTED_REQUEST_ORDER.clear()
        self.assertEqual(posts,1)
        self.assertEqual([item['status'] for item in sent],
                         [200,200,409])


if __name__ == "__main__":
    unittest.main()

class RelayTranscriptTests(unittest.IsolatedAsyncioTestCase):
    async def test_transcript_events_relay_in_order_and_ack_advances(self):
        sent = []

        class Socket:
            async def send(self, text):
                sent.append(json.loads(text))

        events = [
            {"event_id": "one", "sequence": 1, "kind": "partial",
             "text": "open the"},
            {"event_id": "two", "sequence": 2, "kind": "final",
             "text": "open the browser"},
        ]
        calls = []

        def fake_request(url, method="GET", data=None, headers=None,
                         timeout=25):
            calls.append((method, url, data))
            if url.endswith("/transcript_events?limit=50"):
                return 200, json.dumps({"events": events}).encode(), \
                    "application/json"
            return 200, b'{"ok": true}', "application/json"

        original = relay_agent.http_request
        relay_agent.http_request = fake_request
        counters = relay_agent.RelayCounters()
        sender = relay_agent.RelaySender(Socket(), counters)
        await sender.start()
        task = asyncio.create_task(relay_agent.transcript_loop(
            sender, "http://127.0.0.1:8765", {}, counters,
            poll_seconds=0.01, resend_seconds=60))
        try:
            deadline = time.time() + 2
            while len(sent) < 2 and time.time() < deadline:
                await asyncio.sleep(0.01)
            # A second poll must not resend events awaiting ack.
            await asyncio.sleep(0.05)
            self.assertEqual(len(sent), 2)
            self.assertEqual(
                [item["event"]["kind"] for item in sent],
                ["partial", "final"])
            self.assertTrue(all(
                item["type"] == "transcript_event" for item in sent))
            acked = await relay_agent.handle_transcript_ack(
                {"type": "transcript_ack", "sequence": 2,
                 "relay_sequence": 7, "event_id": "two"},
                "http://127.0.0.1:8765", {}, counters)
            self.assertTrue(acked)
            posts = [call for call in calls if call[0] == "POST"]
            self.assertEqual(len(posts), 1)
            self.assertTrue(posts[0][1].endswith("/transcript_ack"))
            self.assertEqual(json.loads(posts[0][2]), {
                "sequence": 2, "relay_sequence": 7,
                "event_id": "two"})
            self.assertEqual(counters.values["transcript_sent"], 2)
            self.assertEqual(counters.values["transcript_acked"], 1)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await sender.close()
            relay_agent.http_request = original


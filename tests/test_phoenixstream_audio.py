import base64
import json
import math
import sys
import threading
import time
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "engine"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from phoenixstream import (
    AdaptiveController,
    EncoderProbe,
    LatestFrameBuffer,
    ReconnectPolicy,
    TemporalTracker,
    VisualStreamEngine,
    crop_point_to_screen,
    plan_crop,
    redact_rgba,
)
from phoenixaudio import (
    EarlyActionPlanner,
    IncrementalIntent,
    StreamedAudioEngine,
    VoiceActivityDetector,
    stable_prefix,
    acoustic_features_pcm16,
)
from phoenixvision import BridgeState, make_handler
from mock_backend import MockBackend


def solid(width, height, rgba):
    return bytes(rgba) * (width * height)


def pcm_tone(seconds=0.2, amplitude=0.4, rate=16000):
    out = bytearray()
    for index in range(int(seconds * rate)):
        value = int(math.sin(2 * math.pi * 440 * index / rate) * amplitude * 32767)
        out.extend(value.to_bytes(2, "little", signed=True))
    return bytes(out)


class VisualStreamTests(unittest.TestCase):
    def test_context_stream_deduplicates_and_reports_age_sequence(self):
        engine = VisualStreamEngine(heartbeat_seconds=60)
        frame = solid(320, 200, (20, 40, 60, 255))
        first = engine.ingest(0, 0, 320, 200, frame, context_width=160)
        second = engine.ingest(0, 0, 320, 200, frame, context_width=160)
        self.assertIsNotNone(first)
        self.assertIsNone(second)
        self.assertEqual(first.sequence, 1)
        self.assertEqual(first.width, 160)
        self.assertGreaterEqual(first.age_ms(), 0)
        state = engine.state()
        self.assertEqual(state["frames_deduplicated"], 1)
        self.assertGreater(state["bytes_saved"], 0)

    def test_change_detection_regions(self):
        engine = VisualStreamEngine(heartbeat_seconds=60)
        engine.ingest(0, 0, 320, 200, solid(320, 200, (0, 0, 0, 255)))
        changed = bytearray(solid(320, 200, (0, 0, 0, 255)))
        for y in range(0, 40):
            for x in range(0, 40):
                offset = (y * 320 + x) * 4
                changed[offset : offset + 4] = bytes((255, 255, 255, 255))
        packet = engine.ingest(0, 0, 320, 200, bytes(changed))
        self.assertTrue(packet.changed)
        self.assertTrue(packet.regions)

    def test_adaptive_ladder_steps_down_and_up_with_hysteresis(self):
        controller = AdaptiveController(start_index=3)
        down = controller.observe(encode_ms=90, frame_bytes=90000, consumer_lag=5, age_ms=400)
        self.assertEqual(down["ladder_index"], 2)
        for _ in range(12):
            up = controller.observe(encode_ms=5, frame_bytes=20000, consumer_lag=0, age_ms=20)
        self.assertEqual(up["ladder_index"], 3)

    def test_temporal_before_transition_result(self):
        tracker = TemporalTracker(settle_seconds=0.01)
        tracker.mark("click subject", 5)
        self.assertEqual(tracker.classify(5, False)[0], "before")
        self.assertEqual(tracker.classify(6, True)[0], "transition")
        time.sleep(0.02)
        phase, action = tracker.classify(7, False)
        self.assertEqual(phase, "result")
        self.assertEqual(action, "click subject")
        self.assertEqual([item["phase"] for item in tracker.timeline], ["before", "transition", "result"])

    def test_crop_plan_clamps_and_maps_point(self):
        crop = plan_crop(0, 0, 1920, 1080, center_x=10, center_y=10, crop_width=480, crop_height=320)
        self.assertEqual((crop["left"], crop["top"]), (0, 0))
        point = crop_point_to_screen(crop, 480, 320, 240, 160)
        self.assertEqual(point, {"x": 240, "y": 160})
        with self.assertRaises(ValueError):
            plan_crop(0, 0, 100, 100, rect={"left": 90, "top": 90, "right": 80, "bottom": 95})

    def test_high_resolution_crop_packet_not_downscaled(self):
        engine = VisualStreamEngine()
        crop = plan_crop(0, 0, 800, 600, center_x=400, center_y=300, crop_width=400, crop_height=300)
        packet = engine.crop_packet(0, 0, 800, 600, solid(800, 600, (9, 9, 9, 255)), crop)
        self.assertEqual((packet.width, packet.height), (400, 300))
        self.assertEqual(packet.phase, "crop")

    def test_privacy_redaction_and_blocked_rectangles(self):
        rgba, applied = redact_rgba(0, 0, 10, 10, solid(10, 10, (255, 255, 255, 255)),
                                     [{"left": 0, "top": 0, "right": 5, "bottom": 5}])
        self.assertEqual(applied, 1)
        self.assertEqual(rgba[0:3], bytes((8, 10, 14)))
        self.assertEqual(rgba[(9 * 10 + 9) * 4 : (9 * 10 + 9) * 4 + 3], bytes((255, 255, 255)))

    def test_backpressure_drops_stale_and_reconnect_reports_gap(self):
        engine = VisualStreamEngine(heartbeat_seconds=0)
        buffer = LatestFrameBuffer(capacity=2)
        for value in range(5):
            packet = engine.ingest(0, 0, 64, 64, solid(64, 64, (value * 40, 0, 0, 255)), force=True)
            buffer.put(packet)
        self.assertEqual(buffer.state()["dropped_stale"], 3)
        self.assertEqual(buffer.latest().sequence, 5)
        policy = ReconnectPolicy()
        policy.observe(5)
        result = policy.observe(9)
        self.assertEqual(result["missed"], 3)
        self.assertLess(policy.delay(), 1)

    def test_encoder_fallback_is_honest(self):
        probe = EncoderProbe(ffmpeg_path="")
        data, image_format, encoder = probe.encode(64, 64, solid(64, 64, (1, 2, 3, 255)))
        self.assertTrue(data)
        self.assertEqual(encoder, "software")
        self.assertIn(image_format, ("jpeg", "png"))
        self.assertEqual(probe.state()["hardware_available"], [])

    def test_bad_buffer_rejected(self):
        engine = VisualStreamEngine()
        with self.assertRaises(ValueError):
            engine.ingest(0, 0, 10, 10, b"short")


class AudioStreamTests(unittest.TestCase):
    def test_voice_activity_start_end_and_noise_floor(self):
        vad = VoiceActivityDetector(hangover_frames=2)
        self.assertEqual(vad.feed(0.001)["event"], "")
        self.assertEqual(vad.feed(0.2)["event"], "speech_start")
        self.assertEqual(vad.feed(0.001)["event"], "")
        self.assertEqual(vad.feed(0.001)["event"], "speech_end")

    def test_acoustic_features_stream_with_voice_marks(self):
        features = acoustic_features_pcm16(pcm_tone(0.2))
        self.assertGreaterEqual(len(features), 9)
        self.assertTrue(any(feature["voice_active"] for feature in features))
        self.assertEqual(features[1]["sequence"], 1)

    def test_stable_prefix_survives_revision(self):
        self.assertEqual(stable_prefix("open my browser go", "open my browser go to github"), "open my browser go")
        self.assertEqual(stable_prefix("open my browser", "close my browser"), "")

    def test_partial_intent_early_plan_before_sentence_ends(self):
        engine = StreamedAudioEngine(mode="drive")
        events = []
        events += engine.feed_transcript("open my browser", partial=True)
        events += engine.feed_transcript("open my browser go to github", partial=True)
        events += engine.feed_transcript("open my browser go to github find my agt repository and", partial=True)
        plans = [event for event in events if event.get("event") == "early_plan"]
        self.assertTrue(plans)
        self.assertTrue(any(event.get("executable_now") for event in plans))
        actions = [step["action"] for step in plans[-1]["plan"]["steps"]]
        self.assertIn("open", actions)

    def test_direction_change_cancels_and_supersedes(self):
        engine = StreamedAudioEngine(mode="drive")
        engine.feed_transcript("open my browser go to github", partial=True)
        events = engine.feed_transcript("no wait instead open photoshop", partial=True)
        self.assertTrue(any(event.get("event") == "plan_superseded" for event in events))
        self.assertEqual(engine.state()["planner"]["cancellations"], 1)

    def test_stop_phrase_cancels_in_every_mode(self):
        for mode in EarlyActionPlanner.MODES:
            engine = StreamedAudioEngine(mode=mode)
            engine.feed_transcript("open my browser", partial=True)
            events = engine.feed_transcript("stop phoenix", partial=False)
            self.assertTrue(any(event.get("event") == "stop" for event in events), mode)

    def test_mode_gating_guide_never_executes_risky_waits(self):
        guide = StreamedAudioEngine(mode="guide")
        events = guide.feed_transcript("open my browser delete the file", partial=False)
        plan = [event for event in events if event.get("event") == "final_plan"][0]
        self.assertFalse(plan["executable_now"])
        drive = StreamedAudioEngine(mode="drive")
        events = drive.feed_transcript("open my browser delete the file", partial=True)
        plan = [event for event in events if event.get("event") == "early_plan"][0]
        ready_actions = [step["action"] for step in plan["ready_steps"]]
        self.assertIn("open", ready_actions)
        self.assertNotIn("delete", ready_actions)

    def test_barge_in_mute_and_wake(self):
        engine = StreamedAudioEngine(mode="drive", require_wake=True)
        ignored = engine.feed_transcript("open my browser", partial=True)
        self.assertTrue(any(event.get("event") == "ignored_before_wake" for event in ignored))
        woke = engine.feed_transcript("phoenix open my browser", partial=True)
        self.assertTrue(any(event.get("event") == "wake" for event in woke))
        engine.set_speaking_output(True)
        events = engine.feed_pcm(pcm_tone(0.1))
        self.assertTrue(any(event.get("event") == "barge_in" for event in events))
        engine.set_muted(True)
        self.assertEqual(engine.feed_transcript("open chrome", partial=True)[0]["event"], "muted")
        self.assertEqual(engine.feed_pcm(pcm_tone(0.05))[0]["event"], "muted")

    def test_intent_confidence_and_risk(self):
        intent = IncrementalIntent().feed("delete the image file", partial=False)
        self.assertTrue(intent.risky)
        self.assertGreater(intent.confidence, 0.5)


class BridgeIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.state = BridgeState(backend=MockBackend(), token="testtoken")
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.state))
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def call(self, method, path, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(
            "http://127.0.0.1:%d%s" % (self.port, path),
            data=data,
            method=method,
            headers={"Authorization": "Bearer testtoken", "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, response.read()

    def test_visual_and_audio_endpoints(self):
        status, _body = self.call("POST", "/arm", {"minutes": 5, "reason": "test", "scope": "full", "full_takeover": True})
        self.assertEqual(status, 200)
        status, body = self.call("GET", "/visual_state")
        payload = json.loads(body)
        self.assertIn("visual_stream", payload)
        self.assertIn("audio_stream", payload)
        status, body = self.call("POST", "/visual_crop", {"center_x": 640, "center_y": 360, "crop_width": 320, "crop_height": 200, "point_x": 160, "point_y": 100})
        payload = json.loads(body)
        self.assertEqual(payload["metadata"]["phase"], "crop")
        self.assertTrue(base64.b64decode(payload["image_base64"]))
        self.assertIn("screen_point", payload)
        status, body = self.call("POST", "/intent", {"text": "open my browser go to github", "partial": True})
        payload = json.loads(body)
        self.assertTrue(any(event.get("event") == "early_plan" for event in payload["events"]))
        status, body = self.call("POST", "/plan_cancel", {"reason": "test cancel"})
        self.assertTrue(json.loads(body)["ok"])
        status, body = self.call("GET", "/visual_stream?seconds=1&fps=10")
        lines = [json.loads(line) for line in body.decode().splitlines() if line.strip()]
        self.assertTrue(any(line.get("event") == "frame" for line in lines))
        frame = [line for line in lines if line.get("event") == "frame"][0]
        self.assertIn("sequence", frame["metadata"])
        self.assertIn("age_ms", frame["metadata"])
        self.assertIn("phase", frame["metadata"])


if __name__ == "__main__":
    unittest.main()

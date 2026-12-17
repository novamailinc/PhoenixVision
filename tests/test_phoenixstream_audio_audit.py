import io
import math
import struct
import sys
import threading
import time
import unittest
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))

from phoenixstream import (  # noqa: E402
    AdaptiveController,
    CompositeAssembler,
    EncoderProbe,
    FramePacket,
    LatestFrameBuffer,
    TemporalTracker,
    VisualStreamEngine,
    crop_point_to_screen,
    resize_rgba,
)
from phoenixaudio import (  # noqa: E402
    AudioFormat,
    BoundedAudioBuffer,
    EarlyActionPlanner,
    EchoCanceller,
    IncrementalIntent,
    MicrophoneCapture,
    PcmChunk,
    PlaybackStream,
    StreamedAudioEngine,
    resample_pcm16,
)


def solid(width, height, rgba):
    return bytes(rgba) * (width * height)


def packet(sequence, size=10):
    return FramePacket(
        sequence=sequence,
        captured_monotonic=time.monotonic(),
        captured_epoch=time.time(),
        width=8,
        height=8,
        source_width=8,
        source_height=8,
        image_format="jpeg",
        encoder="software",
        data=b"x" * size,
        sha256="x",
        changed=True,
        regions=[],
    )


def tone(seconds=0.05, rate=16000):
    out = bytearray()
    for index in range(int(seconds * rate)):
        value = int(math.sin(2 * math.pi * 440 * index / rate) * 12000)
        out.extend(value.to_bytes(2, "little", signed=True))
    return bytes(out)


class StreamAuditTests(unittest.TestCase):
    def test_latest_packet_wins_and_byte_bound_evicts(self):
        buffer = LatestFrameBuffer(capacity=10, max_bytes=25)
        for sequence in range(1, 6):
            buffer.put(packet(sequence, size=10))
        state = buffer.state()
        self.assertLessEqual(state["buffered_bytes"], 25)
        self.assertEqual(buffer.next_after(0, timeout=0).sequence, 5)
        self.assertEqual(buffer.lag(), 0)
        buffer.put(packet(6, size=10))
        self.assertEqual(buffer.latest().sequence, 6)
        self.assertEqual(buffer.lag(), 0)
        self.assertFalse(buffer.put(packet(3, size=10)))

    def test_adaptation_is_byte_aware(self):
        controller = AdaptiveController(start_index=5)
        result = controller.observe(
            encode_ms=2, frame_bytes=300000, consumer_lag=0, age_ms=5)
        self.assertEqual(result["ladder_index"], 4)
        self.assertIn("byte", result["reason"])
        self.assertGreater(result["projected_bytes_per_second"], 4000000)
        small = AdaptiveController(start_index=2)
        for _ in range(12):
            result = small.observe(
                encode_ms=2, frame_bytes=200000, consumer_lag=0, age_ms=5)
        self.assertEqual(result["ladder_index"], 1)

    def test_encoder_bounds_and_odd_dimensions_keep_every_pixel(self):
        probe = EncoderProbe(ffmpeg_path="")
        probe._available = ["h264_nvenc"]
        calls = []
        probe._encode_hardware = lambda *args: calls.append(args) or b"hw"
        data, image_format, encoder = probe.encode(
            63, 65, solid(63, 65, (10, 20, 30, 255)), prefer_hardware=True)
        self.assertEqual(calls, [])
        self.assertEqual(encoder, "software")
        from PIL import Image
        image = Image.open(io.BytesIO(data))
        self.assertEqual(image.size, (63, 65))
        data, image_format, encoder = probe.encode(
            64, 64, solid(64, 64, (10, 20, 30, 255)), prefer_hardware=True)
        self.assertEqual((image_format, encoder), ("h264", "h264_nvenc"))
        with self.assertRaises(ValueError):
            probe.encode(0, 64, b"")
        with self.assertRaises(ValueError):
            probe.encode(64, 64, b"short")
        with self.assertRaises(ValueError):
            probe.encode(64, 64, solid(64, 64, (0, 0, 0, 255)),
                         quality=float("nan"))
        with self.assertRaises(ValueError):
            resize_rgba(64, 64, solid(64, 64, (0, 0, 0, 255)), 32,
                        pixel_format="RGB")
        width, height, swapped = resize_rgba(
            3, 2, bytes((1, 2, 3, 255)) * 6, 3, pixel_format="BGRA")
        self.assertEqual((width, height), (3, 2))
        self.assertEqual(swapped[:4], bytes((3, 2, 1, 255)))

    def test_damage_shadow_commits_only_after_encode(self):
        engine = VisualStreamEngine()
        frame = solid(480, 270, (20, 20, 20, 255))
        engine.ingest(0, 0, 480, 270, frame, force=True,
                      composite_base=True)
        changed = bytearray(frame)
        for y in range(10, 160):
            for x in range(10, 310):
                offset = (y * 480 + x) * 4
                changed[offset:offset + 4] = bytes((220, 40, 40, 255))
        shadow_before = bytes(engine._shadow)
        sequence_before = engine.sequence
        composite_before = engine.composite_sequence
        real_encode = engine.encoder.encode
        calls = {"count": 0}

        def flaky(*args, **kwargs):
            calls["count"] += 1
            if calls["count"] == 2:
                raise RuntimeError("encode exploded")
            return real_encode(*args, **kwargs)

        engine.encoder.encode = flaky
        packets = engine.ingest_damage_tiles(
            0, 0, 480, 270, bytes(changed),
            [{"x": 10, "y": 10, "width": 300, "height": 150}],
            tile_width=240, tile_height=135)
        self.assertEqual(packets, [])
        self.assertEqual(bytes(engine._shadow), shadow_before)
        self.assertEqual(engine.sequence, sequence_before)
        self.assertEqual(engine.composite_sequence, composite_before)
        self.assertEqual(engine.tile_batches_sent, 0)
        self.assertFalse(engine.needs_resync)
        engine.encoder.encode = real_encode
        packets = engine.ingest_damage_tiles(
            0, 0, 480, 270, bytes(changed),
            [{"x": 10, "y": 10, "width": 300, "height": 150}],
            tile_width=240, tile_height=135)
        self.assertTrue(packets)
        self.assertEqual(engine.composite_sequence, composite_before + 1)

    def test_overlapping_damage_uses_union_coverage(self):
        engine = VisualStreamEngine()
        frame = solid(480, 270, (20, 20, 20, 255))
        engine.ingest(0, 0, 480, 270, frame, force=True,
                      composite_base=True)
        changed = bytearray(frame)
        for y in range(10, 110):
            for x in range(10, 210):
                offset = (y * 480 + x) * 4
                changed[offset:offset + 4] = bytes((40, 220, 40, 255))
        rect = {"x": 10, "y": 10, "width": 200, "height": 100}
        packets = engine.ingest_damage_tiles(
            0, 0, 480, 270, bytes(changed), [dict(rect) for _ in range(20)])
        self.assertTrue(packets)

    def test_origin_paste_and_monotonic_replay_guard(self):
        engine = VisualStreamEngine()
        assembler = CompositeAssembler()
        frame = solid(480, 270, (20, 20, 30, 255))
        base = engine.ingest(1000, 500, 480, 270, frame, force=True,
                             composite_base=True, quality=95)
        self.assertEqual(
            assembler.feed(base.metadata(), base.data)["status"],
            "published")
        self.assertEqual(assembler.feed(base.metadata(), base.data)["status"],
                         "stale")
        changed = bytearray(frame)
        for y in range(0, 80):
            for x in range(0, 120):
                offset = (y * 480 + x) * 4
                changed[offset:offset + 4] = bytes((240, 30, 30, 255))
        packets = engine.ingest_damage_tiles(
            1000, 500, 480, 270, bytes(changed),
            [{"left": 1000, "top": 500, "right": 1120, "bottom": 580}],
            quality=95)
        self.assertTrue(packets)
        stale = packets[0].metadata()
        stale["captured_monotonic_ns"] = 1
        self.assertEqual(assembler.feed(stale, packets[0].data)["status"],
                         "stale")
        result = None
        for item in packets:
            result = assembler.feed(item.metadata(), item.data)
        self.assertEqual(result["status"], "published")
        red, green, blue = assembler.image.getpixel((10, 10))
        self.assertGreater(red, 180)
        self.assertLess(green, 90)
        self.assertEqual(assembler.state()["origin_x"], 1000)

    def test_bounded_pending_and_decode_pixel_limit(self):
        engine = VisualStreamEngine()
        frame = solid(480, 270, (20, 20, 20, 255))
        base = engine.ingest(0, 0, 480, 270, frame, force=True,
                             composite_base=True)
        assembler = CompositeAssembler(max_pending_batches=2,
                                       max_pending_bytes=100)
        assembler.feed(base.metadata(), base.data)
        changed = bytearray(frame)
        changed[0:4] = bytes((255, 255, 255, 255))
        packets = engine.ingest_damage_tiles(
            0, 0, 480, 270, bytes(changed),
            [{"x": 0, "y": 0, "width": 40, "height": 40}])
        result = assembler.feed(packets[0].metadata(), packets[0].data)
        self.assertEqual(result["status"], "invalid")
        self.assertIn("pending", result["reason"])

        assembler = CompositeAssembler()
        assembler.feed(base.metadata(), base.data)
        metadata = packets[0].metadata()
        metadata["tile_count"] = 100000
        result = assembler.feed(metadata, packets[0].data)
        self.assertEqual(result["status"], "invalid")

        def chunk(kind, data):
            return (struct.pack(">I", len(data)) + kind + data
                    + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

        header = struct.pack(">IIBBBBB", 8000, 8000, 8, 6, 0, 0, 0)
        bomb = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
                + chunk(b"IEND", b""))
        metadata = base.metadata()
        metadata["sequence"] += 10
        metadata["base_sequence"] = metadata["sequence"]
        metadata["composite_generation"] += 1
        metadata["composite_sequence"] += 10
        result = assembler.feed(metadata, bomb)
        self.assertEqual(result["status"], "invalid")
        self.assertIn("pixel", result["reason"])

    def test_ingest_monotonic_stamp_and_crop_bounds(self):
        engine = VisualStreamEngine(heartbeat_seconds=0)
        frame = solid(64, 64, (10, 10, 10, 255))
        first = engine.ingest(0, 0, 64, 64, frame, force=True,
                              captured_monotonic=10.0)
        second = engine.ingest(0, 0, 64, 64, frame, force=True,
                               captured_monotonic=5.0)
        self.assertGreaterEqual(second.captured_monotonic,
                                first.captured_monotonic)
        third = engine.ingest(0, 0, 64, 64, frame, force=True,
                              captured_monotonic=time.monotonic() + 1000)
        self.assertGreaterEqual(third.age_ms(), 0)
        self.assertLessEqual(third.captured_monotonic, time.monotonic())
        with self.assertRaises(ValueError):
            crop_point_to_screen(
                {"left": 0, "top": 0, "width": 100, "height": 100},
                100, 100, 101, 50)
        with self.assertRaises(ValueError):
            engine.crop_packet(
                0, 0, 64, 64, frame,
                {"left": 40, "top": 0, "right": 120, "bottom": 40,
                 "width": 80, "height": 40})

    def test_tile_commit_race_keeps_new_base_valid(self):
        engine = VisualStreamEngine()
        frame = solid(480, 270, (20, 20, 20, 255))
        engine.ingest(0, 0, 480, 270, frame, force=True,
                      composite_base=True)
        changed = bytearray(frame)
        changed[0:4] = bytes((255, 255, 255, 255))
        real_encode = engine.encoder.encode
        fired = {"done": False}

        def racing(*args, **kwargs):
            if not fired["done"]:
                fired["done"] = True
                engine.encoder.encode = real_encode
                engine.ingest(0, 0, 480, 270,
                              solid(480, 270, (60, 60, 60, 255)),
                              force=True, composite_base=True)
            return real_encode(*args, **kwargs)

        engine.encoder.encode = racing
        packets = engine.ingest_damage_tiles(
            0, 0, 480, 270, bytes(changed),
            [{"x": 0, "y": 0, "width": 40, "height": 40}])
        self.assertEqual(packets, [])
        self.assertFalse(engine.needs_resync)
        self.assertEqual(engine.composite_generation, 2)

    def test_temporal_history_is_bounded(self):
        tracker = TemporalTracker(settle_seconds=0)
        for index in range(150):
            tracker.mark("action %d" % index, index)
        self.assertLessEqual(len(tracker.timeline), tracker.MAX_TIMELINE)


class FakeStream:
    def __init__(self, callback):
        self.callback = callback
        self.active = False
        self.stopped = False
        self.closed = False

    def start(self):
        self.active = True
        self.callback(tone(), 800, None, None)

    def stop(self):
        self.active = False
        self.stopped = True

    def close(self):
        self.active = False
        self.closed = True


class AudioAuditTests(unittest.TestCase):
    def test_pcm_withheld_before_wake(self):
        engine = StreamedAudioEngine(require_wake=True)
        engine.set_host_capabilities({"accepts_pcm": True})
        events = engine.feed_pcm(tone())
        self.assertEqual(events[0]["event"], "ignored_before_wake")
        self.assertEqual(engine.buffer.state()["depth"], 0)
        self.assertEqual(engine.features_emitted, 0)
        events = engine.feed_transcript("open the browser", partial=True)
        self.assertEqual(events[0]["event"], "ignored_before_wake")
        self.assertEqual(events[0]["text"], "")
        events = engine.feed_transcript("phoenix open the browser",
                                        partial=True)
        self.assertTrue(any(e.get("event") == "wake" for e in events))
        events = engine.feed_pcm(tone())
        self.assertEqual(events[0]["event"], "pcm_chunk")
        self.assertIn("pcm_base64", events[0])
        self.assertEqual(engine.buffer.state()["depth"], 1)

    def test_stop_phrases_whole_words_and_negation(self):
        intent = IncrementalIntent()
        self.assertTrue(intent.feed("please stop now", partial=False).stop)
        self.assertTrue(intent.feed("stop phoenix", partial=False).stop)
        self.assertFalse(intent.feed("do not stop", partial=False).stop)
        self.assertFalse(intent.feed("open the stopwatch", partial=False).stop)
        engine = StreamedAudioEngine(require_wake=True)
        events = engine.feed_transcript("please stop", partial=False)
        self.assertTrue(any(e.get("event") == "stop" for e in events))
        self.assertFalse(engine.awake)

    def test_mute_clears_buffer_and_stops_capture(self):
        engine = StreamedAudioEngine()
        engine.feed_pcm(tone())
        self.assertEqual(engine.buffer.state()["depth"], 1)
        streams = []

        def factory(device, sample_rate, channels, callback):
            stream = FakeStream(callback)
            streams.append(stream)
            return stream

        capture = MicrophoneCapture(engine, stream_factory=factory)
        capture.start()
        deadline = time.time() + 3
        while time.time() < deadline \
                and engine.buffer.state()["depth"] < 2:
            time.sleep(0.02)
        self.assertGreaterEqual(engine.buffer.state()["depth"], 2)
        engine.set_muted(True)
        self.assertFalse(capture.state()["running"])
        self.assertTrue(streams[0].stopped)
        self.assertEqual(engine.buffer.state()["depth"], 0)
        self.assertEqual(engine.feed_pcm(tone())[0]["event"], "muted")

    def test_format_and_size_bounds(self):
        with self.assertRaises(ValueError):
            AudioFormat(sample_rate=1000)
        with self.assertRaises(ValueError):
            AudioFormat(channels=99)
        with self.assertRaises(ValueError):
            AudioFormat(encoding="float32")
        engine = StreamedAudioEngine()
        with self.assertRaises(ValueError):
            engine.feed_pcm(tone(), sample_rate=1000)
        with self.assertRaises(ValueError):
            engine.feed_pcm(tone(), channels=99)
        with self.assertRaises(ValueError):
            engine.feed_pcm(b"\x00\x00" * 600000)
        with self.assertRaises(ValueError):
            resample_pcm16(tone(1.0, rate=8000), 8000, 192000)
        with self.assertRaises(ValueError):
            EchoCanceller(taps=100000)
        playback = PlaybackStream(max_bytes=100)
        with self.assertRaises(ValueError):
            playback.enqueue(tone(0.1))
        result = engine.set_format(sample_rate=16000, channels=1)
        self.assertEqual(result["encoding"], "pcm_s16le")

    def test_buffer_byte_bound_and_cached_silence(self):
        buffer = BoundedAudioBuffer(max_chunks=10, max_bytes=2000)
        silence = PcmChunk(b"\x00\x00" * 320, 0, 0, 0)
        buffer.put(silence)
        silence.pcm = tone(0.04)
        buffer.put(PcmChunk(tone(0.04), 1, 0, 0))
        buffer.put(PcmChunk(tone(0.04), 2, 0, 0))
        state = buffer.state()
        self.assertLessEqual(state["buffered_bytes"], 2000)
        self.assertEqual(state["dropped_silence"], 1)
        self.assertEqual(buffer.clear(), state["depth"])
        self.assertEqual(buffer.state()["depth"], 0)
        buffer.put(PcmChunk(tone(0.2), 3, 0, 0))
        self.assertEqual(buffer.state()["dropped_oversized"], 1)

    def test_echo_work_runs_outside_callback(self):
        engine = StreamedAudioEngine()
        entered = threading.Event()
        release = threading.Event()
        real_feed = engine.feed_pcm

        def slow_feed(*args, **kwargs):
            entered.set()
            release.wait(5)
            return real_feed(*args, **kwargs)

        engine.feed_pcm = slow_feed
        capture = MicrophoneCapture(
            engine,
            stream_factory=lambda device, sample_rate, channels, callback:
            FakeStream(callback))
        started = time.monotonic()
        capture.start()
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertTrue(entered.wait(2))
        release.set()
        capture.stop()
        self.assertFalse(capture.state()["running"])

    def test_lifecycle_lock_and_device_change_restart(self):
        engine = StreamedAudioEngine()
        made = []

        def factory(device, sample_rate, channels, callback):
            stream = FakeStream(callback)
            made.append((device, sample_rate, channels, stream))
            return stream

        capture = MicrophoneCapture(engine, device=1,
                                    stream_factory=factory)
        capture.start()
        capture.start()
        self.assertEqual(len(made), 1)
        capture.configure(device=2, sample_rate=48000, channels=2)
        self.assertEqual(len(made), 2)
        self.assertEqual(made[1][:3], (2, 48000, 2))
        self.assertTrue(made[0][3].stopped)
        self.assertTrue(made[0][3].closed)
        errors = []

        def churn(action):
            try:
                for _ in range(10):
                    action()
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=churn, args=(capture.start,)),
                   threading.Thread(target=churn, args=(capture.stop,))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        capture.stop()
        self.assertEqual(errors, [])
        self.assertFalse(capture.state()["running"])

    def test_named_device_move_restarts_on_new_index(self):
        engine = StreamedAudioEngine()
        devices = [
            {"name": "USB Mic", "max_input_channels": 1,
             "max_output_channels": 0, "default_samplerate": 16000},
            {"name": "Other", "max_input_channels": 1,
             "max_output_channels": 0, "default_samplerate": 16000},
        ]

        class FakeModule:
            @staticmethod
            def query_devices():
                return list(devices)

        made = []

        def factory(device, sample_rate, channels, callback):
            stream = FakeStream(callback)
            made.append((device, stream))
            return stream

        capture = MicrophoneCapture(
            engine, device="USB Mic", stream_factory=factory,
            sounddevice_module=FakeModule())
        capture.start()
        self.assertEqual(capture.resolved_device, 0)
        devices.reverse()
        deadline = time.time() + 5
        while time.time() < deadline and capture.restarts < 1:
            time.sleep(0.05)
        self.assertGreaterEqual(capture.restarts, 1)
        self.assertEqual(capture.resolved_device, 1)
        capture.stop()

    def test_muted_capture_cannot_start_and_stale_callback_drops(self):
        engine = StreamedAudioEngine()
        streams = []

        def factory(device, sample_rate, channels, callback):
            stream = FakeStream(callback)
            streams.append(stream)
            return stream

        capture = MicrophoneCapture(engine, stream_factory=factory)
        engine.set_muted(True)
        with self.assertRaises(PermissionError):
            capture.start()
        engine.set_muted(False)
        capture.start()
        old_callback = streams[0].callback
        capture.configure(device=3)
        captured_before = capture.chunks_captured
        old_callback(tone(), 800, None, None)
        self.assertEqual(capture.chunks_captured, captured_before)
        self.assertGreaterEqual(capture.dropped_callback_chunks, 1)
        capture.stop()

    def test_planner_history_is_bounded(self):
        planner = EarlyActionPlanner(mode="drive")
        intent = IncrementalIntent()
        for index in range(90):
            planner.feed_intent(
                intent.feed("open item %d" % index, partial=True))
        self.assertLessEqual(len(planner.history), 50)
        self.assertLessEqual(len(planner.state()["history"]), 10)


if __name__ == "__main__":
    unittest.main()

import math
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from phoenixaudio import (
    AgentAudioInterface, BoundedAudioBuffer, EchoCanceller, MicrophoneCapture,
    PcmChunk, PlaybackStream, StreamedAudioEngine, acoustic_features_pcm16,
    downmix_pcm16, resample_pcm16,
)


def pcm_tone(seconds=0.2, amplitude=0.4, rate=16000, freq=440):
    out = bytearray()
    for index in range(int(seconds * rate)):
        value = int(math.sin(2 * math.pi * freq * index / rate) * amplitude * 32767)
        out.extend(value.to_bytes(2, "little", signed=True))
    return bytes(out)


class HonestNamingTests(unittest.TestCase):
    def test_acoustic_features_are_not_speech_tokens(self):
        features = acoustic_features_pcm16(pcm_tone())
        self.assertTrue(features)
        for feature in features:
            self.assertEqual(feature["event"], "acoustic_feature")
            self.assertFalse(feature["learned_speech_token"])
            self.assertNotIn("token", feature)


class InterfaceTests(unittest.TestCase):
    def test_pcm_transport_carries_real_pcm_and_timestamps(self):
        engine = StreamedAudioEngine(mode="drive")
        state = engine.set_host_capabilities({"accepts_pcm": True})
        self.assertEqual(state["transport"], "pcm_stream")
        events = engine.feed_pcm(pcm_tone(0.1), capture_monotonic=123.5, capture_epoch=999.0)
        chunk = events[0]
        self.assertEqual(chunk["event"], "pcm_chunk")
        self.assertEqual(chunk["capture_monotonic"], 123.5)
        self.assertEqual(chunk["sample_rate"], 16000)
        self.assertEqual(chunk["encoding"], "pcm_s16le")
        self.assertIn("pcm_base64", chunk)

    def test_transcript_transport_awaits_transcript(self):
        interface = AgentAudioInterface()
        interface.negotiate({"accepts_transcript": True})
        event = interface.encode_chunk(PcmChunk(pcm_tone(0.02), 0, 1.0, 2.0))
        self.assertTrue(event["awaiting_transcript"])
        self.assertNotIn("pcm_base64", event)

    def test_declared_token_format_without_adapter_refused(self):
        with self.assertRaises(RuntimeError):
            AgentAudioInterface().negotiate({"audio_token_format": "hostx", "accepts_transcript": False})

    def test_declared_token_format_with_adapter(self):
        interface = AgentAudioInterface(token_adapter=lambda chunk: [1, 2, 3])
        state = interface.negotiate({"audio_token_format": "hostx"})
        self.assertEqual(state["transport"], "host_audio_tokens")
        event = interface.encode_chunk(PcmChunk(pcm_tone(0.02), 0, 1.0, 2.0))
        self.assertEqual(event["audio_tokens"], [1, 2, 3])


class BufferAndFormatTests(unittest.TestCase):
    def test_backpressure_drops_silence_first_and_counts(self):
        buffer = BoundedAudioBuffer(max_chunks=3)
        buffer.put(PcmChunk(pcm_tone(0.02, amplitude=0.4), 0, 0, 0))
        buffer.put(PcmChunk(b"\x00\x00" * 320, 1, 0, 0))
        buffer.put(PcmChunk(pcm_tone(0.02, amplitude=0.4), 2, 0, 0))
        buffer.put(PcmChunk(pcm_tone(0.02, amplitude=0.4), 3, 0, 0))
        state = buffer.state()
        self.assertEqual(state["depth"], 3)
        self.assertEqual(state["dropped_silence"], 1)
        self.assertEqual([c.sequence for c in buffer.drain()], [0, 2, 3])

    def test_downmix_and_resample(self):
        stereo = bytearray()
        for _ in range(1600):
            stereo.extend((1000).to_bytes(2, "little", signed=True))
            stereo.extend((3000).to_bytes(2, "little", signed=True))
        mono = downmix_pcm16(bytes(stereo), 2)
        self.assertEqual(len(mono), 3200)
        self.assertEqual(int.from_bytes(mono[:2], "little", signed=True), 2000)
        resampled = resample_pcm16(pcm_tone(0.1, rate=48000), 48000, 16000)
        self.assertAlmostEqual(len(resampled), 3200, delta=4)


class EchoAndPlaybackTests(unittest.TestCase):
    def test_echo_cancellation_reduces_playback_echo(self):
        echo = EchoCanceller(taps=64)
        reference = pcm_tone(0.5, amplitude=0.5, freq=300)
        echo.feed_reference(reference)
        # Microphone hears the same signal as echo, repeatedly, so the
        # adaptive filter can converge.
        out = reference
        for _ in range(6):
            echo.feed_reference(reference)
            out = echo.process(reference)
        def rms(data):
            values = [int.from_bytes(data[i:i+2], "little", signed=True) for i in range(0, len(data)-1, 2)]
            return math.sqrt(sum(v*v for v in values) / len(values))
        self.assertLess(rms(out), rms(reference) * 0.8)

    def test_playback_flush_on_barge_in(self):
        engine = StreamedAudioEngine(mode="drive")
        engine.playback.enqueue(pcm_tone(0.1))
        engine.playback.enqueue(pcm_tone(0.1))
        engine.set_speaking_output(True)
        events = engine.feed_pcm(pcm_tone(0.1))
        self.assertTrue(any(e.get("event") == "playback_flushed" for e in events))
        self.assertEqual(engine.playback.state()["queued"], 0)


class FakeStream:
    def __init__(self, callback):
        self.callback = callback
        self.active = True
    def start(self):
        self.active = True
        self.callback(pcm_tone(0.05), 800, None, None)
    def stop(self):
        self.active = False
    def close(self):
        self.active = False


class MicrophoneRecoveryTests(unittest.TestCase):
    def test_capture_and_recovery_after_disconnection(self):
        engine = StreamedAudioEngine(mode="drive")
        streams = []
        def factory(device, sample_rate, channels, callback):
            stream = FakeStream(callback)
            streams.append(stream)
            return stream
        capture = MicrophoneCapture(engine, stream_factory=factory)
        state = capture.start()
        self.assertTrue(state["running"])
        self.assertGreaterEqual(capture.chunks_captured, 1)
        streams[0].active = False
        deadline = time.time() + 5
        while time.time() < deadline and capture.restarts < 1:
            time.sleep(0.1)
        self.assertGreaterEqual(capture.restarts, 1)
        capture.stop()
        self.assertFalse(capture.state()["running"])


if __name__ == "__main__":
    unittest.main()

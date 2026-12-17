#!/usr/bin/env python3
"""Proof for 5.0.1 PC defect fixes.

Route level proof with an injected capture callback standing in for the
sounddevice stream, because this Linux box has no sound device. Physical
microphone proof remains the PC run, relay audio count above 0.
"""
import json
import sys
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine"))
sys.path.insert(0, str(Path(__file__).parent))
from mock_backend import MockBackend  # noqa: E402
from phoenixaudio import MicrophoneCapture  # noqa: E402
from phoenixvision import BridgeState, http_log_suppressed, make_handler  # noqa: E402


def main():
    state = BridgeState(backend=MockBackend(), token="proof-token")
    state.settings["observation_enabled"] = True
    assert not state.armed

    class FakeStream:
        active = True

        def __init__(self, callback):
            self.callback = callback

        def start(self):
            pcm = b"\x00\x10" * 320
            for _ in range(5):
                self.callback(pcm, 320, None, None)

        def stop(self):
            self.active = False

        def close(self):
            self.active = False

    state.microphone_capture = MicrophoneCapture(
        state.audio_engine,
        stream_factory=lambda device, sample_rate, channels, callback:
            FakeStream(callback),
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % server.server_address[1]
    headers = {"Authorization": "Bearer proof-token"}
    try:
        req = urllib.request.Request(
            base + "/audio_tokens?seconds=1&require_wake=0", headers=headers)
        with urllib.request.urlopen(req, timeout=10) as response:
            audio_status = response.status
            audio = json.loads(response.read())
        req = urllib.request.Request(
            base + "/stream?seconds=1&fps=5&width=640&quality=60",
            headers=headers)
        with urllib.request.urlopen(req, timeout=10) as response:
            preview_status = response.status
            preview = response.read()
    finally:
        server.shutdown()
        server.server_close()
        if state.microphone_capture:
            state.microphone_capture.stop()

    console = (ROOT / "phoenix_console.py").read_text(encoding="utf-8")
    proof = {
        "version": "5.0.1",
        "audio_route_status": audio_status,
        "audio_available": audio["available"],
        "audio_chunks": audio["count"],
        "audio_transport": audio["transport"],
        "acoustic_features_are_speech_tokens":
            audio["acoustic_features_are_speech_tokens"],
        "microphone_chunks_captured":
            audio["microphone"]["chunks_captured"],
        "preview_disarmed_status": preview_status,
        "preview_bytes": len(preview),
        "preview_has_jpeg": b"\xff\xd8" in preview,
        "preview_armed": state.armed,
        "routine_audio_log_suppressed": http_log_suppressed(
            '"GET /audio_tokens?seconds=2&require_wake=0 HTTP/1.1" 200 -'),
        "error_log_kept": not http_log_suppressed(
            '"GET /audio_tokens?seconds=2 HTTP/1.1" 404 -'),
        "console_preview_retry": "stream.onerror" in console,
        "console_audio_state": "audioState" in console,
        "physical_microphone": "unproven on this Linux box, no sound device. PC run proof is relay audio count above 0.",
    }
    assert audio_status == 200 and audio["count"] == 5
    assert preview_status == 200 and proof["preview_has_jpeg"]
    assert not state.armed
    out = ROOT / "PROOF_5_0_1.json"
    out.write_text(json.dumps(proof, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(proof, indent=2))


if __name__ == "__main__":
    main()

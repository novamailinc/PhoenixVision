#!/usr/bin/env python3
"""Smoke test an installed Phoenix Vision console.

This runs against the local console only. It proves the served
console carries browser microphone capture with a device selector
and a level meter, posts speech energy PCM to the browser ingest
endpoint, reads cursor overlay state, and when a Playwright
Chromium is available drives the console with a fake microphone
device so real console code feeds the same ingest endpoint.
"""

import argparse
import base64
import json
import math
import re
import struct
import sys
import tempfile
import time
import wave
import urllib.error
import urllib.request


class SmokeFailure(Exception):
    pass


def require(condition, message):
    if not condition:
        raise SmokeFailure(message)


class Console:
    def __init__(self, base_url):
        self.base_url = base_url.rstrip("/")
        self.csrf = ""

    def request(self, path, payload=None, timeout=20):
        data = None
        headers = {"Accept": "application/json, text/html"}
        method = "GET"
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
            if self.csrf:
                headers["X-Phoenix-CSRF"] = self.csrf
            method = "POST"
        request = urllib.request.Request(
            self.base_url + path, data=data, headers=headers,
            method=method)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as reply:
                return reply.status, reply.read()
        except urllib.error.HTTPError as exc:
            body = exc.read()
            raise SmokeFailure(
                "%s %s returned %s: %s" % (
                    method, path, exc.code,
                    body[:500].decode("utf-8", "replace")))
        except OSError as exc:
            raise SmokeFailure(
                "%s %s failed: %s" % (method, path, exc))

    def text(self, path, timeout=20):
        status, body = self.request(path, timeout=timeout)
        require(status == 200, "%s returned %s" % (path, status))
        return body.decode("utf-8", "replace")

    def json(self, path, payload=None, timeout=20):
        status, body = self.request(path, payload, timeout=timeout)
        require(status == 200, "%s returned %s" % (path, status))
        try:
            return json.loads(body.decode("utf-8"))
        except ValueError as exc:
            raise SmokeFailure("%s returned invalid JSON: %s" % (path, exc))

    def state(self):
        return self.json("/api/state")


def wait_for_console(console, timeout):
    deadline = time.time() + timeout
    last = "no reply"
    while time.time() < deadline:
        try:
            html = console.text("/", timeout=5)
            if "Phoenix Vision" in html:
                return html
            last = "console page missing product name"
        except SmokeFailure as exc:
            last = str(exc)
        time.sleep(0.5)
    raise SmokeFailure("console did not become ready: %s" % last)


def check_console_markers(html):
    checks = [
        ("getUserMedia capture", "getUserMedia" in html),
        ("device enumeration", "enumerateDevices" in html),
        ("microphone device selector",
         bool(re.search(r"<select[^>]*id=\"micDevice\"", html))
         or bool(re.search(r"<select[^>]*(mic|microphone|device)",
                           html, re.I))),
        ("microphone level meter",
         "micLevel" in html
         or bool(re.search(r"(level|meter)", html, re.I))),
        ("microphone start control",
         "micButton" in html or "startBrowserMic" in html),
        ("browser ingest endpoint", "/api/microphone/browser" in html),
        ("browser state endpoint",
         "/api/microphone/browser_state" in html),
        ("live waveform", "micWaveform" in html and "pushWaveform" in html),
        ("browser speech recognition",
         "SpeechRecognition" in html and "webkitSpeechRecognition" in html),
        ("transcript endpoint", "/api/microphone/transcript" in html),
        ("recognition unavailable state",
         "Speech recognition unavailable" in html),
        ("transcript queue section",
         "transcriptQueue" in html and "renderTranscriptQueue" in html),
        ("transcript queue wording",
         "TRANSCRIPT QUEUE" in html and "decision loop has it" in html),
    ]
    for label, present in checks:
        require(present, "console is missing %s" % label)
        print("PASS console contains %s" % label)
    match = re.search(r'name="csrf"\s+content="([^"]+)"', html)
    require(match is not None, "console is missing the CSRF token")
    return match.group(1)


def check_state(console, expected_version, require_overlay, timeout=60):
    # The console can answer before the engine finishes booting,
    # so state reads retry until the deadline instead of failing
    # on the first refused engine connection.
    deadline = time.time() + timeout
    last = "no reply"
    while True:
        try:
            state = console.state()
            break
        except SmokeFailure as exc:
            last = str(exc)
            if time.time() >= deadline:
                raise SmokeFailure(
                    "engine state did not become ready: %s" % last)
            time.sleep(0.5)
    require(state.get("version") == expected_version,
            "state version %r is not %r" % (
                state.get("version"), expected_version))
    require(state.get("armed") is True,
            "installed app must start in full access full takeover, "
            "state=%r" % (state.get("armed"),))
    require(state.get("full_takeover") is True,
            "installed app must start full takeover, state=%r" % (
                state.get("full_takeover"),))
    overlay = state.get("cursor_overlay")
    require(isinstance(overlay, dict),
            "state is missing cursor_overlay: %r" % (overlay,))
    require("running" in overlay,
            "cursor_overlay is missing running: %r" % (overlay,))
    print("PASS state version %s full takeover cursor_overlay=%s" % (
        expected_version, json.dumps(overlay, sort_keys=True)))
    if require_overlay:
        deadline = time.time() + 15
        while time.time() < deadline:
            overlay = console.state().get("cursor_overlay") or {}
            if (overlay.get("running") is True
                    and overlay.get("failed") is not True
                    and int(overlay.get("frames") or 0) > 0):
                break
            time.sleep(0.5)
        require(overlay.get("running") is True,
                "cursor overlay is not running: %r" % (overlay,))
        require(overlay.get("failed") is not True,
                "cursor overlay reports failure: %r" % (overlay,))
        require(int(overlay.get("frames") or 0) > 0,
                "cursor overlay painted no frames: %r" % (overlay,))
        print("PASS cursor overlay running frames=%s windows=%s" % (
            overlay.get("frames"), overlay.get("windows")))
    return state


def speech_pcm_base64():
    rate = 16000
    samples = []
    for index in range(rate):
        value = int(12000 * math.sin(2 * math.pi * 440 * index / rate))
        samples.append(value)
    raw = struct.pack("<%dh" % len(samples), *samples)
    return base64.b64encode(raw).decode("ascii")


def check_browser_ingest(console):
    settings = console.json("/api/settings", {
        "observation_enabled": True,
        "voice_muted": False,
        "require_wake": False,
        "microphone_source": "browser",
    })
    require(settings.get("ok") is True,
            "settings update failed: %r" % (settings,))
    before = (console.state().get("browser_microphone") or {})
    before_chunks = int(before.get("chunks_received") or 0)
    before_speech = int(before.get("speech_chunks") or 0)
    result = console.json("/api/microphone/browser", {
        "pcm_base64": speech_pcm_base64(),
        "sample_rate": 16000,
        "channels": 1,
        "permission": "granted",
        "device_id": "smokeSpeechDevice",
        "device_label": "Smoke speech device",
        "track_label": "Smoke speech device",
    })
    require(result.get("ok") is True and result.get("accepted") is True,
            "browser ingest was not accepted: %r" % (result,))
    require(result.get("speech") is True,
            "browser ingest did not report speech energy: rms=%r peak=%r"
            % (result.get("rms"), result.get("peak")))
    require(float(result.get("rms") or 0) >= 0.015,
            "browser ingest rms is below speech level: %r"
            % (result.get("rms"),))
    require(float(result.get("peak") or 0) >= 0.08,
            "browser ingest peak is below speech level: %r"
            % (result.get("peak"),))
    browser = result.get("browser_microphone") or {}
    require(int(browser.get("chunks_received") or 0) > before_chunks,
            "browser microphone chunk count did not rise: %r" % (browser,))
    require(int(browser.get("speech_chunks") or 0) > before_speech,
            "browser microphone speech count did not rise: %r" % (browser,))
    print("PASS browser ingest speech energy rms=%s peak=%s chunks=%s "
          "speech_chunks=%s" % (
              result.get("rms"), result.get("peak"),
              browser.get("chunks_received"),
              browser.get("speech_chunks")))
    state = console.state()
    browser = state.get("browser_microphone") or {}
    microphone = state.get("microphone") or {}
    require(browser.get("fresh") is True,
            "browser microphone is not fresh in state: %r" % (browser,))
    require(browser.get("speech_fresh") is True,
            "browser speech is not fresh in state: %r" % (browser,))
    require(microphone.get("source") == "browser",
            "active microphone source is not browser: %r" % (microphone,))
    print("PASS state browser microphone fresh speech_fresh source=browser")
    audio = console.json(
        "/api/audio_tokens?seconds=1&require_wake=0", timeout=20)
    require(audio.get("ok") is True,
            "audio_tokens route failed: %r" % (audio,))
    print("PASS audio_tokens ok available=%s count=%s source=%s" % (
        audio.get("available"), audio.get("count"), audio.get("source")))
    partial = console.json("/api/microphone/transcript", {
        "available": True, "status": "listening",
        "partial_text": "Phoenix can you", "final_text": "",
        "device_label": "Smoke speech device"})
    require(partial.get("transcript", {}).get("partial_text") ==
            "Phoenix can you",
            "partial transcript was not stored: %r" % (partial,))
    final = console.json("/api/microphone/transcript", {
        "available": True, "status": "listening", "partial_text": "",
        "final_text": "Phoenix can you hear me",
        "device_label": "Smoke speech device"})
    transcript = final.get("transcript") or {}
    require(transcript.get("final_text") == "Phoenix can you hear me",
            "final transcript was not stored: %r" % (final,))
    require(int(transcript.get("partial_count") or 0) >= 1 and
            int(transcript.get("final_count") or 0) >= 1,
            "transcript counts did not rise: %r" % (transcript,))
    print("PASS transcript partial and final counts=%s/%s" % (
        transcript.get("partial_count"), transcript.get("final_count")))
    queue = transcript.get("queue") or {}
    require(queue.get("persistent") is True,
            "transcript queue is not persistent: %r" % (queue,))
    require(int(queue.get("depth") or 0) >= 2,
            "transcript queue depth did not rise: %r" % (queue,))
    require(int(queue.get("handed_to_decision") or 0) >= 2,
            "transcript events were not handed to decision: %r" % (queue,))
    instruction = ((final.get("concurrent_runtime") or {})
                   .get("current_instruction") or {})
    require(instruction.get("text") == "Phoenix can you hear me"
            and instruction.get("partial") is False,
            "decision loop did not receive final instruction: %r"
            % (instruction,))
    events_payload = console.json("/api/transcript_events?limit=50")
    events = events_payload.get("events") or []
    require([item.get("kind") for item in events[-2:]] ==
            ["partial", "final"],
            "transcript relay events out of order: %r" % (events,))
    require(events[-2].get("utterance_id") ==
            events[-1].get("utterance_id"),
            "partial and final utterance ids differ: %r" % (events,))
    require(events[-1].get("decision", {}).get("status") == "handed",
            "final event decision handoff missing: %r" % (events[-1],))
    acked = {}
    for event in events:
        acked = console.json("/api/transcript_ack", {
            "sequence": event.get("sequence"),
            "event_id": event.get("event_id")})
    require(int((acked.get("queue") or {}).get("unacked") or 0) == 0,
            "transcript ack did not drain unacked queue: %r" % (acked,))
    print("PASS transcript queue persistent depth=%s handed=%s "
          "ack drained" % (queue.get("depth"),
                           queue.get("handed_to_decision")))
    unavailable = console.json("/api/microphone/transcript", {
        "available": False, "status": "unavailable",
        "error": "SpeechRecognition unavailable in this browser"})
    require(unavailable.get("transcript", {}).get("status") ==
            "unavailable",
            "unavailable recognition state was not exact: %r" %
            (unavailable,))
    print("PASS transcript unavailable exact state")
    status, preview = console.request(
        "/api/stream?seconds=1&fps=5&width=640&quality=60", timeout=20)
    require(status == 200 and len(preview) > 100,
            "preview stream returned status=%s bytes=%s" % (
                status, len(preview)))
    print("PASS preview stream bytes=%s" % len(preview))


def browser_chunks(console):
    browser = console.state().get("browser_microphone") or {}
    return int(browser.get("chunks_received") or 0), browser


def wait_for_browser_chunks(console, baseline, seconds):
    deadline = time.time() + seconds
    browser = {}
    while time.time() < deadline:
        chunks, browser = browser_chunks(console)
        if chunks > baseline:
            return chunks, browser
        time.sleep(0.5)
    return browser_chunks(console)


def check_fake_microphone(console, mode, screenshot=""):
    if mode == "off":
        print("SKIP fake microphone browser test disabled by flag")
        return
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        if mode == "require":
            raise SmokeFailure(
                "Playwright is required but unavailable: %s" % exc)
        print("SKIP fake microphone browser test, Playwright "
              "unavailable: %s" % exc)
        return
    baseline, _browser = browser_chunks(console)
    wav_file = tempfile.NamedTemporaryFile(
        prefix="phoenix-fake-voice-", suffix=".wav", delete=False)
    wav_path = wav_file.name
    wav_file.close()
    with wave.open(wav_path, "wb") as wav:
        wav.setnchannels(1); wav.setsampwidth(2); wav.setframerate(48000)
        frames = []
        for index in range(48000 * 30):
            envelope = 0.55 + 0.45 * abs(math.sin(index / 9000))
            frames.append(int(28000 * envelope * math.sin(
                2 * math.pi * 220 * index / 48000)))
        wav.writeframes(struct.pack("<%dh" % len(frames), *frames))
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(args=[
                "--no-sandbox",
                "--use-fake-device-for-media-stream",
                "--use-fake-ui-for-media-stream",
                "--use-file-for-fake-audio-capture=" + wav_path,
                "--autoplay-policy=no-user-gesture-required",
            ])
        except Exception as exc:
            if mode == "auto" and "Executable doesn't exist" in str(exc):
                print("SKIP fake microphone browser test, Chromium "
                      "executable unavailable: %s" % exc)
                return
            raise SmokeFailure(
                "fake microphone Chromium launch failed: %s" % exc)
        try:
            context = browser.new_context(permissions=["microphone"])
            page = context.new_page()
            page.goto(console.base_url + "/",
                      wait_until="domcontentloaded", timeout=30000)
            page.wait_for_selector("#micDevice", timeout=15000)
            page.wait_for_selector("#micLevel", timeout=15000)
            page.wait_for_selector("#micWaveform .waveBar", timeout=15000)
            hook = page.evaluate(
                "() => typeof startBrowserMic === 'function'")
            options = page.evaluate(
                "() => Array.from(document.querySelectorAll("
                "'#micDevice option')).map(o => o.textContent)")
            print("automated test audio source only, not shipped fake")
            print("automated test recognition source only, "
                  "not shipped fake")
            page.evaluate(
                "() => {"
                " class AutomatedRecognition {"
                "  start() {"
                "   if (this.onstart) this.onstart();"
                "   const emit = (text, isFinal) => {"
                "    const result = [{transcript: text}];"
                "    result.isFinal = isFinal;"
                "    if (this.onresult) this.onresult("
                "      {resultIndex: 0, results: [result]});"
                "   };"
                "   setTimeout(() => emit("
                "     'Phoenix open the browser', false), 700);"
                "   setTimeout(() => emit("
                "     'Phoenix open the browser please', true), 1600);"
                "  }"
                "  stop() { if (this.onend) this.onend(); }"
                " }"
                " window.SpeechRecognition = AutomatedRecognition;"
                " window.webkitSpeechRecognition = AutomatedRecognition;"
                "}")
            page.click("#micButton")
            print("fake microphone hook startBrowserMic=%s "
                  "device options=%s" % (hook, options))
            page.wait_for_function(
                "() => Array.from(document.querySelectorAll("
                "'#micWaveform .waveBar')).filter("
                "b => parseFloat(b.style.height || '4') > 14).length >= 12",
                timeout=15000)
            require(len(options) >= 1,
                    "microphone device selector has no options")
            chunks, browser_state = wait_for_browser_chunks(
                console, baseline, 8)
            if chunks <= baseline:
                meta = page.evaluate(
                    "async () => {"
                    " if (typeof startBrowserMic === 'function')"
                    " await startBrowserMic();"
                    " const el = document.getElementById('micMeta');"
                    " return el ? el.textContent : ''; }")
                print("fake microphone start hook result: %s" % meta)
                chunks, browser_state = wait_for_browser_chunks(
                    console, baseline, 20)
            meta = page.evaluate(
                "() => { const el = document.getElementById('micMeta');"
                " return el ? el.textContent : ''; }")
            level = page.evaluate(
                "() => { const el = document.getElementById('micLevel');"
                " return el ? el.style.width : ''; }")
            page.wait_for_function(
                "() => document.getElementById('voiceState')"
                ".textContent.includes('LISTENING')",
                timeout=15000)
            heights = page.evaluate(
                "() => Array.from(document.querySelectorAll("
                "'#micWaveform .waveBar')).map("
                "b => parseFloat(b.style.height || '4'))")
            require(len(heights) == 48,
                    "waveform bar count is not 48: %r" % (heights,))
            require(max(heights) > 18,
                    "waveform did not rise with fake speech: %r" % (heights,))
            require(max(heights) - min(heights) > 8,
                    "waveform has no speech variation: %r" % (heights,))
            print("PASS waveform bars=%s min=%s max=%s" % (
                len(heights), min(heights), max(heights)))
            page.wait_for_function(
                "() => { const q = document.getElementById("
                "'transcriptQueue'); const meta = document.getElementById("
                "'transcriptQueueMeta'); return q && meta &&"
                " q.textContent.includes('FINAL') &&"
                " q.textContent.includes("
                "'Phoenix open the browser please') &&"
                " q.textContent.includes('decision loop has it') &&"
                " meta.textContent.includes('WAITING RELAY'); }",
                timeout=20000)
            queue_text = page.evaluate(
                "() => document.getElementById('transcriptQueueMeta')"
                ".textContent + ' | ' + document.getElementById("
                "'transcriptQueue').textContent")
            print("PASS transcript queue voice section %s" % queue_text)
            state = console.state()
            instruction = ((state.get("concurrent_runtime") or {})
                           .get("current_instruction") or {})
            require(instruction.get("text") ==
                    "Phoenix open the browser please"
                    and instruction.get("partial") is False,
                    "browser final did not reach decision loop: %r"
                    % (instruction,))
            print("PASS browser final handed to decision loop "
                  "instruction=%s" % instruction.get("id"))
            if screenshot:
                page.screenshot(path=screenshot, full_page=True)
                print("PASS waveform screenshot %s" % screenshot)
            require(chunks > baseline,
                    "fake microphone console sent no ingest chunks: "
                    "baseline=%s chunks=%s meta=%r state=%r" % (
                        baseline, chunks, meta, browser_state))
            print("PASS fake microphone browser ingest chunks %s to %s "
                  "rms=%s peak=%s speech_chunks=%s level=%s meta=%s" % (
                      baseline, chunks, browser_state.get("rms"),
                      browser_state.get("peak"),
                      browser_state.get("speech_chunks"), level, meta))
        finally:
            browser.close()


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8766")
    parser.add_argument("--expected-version", default="5.0.10")
    parser.add_argument("--fake-mic", choices=("auto", "off", "require"),
                        default="auto")
    parser.add_argument("--require-overlay-running", action="store_true")
    parser.add_argument("--timeout", type=float, default=60)
    parser.add_argument("--screenshot", default="")
    args = parser.parse_args(argv)
    console = Console(args.base_url)
    try:
        html = wait_for_console(console, args.timeout)
        console.csrf = check_console_markers(html)
        check_state(console, args.expected_version,
                    args.require_overlay_running)
        check_browser_ingest(console)
        check_fake_microphone(console, args.fake_mic, args.screenshot)
        check_state(console, args.expected_version,
                    args.require_overlay_running)
    except SmokeFailure as exc:
        print("FAIL %s" % exc, file=sys.stderr)
        return 1
    print("PASS installed smoke version %s" % args.expected_version)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

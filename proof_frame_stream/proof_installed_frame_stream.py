#!/usr/bin/env python3
"""Installed DEB live frame stream proof.

Runs against the installed console and engine on loopback only.
No microphone is started and no relay gate is configured, so the
relay agent stays waiting and nothing leaves this machine. The
proof reads the persistent multipart preview stream, checks frame
sequence advance and frame age, feeds real captured frames through
the installed relay agent sender into the installed worker Relay
class under node, and screenshots the installed console.
"""

import base64
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONSOLE = "http://127.0.0.1:8766"
ENGINE = "http://127.0.0.1:8765"
INSTALLED = Path("/usr/lib/phoenix-vision")


def get(url, timeout=10, headers=None):
    request = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(request, timeout=timeout) as reply:
        return reply.status, reply.headers, reply.read()


def read_stream_parts(seconds=4.0):
    """Read the persistent preview stream and return part metadata."""
    url = CONSOLE + "/api/stream?seconds=30&fps=15&width=960&quality=62"
    request = urllib.request.Request(url)
    parts = []
    buffer = b""
    deadline = time.time() + seconds
    with urllib.request.urlopen(request, timeout=35) as reply:
        assert reply.status == 200, reply.status
        content_type = reply.headers.get("content-type", "")
        assert "multipart/x-mixed-replace" in content_type, content_type
        while time.time() < deadline and len(parts) < 40:
            chunk = reply.read1(65536)
            if not chunk:
                break
            buffer += chunk
            while b"\r\n\r\n" in buffer:
                head, rest = buffer.split(b"\r\n\r\n", 1)
                match = re.search(rb"Content-Length: (\d+)", head)
                meta = re.search(rb"X-Phoenix-Metadata: (\S+)", head)
                if not match or not meta:
                    buffer = rest
                    continue
                length = int(match.group(1))
                if len(rest) < length + 2:
                    break
                image = rest[:length]
                buffer = rest[length + 2:]
                metadata = json.loads(base64.urlsafe_b64decode(
                    meta.group(1) + b"=" * (-len(meta.group(1)) % 4)))
                metadata["image_bytes"] = len(image)
                metadata["jpeg_magic"] = image[:2] == b"\xff\xd8"
                parts.append(metadata)
    return parts


def relay_round_trip(token):
    """Installed engine frames through installed agent and worker."""
    sys.path.insert(0, str(INSTALLED / "cloudflare"))
    import asyncio
    import itertools

    import agent as relay_agent

    sent = []

    class Socket:
        async def send(self, text):
            sent.append(json.loads(text))

    async def collect():
        counters = relay_agent.RelayCounters()
        sender = relay_agent.RelaySender(Socket(), counters)
        await sender.start()
        task = asyncio.create_task(relay_agent.frame_loop(
            sender, ENGINE,
            {"Authorization": "Bearer " + token,
             "User-Agent": relay_agent.USER_AGENT},
            itertools.count(1), counters, request_timeout=3.0))
        try:
            deadline = time.time() + 15
            while len(sent) < 12 and time.time() < deadline:
                await asyncio.sleep(0.05)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await sender.close()
        return counters.snapshot()

    counters = asyncio.run(collect())
    assert len(sent) >= 8, "relay agent sent %d frames" % len(sent)
    sequences = [item["sequence"] for item in sent]
    assert sequences == sorted(sequences), sequences
    assert len(set(sequences)) == len(sequences), sequences
    # Simulate a PC clock one minute behind the worker. Freshness
    # must survive the skew and age must stay on the relay clock.
    skewed = []
    for item in sent:
        copy = dict(item)
        copy["captured_at_ms"] -= 60000
        copy["capture_completed_at_ms"] -= 60000
        skewed.append(copy)
    frames_file = HERE / "relay_frames.json"
    frames_file.write_text(json.dumps(skewed), encoding="ascii")
    harness = HERE / "relay_round_trip.mjs"
    harness.write_text(
        "import fs from 'node:fs';\n"
        "import {Relay} from '/usr/lib/phoenix-vision/cloudflare/worker.js';\n"
        "const frames = JSON.parse(fs.readFileSync("
        + json.dumps(str(frames_file)) + ", 'utf8'));\n"
        "const state = {storage: {get: async () => null,"
        " put: async () => {}, delete: async () => {}}};\n"
        "const relay = new Relay(state, {PHOENIX_GATE: 'proof'});\n"
        "relay.agent = {};\n"
        "for (const frame of frames) relay.acceptStreamMessage(relay.agent, frame);\n"
        "const health = await relay.handle(new Request('http://relay/health'));\n"
        "const body = await health.json();\n"
        "const perception = await relay.handle("
        "new Request('http://relay/perception'));\n"
        "const perceptionBody = await perception.json();\n"
        "console.log(JSON.stringify({health_status: health.status,"
        " perception_status: perception.status,"
        " frame_count: relay.frameCount,"
        " frame_age_ms: body.frame_age_ms,"
        " frame_stale: body.frame_stale,"
        " last_sequence: body.relay_counters.last_frame_sequence,"
        " rejections: body.relay_counters.stream_rejections,"
        " perception_sequence: perceptionBody.frame.sequence,"
        " perception_age_ms: perceptionBody.frame.age_ms,"
        " clock_offset_ms: perceptionBody.frame.clock_offset_ms}));\n",
        encoding="ascii")
    result = subprocess.run(
        ["node", str(harness)], capture_output=True, text=True,
        timeout=60)
    assert result.returncode == 0, result.stderr
    worker = json.loads(result.stdout.strip().splitlines()[-1])
    frames_file.unlink()
    return {
        "agent_frames_sent": len(sent),
        "agent_sequences": sequences,
        "agent_counters": counters,
        "capture_duration_ms_max": max(
            item["capture_duration_ms"] for item in sent),
        "worker": worker,
    }


def console_screenshot():
    sys.path.insert(0, str(INSTALLED / "vendor"))
    os.environ.setdefault(
        "PLAYWRIGHT_BROWSERS_PATH", str(INSTALLED / "browsers"))
    from playwright.sync_api import sync_playwright

    shot = HERE / "installed_console_frame_stream.png"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            headless=False, args=["--no-sandbox"])
        try:
            # A moving colored window on the virtual desktop, so the
            # live preview has real changing pixels to carry.
            stage = browser.new_page(viewport={"width": 1100, "height": 700})
            stage.set_content(
                "<body style='margin:0;background:#123'>"
                "<div id=box style='width:420px;height:300px;"
                "background:#e33;position:absolute;left:40px;top:60px'>"
                "</div><h1 id=clock style='color:#fff;font:64px sans-serif;"
                "position:absolute;left:40px;top:420px'></h1>"
                "<script>let x=40;setInterval(()=>{x=(x+37)%620;"
                "box.style.left=x+'px';"
                "box.style.background=['#e33','#3e3','#33e','#ee3']"
                "[Math.floor(Date.now()/500)%4];"
                "clock.textContent=new Date().toISOString()},120)"
                "</script></body>")
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.goto(CONSOLE + "/", wait_until="domcontentloaded",
                      timeout=30000)
            page.wait_for_function(
                "() => document.getElementById('frameAge')"
                ".textContent.includes('FRAME AGE')",
                timeout=30000)
            page.wait_for_timeout(3500)
            frame_age = page.evaluate(
                "() => document.getElementById('frameAge').textContent")
            visual = page.evaluate(
                "() => document.getElementById('visualState').textContent")
            mode = page.evaluate(
                "() => document.getElementById('mode').textContent")
            natural = page.evaluate(
                "() => { const img = document.getElementById('stream');"
                " return img ? [img.naturalWidth, img.naturalHeight] : []; }")
            page.bring_to_front()
            page.wait_for_timeout(2500)
            frame_age = page.evaluate(
                "() => document.getElementById('frameAge').textContent")
            visual = page.evaluate(
                "() => document.getElementById('visualState').textContent")
            page.screenshot(path=str(shot), full_page=True)
        finally:
            browser.close()
    from PIL import Image
    image = Image.open(shot).convert("RGB")
    preview = image.crop((int(image.width * 0.18), int(image.height * 0.05),
                          int(image.width * 0.82), int(image.height * 0.24)))
    colors = preview.getcolors(maxcolors=1000000) or []
    return {
        "screenshot": str(shot),
        "preview_distinct_colors": len(colors),
        "frame_age_label": frame_age,
        "visual_label": visual,
        "mode_label": mode,
        "preview_natural_size": natural,
    }


def main():
    token_file = Path(os.environ["PHOENIX_PROOF_TOKEN_FILE"])
    token = token_file.read_text(encoding="utf-8-sig").strip()
    status, _headers, body = get(CONSOLE + "/api/state")
    state = json.loads(body)
    assert status == 200
    assert state.get("armed") is False, state.get("armed")

    read_stream_parts(seconds=2.0)  # warm up capture and encode
    first = read_stream_parts()
    assert len(first) >= 3, "stream parts %d" % len(first)
    sequences = [part["sequence"] for part in first]
    ages = [part["frame_age_ms"] for part in first]
    assert sequences == sorted(sequences), sequences
    assert sequences[-1] > sequences[0], sequences
    assert all(part["jpeg_magic"] for part in first)
    assert sorted(ages)[len(ages) // 2] < 1000, ages
    assert max(ages) < 3000, ages

    _s, _h, body = get(CONSOLE + "/api/state")
    mid = json.loads(body)
    time.sleep(2.0)
    second = read_stream_parts()
    _s, _h, body = get(CONSOLE + "/api/state")
    after = json.loads(body)
    assert second[-1]["sequence"] > first[-1]["sequence"]
    frames_sent_before = int(
        (mid.get("stream_stats") or {}).get("frames_sent") or 0)
    frames_sent_after = int(
        (after.get("stream_stats") or {}).get("frames_sent") or 0)
    assert frames_sent_after > frames_sent_before, (
        frames_sent_before, frames_sent_after)

    relay = relay_round_trip(token)
    worker = relay["worker"]
    assert worker["health_status"] == 200, worker
    assert worker["perception_status"] == 200, worker
    assert worker["frame_count"] == relay["agent_frames_sent"], worker
    assert worker["frame_stale"] is False, worker
    assert worker["frame_age_ms"] < 1000, worker
    assert worker["rejections"]["frame_stale"] == 0, worker

    console = console_screenshot()
    assert "FRAME AGE" in console["frame_age_label"], console
    assert console["preview_distinct_colors"] > 20, console

    proof = {
        "ok": True,
        "version": state.get("version"),
        "armed": state.get("armed"),
        "stream_first_sequences": sequences,
        "stream_first_ages_ms": ages,
        "stream_capture_ms": [part.get("capture_ms") for part in first],
        "stream_encode_ms": [part.get("encode_ms") for part in first],
        "stream_second_last_sequence": second[-1]["sequence"],
        "stream_second_ages_ms": [
            part["frame_age_ms"] for part in second],
        "frames_sent_before": frames_sent_before,
        "frames_sent_after": frames_sent_after,
        "last_frame_age_ms": (
            after.get("stream_stats") or {}).get("last_frame_age_ms"),
        "relay": relay,
        "console": console,
        "microphone_started": False,
        "relay_gate_configured": False,
    }
    out = HERE / "PROOF_FRAME_STREAM.json"
    out.write_text(json.dumps(proof, indent=2), encoding="ascii")
    print(json.dumps(proof, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

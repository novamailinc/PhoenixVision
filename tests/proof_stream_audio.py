#!/usr/bin/env python3
"""Rehearsal proof for continuous visual streaming and streamed audio.

Runs entirely in this environment with a synthetic changing screen and
synthetic speech. No PC install, no PC test, no real microphone, no
real screen. Output is one JSON record with measured numbers.
"""

import json
import math
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))

from phoenixstream import VisualStreamEngine, plan_crop
from phoenixaudio import StreamedAudioEngine


def changing_frame(width, height, step):
    pixels = bytearray(width * height * 4)
    for y in range(height):
        for x in range(width):
            offset = (y * width + x) * 4
            pixels[offset] = (x + step * 7) % 256
            pixels[offset + 1] = (y + step * 3) % 256
            pixels[offset + 2] = 90
            pixels[offset + 3] = 255
    box_x = (step * 23) % max(1, width - 120)
    for y in range(80, 200):
        for x in range(box_x, box_x + 120):
            offset = (y * width + x) * 4
            pixels[offset : offset + 4] = bytes((255, 255, 255, 255))
    return bytes(pixels)


def pcm_tone(seconds, amplitude=0.4, rate=16000):
    out = bytearray()
    for index in range(int(seconds * rate)):
        value = int(math.sin(2 * math.pi * 440 * index / rate) * amplitude * 32767)
        out.extend(value.to_bytes(2, "little", signed=True))
    return bytes(out)


def main():
    width, height = 640, 360
    visual = VisualStreamEngine(heartbeat_seconds=5.0)
    ages = []
    phases = {}
    started = time.time()
    frames_offered = 60
    for step in range(frames_offered):
        if step == 20:
            visual.mark_action("click subject")
        if step < 20 or step >= 35:
            frame = changing_frame(width, height, min(step, 19) if step < 35 else 40)
        else:
            frame = changing_frame(width, height, step)
        packet = visual.ingest(
            0, 0, width, height, frame,
            rectangles=[{"left": 0, "top": 0, "right": 200, "bottom": 60}],
            context_width=480,
        )
        if packet is not None:
            ages.append(packet.age_ms())
            phases[packet.phase] = phases.get(packet.phase, 0) + 1
        time.sleep(0.01)
    crop = plan_crop(0, 0, width, height, center_x=320, center_y=180, crop_width=480, crop_height=320)
    crop_packet = visual.crop_packet(0, 0, width, height, changing_frame(width, height, 61), crop)
    visual_state = visual.state()

    audio = StreamedAudioEngine(mode="drive")
    audio_events = audio.feed_pcm(pcm_tone(0.6))
    features = [event for event in audio_events if event.get("event") == "acoustic_feature"]
    partials = [
        "open my browser",
        "open my browser go to github",
        "open my browser go to github find my agt repository and",
    ]
    plan_events = []
    for text in partials:
        plan_events.extend(audio.feed_transcript(text, partial=True))
    early = [event for event in plan_events if event.get("event") == "early_plan"]
    audio.set_speaking_output(True)
    barge = audio.feed_transcript("wait show me the image instead", partial=True)
    cancelled = [event for event in barge if event.get("event") in ("plan_superseded", "plan_cancelled")]
    audio_state = audio.state()

    proof = {
        "ok": True,
        "version": "4.1.0",
        "rehearsal_only": True,
        "pc_install_or_test": False,
        "visual": {
            "frames_offered": frames_offered,
            "frames_sent": visual_state["frames_sent"],
            "frames_deduplicated": visual_state["frames_deduplicated"],
            "bytes_sent": visual_state["bytes_sent"],
            "bytes_saved": visual_state["bytes_saved"],
            "full_frame_bytes": visual_state["full_frame_bytes"],
            "average_frame_age_ms": round(sum(ages) / len(ages), 2) if ages else 0,
            "max_frame_age_ms": max(ages) if ages else 0,
            "phases": phases,
            "temporal_timeline": visual_state["temporal"]["timeline"],
            "context_profile": visual_state["context_profile"],
            "encoder": visual_state["encoder"],
            "buffer": visual_state["buffer"],
            "crop": crop_packet.metadata(),
            "elapsed_seconds": round(time.time() - started, 2),
        },
        "audio": {
            "acoustic_features": len(features),
            "voice_active_features": sum(1 for feature in features if feature.get("voice_active")),
            "partials": partials,
            "early_plans": len(early),
            "early_executable": sum(1 for event in early if event.get("executable_now")),
            "first_early_steps": early[0]["plan"]["steps"] if early else [],
            "cancellations": len(cancelled),
            "barge_ins": audio_state["barge_ins"],
            "planner": audio_state["planner"],
            "vad": audio_state["vad"],
        },
    }
    print(json.dumps(proof, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

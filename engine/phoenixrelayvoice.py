#!/usr/bin/env python3
"""Live phone voice relay bridge into a local Phoenix Vision engine.

Polls the gated Cloudflare relay transcript queue and latest phone
audio, forwards only fresh real phone events after a baseline, and
posts real PCM plus final transcript into the local engine. It does
not invent speech, PCM, or commands.
"""
from __future__ import annotations

import gzip
import http.client
import json
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List


def _decode_json(body: bytes) -> Dict[str, Any]:
    if body[:2] == b"\x1f\x8b":
        body = gzip.decompress(body)
    value = json.loads(body)
    if not isinstance(value, dict):
        raise ValueError("relay reply is not a JSON object")
    return value


def _read_json(reply: Any) -> Dict[str, Any]:
    try:
        return _decode_json(reply.read())
    except http.client.IncompleteRead as exc:
        # The egress path can report a longer Content Length than the
        # complete gzip body it delivered. Salvage only when the bytes
        # already received decode as one complete JSON object.
        return _decode_json(exc.partial)


def _get_json(url: str, token: str) -> Dict[str, Any]:
    last = None
    for attempt in range(10):
        request = urllib.request.Request(url, headers={
            "Authorization": "Bearer " + token,
            "Accept-Encoding": "gzip",
            "Connection": "close",
            "User-Agent": "Mozilla/5.0 PhoenixVision/5.0.11"})
        try:
            with urllib.request.urlopen(request, timeout=20) as reply:
                return _read_json(reply)
        except Exception as exc:
            last = exc
            time.sleep(min(0.15 * (attempt + 1), 1.0))
    raise last


def _post_json(url: str, payload: Dict[str, Any],
               token: str) -> Dict[str, Any]:
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode(), method="POST",
        headers={"Authorization": "Bearer " + token,
                 "Content-Type": "application/json",
                 "Accept-Encoding": "gzip",
                 "Connection": "close",
                 "User-Agent": "Mozilla/5.0 PhoenixVision/5.0.11"})
    with urllib.request.urlopen(request, timeout=20) as reply:
        return _read_json(reply)


class RelayVoiceBridge:
    def __init__(self, relay_base: str, gate_token: str,
                 engine_base: str, engine_token: str,
                 baseline_sequence: int = -1):
        self.relay = relay_base.rstrip("/")
        self.gate = gate_token
        self.engine = engine_base.rstrip("/")
        self.engine_token = engine_token
        self.baseline = baseline_sequence
        self.forwarded: List[Dict[str, Any]] = []
        self._last_partial = ""

    def prime(self) -> int:
        health = _get_json(self.relay + "/health", self.gate)
        transcript = health.get("transcript") or {}
        self.baseline = int(transcript.get("last_sequence") or 0)
        return self.baseline

    def poll_once(self) -> List[Dict[str, Any]]:
        if self.baseline < 0:
            self.prime()
            return []
        payload = _get_json(
            self.relay + "/transcript-events?after=%d" % self.baseline,
            self.gate)
        recent = payload.get("events") or []
        fresh = [event for event in recent
                 if int(event.get("sequence") or 0) > self.baseline
                 and str(event.get("source", "")).startswith("phone")]
        results = []
        for event in sorted(fresh, key=lambda item: int(
                item.get("sequence") or 0)):
            sequence = int(event["sequence"])
            partial = bool(event.get("partial"))
            text = str(event.get("text") or "").strip()
            if partial and (not text or text == self._last_partial):
                self.baseline = max(self.baseline, sequence)
                continue
            audio_forwarded = False
            try:
                audio = _get_json(self.relay + "/latest-audio", self.gate)
                pcm = audio.get("pcm_base64") or ""
                if not partial and pcm and str(audio.get("source", "")).startswith(
                        "phone"):
                    _post_json(self.engine + "/microphone/browser", {
                        "pcm_base64": pcm,
                        "sample_rate": 16000, "channels": 1,
                        "permission": "granted",
                        "device_label": event.get(
                            "device_label", "Phone microphone"),
                    }, self.engine_token)
                    audio_forwarded = True
            except Exception:
                audio_forwarded = False
            if text:
                _post_json(self.engine + "/microphone/transcript", {
                    "available": True, "status": "listening",
                    "partial_text": text if partial else "",
                    "final_text": "" if partial else text,
                    "device_label": event.get(
                        "device_label", "Phone microphone"),
                    "source": event.get("source"),
                    "relay_sequence": sequence,
                }, self.engine_token)
            self.baseline = max(self.baseline, sequence)
            self._last_partial = text if partial else ""
            record = {"sequence": sequence, "text": text,
                      "partial": partial,
                      "source": event.get("source"),
                      "device_label": event.get("device_label"),
                      "audio_forwarded": audio_forwarded,
                      "received_at_ms": event.get("received_at_ms")}
            self.forwarded.append(record)
            results.append(record)
        return results

    def run(self, seconds: float = 900.0,
            poll_seconds: float = 0.25) -> List[Dict[str, Any]]:
        deadline = time.monotonic() + seconds
        if self.baseline < 0:
            self.prime()
        while time.monotonic() < deadline:
            self.poll_once()
            time.sleep(poll_seconds)
        return self.forwarded


def main() -> int:
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--relay", default="https://cursor.kilomene1960.workers.dev")
    parser.add_argument("--gate-file", required=True)
    parser.add_argument("--engine", default="http://127.0.0.1:8765")
    parser.add_argument("--engine-token-file", required=True)
    parser.add_argument("--seconds", type=float, default=900.0)
    parser.add_argument("--journal", default="")
    args = parser.parse_args()
    bridge = RelayVoiceBridge(
        args.relay,
        Path(args.gate_file).expanduser().read_text(
            encoding="utf-8-sig").strip(),
        args.engine,
        Path(args.engine_token_file).expanduser().read_text(
            encoding="utf-8-sig").strip())
    baseline = bridge.prime()
    print(json.dumps({"baseline_sequence": baseline}), flush=True)
    deadline = time.monotonic() + args.seconds
    while time.monotonic() < deadline:
        try:
            records = bridge.poll_once()
        except Exception as exc:
            print(json.dumps({"bridge_error": str(exc)[:300]}), flush=True)
            time.sleep(1)
            continue
        for record in records:
            print(json.dumps({"forwarded": record}), flush=True)
            if args.journal:
                with Path(args.journal).open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(record) + "\n")
        time.sleep(0.25)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

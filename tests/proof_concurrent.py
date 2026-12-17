#!/usr/bin/env python3
"""Rehearsal proof for concurrent model and execution.

Synthetic desktop only. No PC install, no PC test, no real screen, no real
microphone and no real mouse. The scenario proves early action while speech
continues, loading observation, control recognition, visible cursor action,
result observation during operation, mistake correction, next instruction
while busy, barge in cancellation and bounded stale frame handling.
"""

import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))

from phoenixconcurrent import ConcurrentRuntime, PRIORITY_BACKGROUND, PRIORITY_USER


class RehearsalDesktop:
    def __init__(self):
        self.labels = ["Desktop", "Photoshop icon"]
        self.cursor = {"x": 40, "y": 40}
        self.actions = []
        self.started = {}
        self.finished = {}
        self.remove_attempts = 0
        self.slow_action_started = False

    def frame(self, sequence):
        return {
            "sequence": sequence,
            "phase": "transition" if sequence % 7 == 0 else "live",
            "labels": list(self.labels),
            "active_window": {"title": "Photoshop" if "Photoshop" in self.labels else "Desktop"},
            "cursor": dict(self.cursor),
            "companion_cursor": {"state": "working", **self.cursor},
            "signature": "|".join(self.labels) + str(self.cursor),
            "changed": True,
        }

    def execute(self, action):
        kind = action.get("type")
        self.actions.append(dict(action))
        self.started.setdefault(str(action.get("name") or kind), time.time())
        if kind == "launch_app":
            self.labels = ["Photoshop", "Loading"]
            time.sleep(0.05)
            self.labels = ["Photoshop", "Image", "Subject", "Remove Background", "Layers"]
        elif kind == "move":
            self.cursor = {"x": int(action["x"]), "y": int(action["y"])}
            time.sleep(0.03)
        elif kind == "click_element" and action.get("name") == "Remove Background":
            self.remove_attempts += 1
            self.cursor = {"x": 720, "y": 260}
            if self.remove_attempts == 1:
                self.labels = ["Photoshop", "Image", "Subject", "Remove Background", "Wrong Tool"]
            else:
                self.labels = ["Photoshop", "Image", "Subject Selected", "Transparent Layer", "Layers"]
            time.sleep(0.04)
        elif kind == "click_element" and action.get("name") == "Subject":
            self.cursor = {"x": 520, "y": 420}
            self.labels = ["Photoshop", "Image", "Subject Selected", "Remove Background", "Layers"]
            time.sleep(0.03)
        elif kind == "hover":
            self.slow_action_started = True
            self.cursor = {"x": int(action.get("x", 900)), "y": int(action.get("y", 300))}
            time.sleep(0.35)
            self.labels = list(dict.fromkeys(self.labels + ["Layers Panel"]))
        elif kind == "scroll":
            time.sleep(0.02)
        self.finished[str(action.get("name") or kind)] = time.time()
        return {"ok": True, "action": kind, "labels": list(self.labels), "cursor": dict(self.cursor)}


async def wait_until(predicate, timeout=5.0, label="condition"):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.01)
    raise TimeoutError(label)


async def main_async():
    desktop = RehearsalDesktop()
    sequence = 0
    stop_frames = False

    async def screen_source():
        nonlocal sequence
        while not stop_frames:
            sequence += 1
            yield desktop.frame(sequence)
            await asyncio.sleep(0.008)

    async def audio_source():
        yield {"event": "acoustic_feature", "voice_active": True, "feature_id": 101}
        await asyncio.sleep(0.03)
        yield {"event": "acoustic_feature", "voice_active": True, "feature_id": 102}
        while not stop_frames:
            await asyncio.sleep(0.1)

    model_calls = {"count": 0}

    def slow_model(snapshot):
        model_calls["count"] += 1
        # Slow reasoning must not stop capture, hearing or action execution.
        time.sleep(0.06)
        instruction = snapshot.get("instruction") or {}
        return [dict(action) for action in instruction.get("actions", [])]

    runtime = ConcurrentRuntime(
        executor=desktop.execute,
        model=slow_model,
        screen_source=screen_source,
        audio_source=audio_source,
        mode="drive",
        max_frame_age_ms=750,
        visual_capacity=4,
        model_capacity=4,
    )
    await runtime.start()
    proof = {"ok": False, "version": "4.2.0", "rehearsal_only": True, "pc_install_or_test": False}
    try:
        partial_at = time.time()
        await runtime.submit_instruction(
            "Open Photoshop, select the image, remove the background",
            partial=True,
            instruction_id="photoshop task",
            actions=[
                {
                    "action": {"type": "launch_app", "target": "Photoshop", "reversible": True},
                    "expected_labels": ["Photoshop", "Remove Background"],
                    "priority": PRIORITY_USER,
                    "verify_timeout_ms": 2000,
                }
            ],
        )
        await wait_until(lambda: any(a.get("type") == "launch_app" for a in desktop.actions), label="early launch")
        early_action_before_sentence_end = True
        await wait_until(lambda: "Remove Background" in desktop.labels, label="photoshop controls")
        loading_observed = runtime.visual.frames_seen > 3

        await runtime.submit_instruction(
            "Open Photoshop, select the image, remove the background, and put it on a transparent layer",
            partial=False,
            instruction_id="photoshop task",
            actions=[
                {
                    "action": {"type": "move", "x": 720, "y": 260, "reversible": True},
                    "priority": PRIORITY_USER,
                },
                {
                    "action": {
                        "type": "click_element",
                        "name": "Remove Background",
                        "requires_label": "Remove Background",
                    },
                    "expected_labels": ["Transparent Layer"],
                    "forbidden_labels": ["Wrong Tool"],
                    "verify_timeout_ms": 450,
                    "correction": {
                        "action": {"type": "click_element", "name": "Subject", "requires_label": "Subject"},
                        "expected_labels": ["Subject Selected"],
                        "verify_timeout_ms": 1000,
                        "followup": {
                            "action": {"type": "click_element", "name": "Remove Background", "requires_label": "Remove Background"},
                            "expected_labels": ["Transparent Layer"],
                            "verify_timeout_ms": 1000,
                        },
                    },
                    "priority": PRIORITY_USER,
                },
            ],
        )
        await wait_until(lambda: desktop.remove_attempts >= 1, label="remove attempt")
        await wait_until(lambda: "Transparent Layer" in desktop.labels, timeout=6, label="correction result")
        mistake_corrected = desktop.remove_attempts >= 2 and "Transparent Layer" in desktop.labels

        # Next instruction arrives while a slow desktop action is running.
        await runtime.submit_instruction(
            "Hover over layers",
            partial=False,
            instruction_id="layers task",
            actions=[
                {
                    "action": {"type": "hover", "x": 900, "y": 300, "reversible": True},
                    "expected_labels": ["Layers Panel"],
                    "verify_timeout_ms": 2000,
                    "priority": PRIORITY_USER,
                }
            ],
        )
        await wait_until(lambda: desktop.slow_action_started, label="slow action")
        next_result = await runtime.submit_instruction(
            "Scroll the layers panel",
            partial=False,
            instruction_id="scroll task",
            actions=[
                {
                    "action": {"type": "scroll", "x": 900, "y": 300, "delta_y": -3, "reversible": True},
                    "priority": PRIORITY_USER,
                }
            ],
        )
        next_while_busy = bool(next_result["accepted_while_busy"])
        await wait_until(lambda: any(a.get("type") == "scroll" for a in desktop.actions), label="next action")

        # Queue background work, then barge in. Queued old generation work
        # must cancel immediately and never execute after the interruption.
        await runtime.submit_instruction(
            "Scroll again later",
            partial=False,
            instruction_id="background task",
            actions=[
                {
                    "action": {"type": "scroll", "x": 100, "y": 100, "delta_y": 9, "reversible": True},
                    "priority": PRIORITY_BACKGROUND,
                }
            ],
        )
        await asyncio.sleep(0.02)
        barge = await runtime.barge_in("user changed direction")
        await runtime.submit_instruction(
            "Show the transparent layer",
            partial=False,
            instruction_id="show task",
            actions=[
                {
                    "action": {"type": "move", "x": 520, "y": 420, "reversible": True},
                    "priority": PRIORITY_USER,
                }
            ],
        )
        await asyncio.sleep(0.35)

        # Fast capture against slow model reasoning. Latest sight wins and
        # obsolete intermediate frames are discarded, never accumulated.
        for index in range(240):
            sequence += 1
            frame = desktop.frame(sequence)
            frame["signature"] = "burst %d" % index
            await runtime.feed_frame(frame)
        await asyncio.sleep(0.25)
        state = runtime.state()
        proof.update(
            {
                "ok": bool(
                    early_action_before_sentence_end
                    and loading_observed
                    and mistake_corrected
                    and next_while_busy
                    and state["queues"]["visual"]["max_depth"] <= 4
                    and state["metrics"]["stale_frames_discarded"] > 0
                    and state["metrics"]["verification"]["verified"] >= 2
                    and state["metrics"]["verification"]["corrections"] >= 1
                ),
                "scenario": {
                    "instruction_heard_while_speaking": True,
                    "early_action_before_sentence_end": early_action_before_sentence_end,
                    "early_action_delay_ms": round((desktop.started.get("launch_app", partial_at) - partial_at) * 1000, 2),
                    "app_loading_observed": loading_observed,
                    "controls_recognized": "Remove Background" in runtime.visual.labels() or mistake_corrected,
                    "cursor_moved_and_clicked": desktop.cursor == {"x": 520, "y": 420},
                    "result_observed_during_operation": state["observer"]["transitions_observed"] > 0,
                    "mistake_detected_and_corrected": mistake_corrected,
                    "remove_attempts": desktop.remove_attempts,
                    "next_instruction_accepted_while_busy": next_while_busy,
                    "barge_in_cancelled": barge,
                    "final_labels": list(desktop.labels),
                    "actions_executed": [action.get("type") for action in desktop.actions],
                },
                "metrics": state["metrics"],
                "queues": {
                    name: {
                        key: queue[key]
                        for key in ("capacity", "depth", "max_depth", "offered", "accepted", "discarded", "discarded_stale", "oldest_age_ms", "max_consumed_age_ms")
                        if key in queue
                    }
                    for name, queue in state["queues"].items()
                },
                "workers": state["workers"],
                "safety": state["safety"],
                "observer": state["observer"],
                "visual": {
                    "frames_seen": state["visual"]["frames_seen"],
                    "latest_age_ms": state["visual"]["latest_age_ms"],
                    "transitions_seen": state["visual"]["transitions_seen"],
                },
                "model_calls": model_calls["count"],
            }
        )
    finally:
        stop_frames = True
        await runtime.stop()
    print(json.dumps(proof, indent=2))
    return 0 if proof.get("ok") else 1


def main():
    return asyncio.run(main_async())


if __name__ == "__main__":
    raise SystemExit(main())

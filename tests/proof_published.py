#!/usr/bin/env python3
"""Rehearsal proof for the published interaction controller."""

import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import phoenixcontroller as pc


def main():
    labels = []
    executed = []
    attempts = {"remove": 0}

    def execute(action):
        executed.append(action.name)
        if action.name == "Remove background":
            attempts["remove"] += 1
            if attempts["remove"] > 1:
                labels.append("Transparent Layer")
        if action.payload.get("label"):
            labels.append(action.payload["label"])
        return {"ok": True}

    with tempfile.TemporaryDirectory() as folder:
        state = Path(folder) / "controller.json"
        controller = pc.PersistentController(state, executor=execute, observer=lambda: list(labels))
        controller.heartbeat("visual stream", "live")
        controller.heartbeat("audio stream", "live")
        controller.heartbeat("action executor", "ready")
        controller.arm(scope="full", full_takeover=True, mode="drive")
        heard = controller.instruction("Open Photoshop, select the image, remove the background")
        controller.schedule("Open Photoshop", "launch", payload={"label": "Photoshop Loading"})
        controller.schedule("Select subject", "click", payload={"x": 640, "y": 420, "label": "Subject Selected"}, expect="Subject Selected")
        controller.schedule("Remove background", "click", payload={"x": 760, "y": 300}, expect="Transparent Layer")
        controller.schedule("Background tidy", "observe", priority="background")
        results = []
        while controller.health()["queue_depth"]:
            results.append(controller.run_next(frame_age_ms=42))
            if len(results) > 12:
                break
        controller.schedule("Old queued click", "click")
        interrupt = controller.interrupt("Barge in changed direction")
        controller.schedule("Save transparent image", "key", payload={"label": "Saved"}, expect="Saved")
        results.append(controller.run_next(frame_age_ms=35))
        restored = pc.PersistentController(state, executor=execute, observer=lambda: list(labels))
        proof = {
            "ok": True,
            "version": pc.VERSION,
            "rehearsal_only": True,
            "pc_install_or_test": False,
            "instruction": heard,
            "executed": executed,
            "results": results,
            "labels": labels,
            "interrupt": interrupt,
            "metrics": controller.metrics.snapshot(),
            "tray": controller.tray_payload(),
            "restart": {
                "recovered": restored.recovered,
                "armed_after_restart": restored.armed,
                "full_takeover_after_restart": restored.full_takeover,
                "last_instruction": restored.last_instruction,
                "note": restored.recovery_note,
            },
            "update_check": pc.check_for_update(fetcher=lambda url: {"version": pc.VERSION}),
            "relay": pc.relay_health(fetcher=lambda url: {"ok": True}),
            "finished_at": time.time(),
        }
        print(json.dumps(proof, indent=2))
        return 0


if __name__ == "__main__":
    raise SystemExit(main())

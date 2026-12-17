"""Live composite validity proof, 120 cycles on a real X display.

A real Tk application moves, resizes, hides, restores, opens dialogs,
shows loading states and changes editor and list content. Every cycle
the reconstructed composite is compared against a fresh full capture
of the same desktop state. Tolerance for JPEG transport: mean
absolute channel difference at most 3.0 and at most 2 percent of
pixels differing by more than 24 in any channel. Raw shadow
verification inside the engine is pixel exact before encode, and any
damage gap forces a full frame resync instead of stale tiles.
Dropped tile injection proves a partial batch never publishes.
"""

import json
import os
import statistics
import subprocess
import sys
import time

ENGINE = os.path.join(os.path.dirname(__file__), "..", "engine")
sys.path.insert(0, os.path.abspath(ENGINE))
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def ensure_display():
    if os.environ.get("DISPLAY"):
        return os.environ["DISPLAY"], None
    proc = subprocess.Popen(
        ["Xvfb", ":96", "-screen", "0", "1920x1080x24"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1.0)
    os.environ["DISPLAY"] = ":96"
    return ":96", proc


def stats(values):
    if not values:
        return {}
    ordered = sorted(values)
    return {
        "mean": round(statistics.mean(values), 3),
        "median": round(statistics.median(values), 3),
        "p95": round(ordered[min(len(ordered) - 1,
                                  int(len(ordered) * 0.95))], 3),
        "max": round(max(values), 3),
        "count": len(values),
    }


def main():
    display, xvfb = ensure_display()
    import numpy as np
    import tkinter as tk
    from PIL import Image
    from phoenixstream import CompositeAssembler, VisualStreamEngine
    from phoenixx11 import X11Backend

    root = tk.Tk()
    root.title("Phoenix Composite Proof")
    root.geometry("900x600+120+90")
    status = tk.Label(root, text="Loading workspace", font=("Sans", 18))
    status.pack(pady=8)
    canvas = tk.Canvas(root, width=620, height=300, bg="#dddddd")
    canvas.pack()
    canvas.create_rectangle(60, 50, 420, 240, fill="#c0392b")
    editor = tk.Entry(root, font=("Sans", 14), width=50)
    editor.pack(pady=6)
    listing = tk.Listbox(root, height=4, width=40)
    for name in ("photo.png", "notes.txt", "report.pdf", "song.wav"):
        listing.insert("end", name)
    listing.pack()
    root.update()

    backend = X11Backend(display)
    engine = VisualStreamEngine()
    assembler = CompositeAssembler()
    cycles = 120
    results = []
    stage = {"capture_ms": [], "ingest_ms": [], "assemble_ms": [],
             "observation_ready_ms": []}
    tile_cycles = full_cycles = dropped_injections = 0
    dialog = None

    def fresh_compare():
        frame = backend.capture_frame()
        info = frame["info"]
        raw = frame["pixels"]
        mode = "BGRA" if frame.get("pixel_format") == "BGRA" else "RGBA"
        fresh = Image.frombytes(
            "RGBA", (info.width, info.height), raw, "raw", mode).convert("RGB")
        a = np.asarray(assembler.image).astype(int)
        b = np.asarray(fresh).astype(int)
        diff = np.abs(a - b)
        return float(diff.mean()), float((diff.max(axis=2) > 24).mean())

    for cycle in range(cycles):
        kind = cycle % 8
        if kind == 0:
            root.geometry("900x600+%d+%d" % (80 + (cycle * 37) % 700,
                                             60 + (cycle * 53) % 320))
            status.config(text="Window moved cycle %d" % cycle)
        elif kind == 1:
            root.geometry("%dx%d+150+110" % (760 + (cycle * 29) % 420,
                                             520 + (cycle * 17) % 260))
            status.config(text="Window resized cycle %d" % cycle)
        elif kind == 2:
            root.withdraw()
            status.config(text="Hidden cycle %d" % cycle)
        elif kind == 3:
            root.deiconify()
            status.config(text="Restored cycle %d" % cycle)
        elif kind == 4:
            if dialog is None or not dialog.winfo_exists():
                dialog = tk.Toplevel(root)
                dialog.title("Unexpected dialog")
                tk.Label(dialog, text="Confirm save cycle %d" % cycle,
                         font=("Sans", 16)).pack(padx=30, pady=20)
                tk.Button(dialog, text="Save").pack(pady=10)
            dialog.geometry("380x200+%d+%d" % (300 + cycle % 400,
                                               200 + cycle % 300))
            status.config(text="Dialog open cycle %d" % cycle)
        elif kind == 5:
            if dialog is not None and dialog.winfo_exists():
                dialog.destroy()
            dialog = None
            status.config(text="Loading step %d of 8" % (cycle % 8))
            canvas.delete("all")
            canvas.create_rectangle(40, 40, 40 + (cycle * 41) % 560, 260,
                                    fill="#2471a3")
        elif kind == 6:
            editor.delete(0, "end")
            editor.insert(0, "editor exact text cycle %d" % cycle)
            listing.selection_clear(0, "end")
            listing.selection_set(cycle % 4)
            status.config(text="Editor changed cycle %d" % cycle)
        else:
            root.geometry("900x600+%d+%d" % (500 - (cycle * 23) % 380,
                                             300 - (cycle * 31) % 220))
            status.config(text="Rapid layout cycle %d" % cycle)
        root.update_idletasks()
        root.update()
        time.sleep(0.01)

        started = time.perf_counter()
        frame = backend.capture_frame()
        capture_done = time.perf_counter()
        info = frame["info"]
        damage = frame.get("damage_regions")
        packets = []
        if damage and not engine.needs_resync:
            packets = engine.ingest_damage_tiles(
                info.origin_x, info.origin_y, info.width, info.height,
                frame["pixels"], damage, quality=85,
                capture_method=str(frame.get("capture_method", "")),
                capture_ms=float(frame.get("capture_ms", 0.0)),
                captured_monotonic=float(frame["captured_monotonic"]),
                captured_epoch=float(frame["captured_epoch"]),
                pixel_format=str(frame.get("pixel_format", "RGBA")))
        if packets:
            tile_cycles += 1
        else:
            packet = engine.ingest(
                info.origin_x, info.origin_y, info.width, info.height,
                frame["pixels"], context_width=info.width, quality=85,
                force=True, damage_regions=damage,
                capture_method=str(frame.get("capture_method", "")),
                capture_ms=float(frame.get("capture_ms", 0.0)),
                captured_monotonic=float(frame["captured_monotonic"]),
                captured_epoch=float(frame["captured_epoch"]),
                pixel_format=str(frame.get("pixel_format", "RGBA")),
                composite_base=True)
            packets = [packet]
            full_cycles += 1
        ingest_done = time.perf_counter()

        # Every 25 cycles, drop the last tile of a multi tile batch
        # and prove nothing partial publishes, then resync.
        if cycle % 25 == 24 and len(packets) > 1:
            published_before = assembler.published_count
            for packet in packets[:-1]:
                result = assembler.feed(packet.metadata(), packet.data)
            assert result["status"] == "pending", result
            assert assembler.published_count == published_before
            dropped_injections += 1
            engine.request_resync("dropped tile injection in proof")
            frame = backend.capture_frame()
            info = frame["info"]
            packet = engine.ingest(
                info.origin_x, info.origin_y, info.width, info.height,
                frame["pixels"], context_width=info.width, quality=85,
                force=True, composite_base=True,
                pixel_format=str(frame.get("pixel_format", "RGBA")))
            packets = [packet]
            full_cycles += 1

        result = None
        for packet in packets:
            result = assembler.feed(packet.metadata(), packet.data)
        assemble_done = time.perf_counter()
        assert result["status"] == "published", (cycle, result)
        mean_abs, bad = fresh_compare()
        ok = mean_abs <= 3.0 and bad <= 0.02
        results.append({"cycle": cycle, "kind": kind,
                        "frame_kind": packets[0].frame_kind,
                        "tiles": len(packets) if packets[0].frame_kind == "tile" else 0,
                        "mean_abs_diff": round(mean_abs, 4),
                        "bad_pixel_fraction": round(bad, 5),
                        "within_tolerance": ok})
        assert ok, (cycle, mean_abs, bad)
        stage["capture_ms"].append((capture_done - started) * 1000)
        stage["ingest_ms"].append((ingest_done - capture_done) * 1000)
        stage["assemble_ms"].append((assemble_done - ingest_done) * 1000)
        stage["observation_ready_ms"].append(
            (assemble_done - started) * 1000)

    proof = {
        "version": "4.7.0",
        "display": display,
        "cycles": cycles,
        "cycles_within_tolerance": sum(
            1 for r in results if r["within_tolerance"]),
        "tile_cycles": tile_cycles,
        "full_resync_cycles": full_cycles,
        "dropped_tile_injections": dropped_injections,
        "shadow_mismatches_forced_resync": engine.shadow_mismatches,
        "engine_composite": engine.state()["composite"],
        "assembler": assembler.state(),
        "mean_abs_diff": stats([r["mean_abs_diff"] for r in results]),
        "bad_pixel_fraction": stats(
            [r["bad_pixel_fraction"] for r in results]),
        "stage_ms": {key: stats(values) for key, values in stage.items()},
        "tolerance": {
            "mean_abs_channel_diff_max": 3.0,
            "bad_pixel_fraction_max": 0.02,
            "bad_pixel_channel_diff_over": 24,
            "raw_shadow_verification": "pixel exact before encode",
        },
        "scenarios": ["window movement", "window resizing",
                      "exposure of covered areas", "disappearance",
                      "restoration", "unexpected dialog",
                      "loading state", "editor and list change",
                      "rapid layout change", "dropped tile injection"],
        "honest_limits": [
            "Tk application suite on Xvfb, no Photoshop browser or "
            "file manager on this Linux box",
            "No sound device on this machine, microphone unproven",
            "Windows PC unproven until qualification approval",
            "Host tool and model inference stages are outside this "
            "process and are not claimed from this proof",
        ],
    }
    out = os.path.join(ROOT, "PROOF_4_7_0.json")
    with open(out, "w") as handle:
        json.dump(proof, handle, indent=2)
    print(json.dumps(proof, indent=2))
    root.destroy()
    if xvfb:
        xvfb.terminate()


if __name__ == "__main__":
    main()

"""Stale damage tile composite validity tests.

Every scenario compares the reconstructed composite against a fresh
full capture of the same desktop state. Raw shadow verification is
pixel exact before encode. Decoded JPEG composite is compared with a
stated tolerance: mean absolute channel difference at most 2.0 and
at most 1 percent of pixels differing by more than 16 in any channel.
Flat colour test scenes decode far tighter than that bound.
"""

import os
import sys
import unittest

ENGINE = os.path.join(os.path.dirname(__file__), "..", "engine")
sys.path.insert(0, os.path.abspath(ENGINE))

from phoenixstream import CompositeAssembler, VisualStreamEngine  # noqa: E402
from phoenixtransport import DirectTransportServer  # noqa: E402
from phoenixagent import AgentSession  # noqa: E402

W, H = 960, 540
BG = (30, 30, 40)
WIN = (200, 60, 60)
WIN2 = (60, 200, 90)


def scene(window=None, colour=WIN):
    frame = bytearray(bytes([BG[0], BG[1], BG[2], 255]) * (W * H))
    if window:
        x, y, w, h = window
        for row in range(y, y + h):
            for col in range(x, x + w):
                i = (row * W + col) * 4
                frame[i:i + 4] = bytes([colour[0], colour[1], colour[2], 255])
    return bytes(frame)


def damage_for(old, new):
    rects = []
    if old:
        rects.append({"x": old[0], "y": old[1], "width": old[2], "height": old[3]})
    if new:
        rects.append({"x": new[0], "y": new[1], "width": new[2], "height": new[3]})
    return rects


def compare(assembler, fresh_rgba):
    import numpy as np
    from PIL import Image
    fresh = Image.frombytes("RGBA", (W, H), fresh_rgba).convert("RGB")
    a = np.asarray(assembler.image).astype(int)
    b = np.asarray(fresh).astype(int)
    diff = np.abs(a - b)
    mean_abs = float(diff.mean())
    bad = float((diff.max(axis=2) > 16).mean())
    return mean_abs, bad


class CompositeValidityTest(unittest.TestCase):
    def setUp(self):
        self.engine = VisualStreamEngine()
        self.assembler = CompositeAssembler()

    def full(self, frame):
        packet = self.engine.ingest(
            0, 0, W, H, frame, context_width=W, force=True,
            composite_base=True, quality=92)
        result = self.assembler.feed(packet.metadata(), packet.data)
        self.assertEqual(result["status"], "published")
        self.assert_matches(frame)
        return packet

    def tiles(self, frame, rects, shuffle=False):
        packets = self.engine.ingest_damage_tiles(
            0, 0, W, H, frame, rects, quality=92)
        self.assertTrue(packets, "tile batch refused: %s"
                        % self.engine.resync_reason)
        ordered = list(reversed(packets)) if shuffle else packets
        result = None
        for packet in ordered:
            result = self.assembler.feed(packet.metadata(), packet.data)
        self.assertEqual(result["status"], "published")
        self.assert_matches(frame)
        return packets

    def assert_matches(self, frame):
        mean_abs, bad = compare(self.assembler, frame)
        self.assertLessEqual(mean_abs, 2.0)
        self.assertLessEqual(bad, 0.01)

    def test_window_move_exposes_covered_area(self):
        old = (100, 80, 300, 200)
        new = (520, 260, 300, 200)
        self.full(scene(old))
        self.tiles(scene(new), damage_for(old, new))

    def test_window_resize(self):
        old = (100, 80, 300, 200)
        new = (100, 80, 520, 340)
        self.full(scene(old))
        self.tiles(scene(new), damage_for(old, new))
        smaller = (100, 80, 180, 120)
        self.tiles(scene(smaller), damage_for(new, smaller))

    def test_disappearance_and_restoration(self):
        win = (200, 150, 320, 220)
        self.full(scene(win))
        self.tiles(scene(None), damage_for(win, None))
        self.tiles(scene(win, WIN2), damage_for(None, win))

    def test_rapid_consecutive_layout_changes(self):
        positions = [(40, 40, 260, 180), (420, 60, 260, 180),
                     (120, 300, 260, 180), (600, 280, 260, 180),
                     (300, 160, 260, 180)]
        self.full(scene(positions[0]))
        for old, new in zip(positions, positions[1:]):
            self.tiles(scene(new), damage_for(old, new))

    def test_damage_rectangles_out_of_order(self):
        old = (80, 60, 280, 190)
        new = (560, 270, 280, 190)
        self.full(scene(old))
        rects = list(reversed(damage_for(old, new)))
        self.tiles(scene(new), rects, shuffle=True)

    def test_missing_damage_forces_resync_not_stale_tiles(self):
        old = (100, 80, 300, 200)
        new = (520, 260, 300, 200)
        self.full(scene(old))
        # Damage reports only the new location. The exposed old
        # region changed but is not covered, so tiles must refuse.
        packets = self.engine.ingest_damage_tiles(
            0, 0, W, H, scene(new), damage_for(None, new))
        self.assertEqual(packets, [])
        self.assertTrue(self.engine.needs_resync)
        self.assertGreater(self.engine.shadow_mismatches, 0)
        self.assertGreater(self.engine.last_shadow_diff_pixels, 0)
        # Resync full frame restores exact sight.
        self.full(scene(new))
        self.assertFalse(self.engine.needs_resync)

    def test_dropped_tile_never_publishes_partial(self):
        old = (400, 100, 300, 200)
        new = (460, 140, 300, 200)
        self.full(scene(old))
        packets = self.engine.ingest_damage_tiles(
            0, 0, W, H, scene(new), damage_for(old, new), quality=92)
        self.assertGreater(len(packets), 1)
        published_before = self.assembler.published_count
        for packet in packets[:-1]:  # last tile dropped in transit
            result = self.assembler.feed(packet.metadata(), packet.data)
        self.assertEqual(result["status"], "pending")
        self.assertEqual(self.assembler.published_count, published_before)
        # The stale composite still shows the old state, labelled by
        # its old sequence, never presented as the new observation.
        self.assert_matches(scene(old))

    def test_out_of_order_batches_publish_in_sequence_order(self):
        first = (60, 50, 300, 200)
        second = (420, 60, 300, 200)
        third = (240, 300, 300, 200)
        self.full(scene(first))
        batch_a = self.engine.ingest_damage_tiles(
            0, 0, W, H, scene(second), damage_for(first, second), quality=92)
        batch_b = self.engine.ingest_damage_tiles(
            0, 0, W, H, scene(third), damage_for(second, third), quality=92)
        # Batch B arrives first: held, not published over batch A gap.
        for packet in batch_b:
            result = self.assembler.feed(packet.metadata(), packet.data)
        self.assertEqual(result["status"], "pending")
        self.assert_matches(scene(first))
        for packet in batch_a:
            result = self.assembler.feed(packet.metadata(), packet.data)
        self.assertEqual(result["status"], "published")
        self.assertEqual(len(result["published_batches"]), 2)
        self.assert_matches(scene(third))

    def test_generation_mismatch_invalidates(self):
        win = (100, 80, 300, 200)
        self.full(scene(win))
        moved = (500, 250, 300, 200)
        packets = self.engine.ingest_damage_tiles(
            0, 0, W, H, scene(moved), damage_for(win, moved), quality=92)
        metadata = packets[0].metadata()
        metadata["composite_generation"] += 1
        result = self.assembler.feed(metadata, packets[0].data)
        self.assertEqual(result["status"], "invalid")
        self.assertTrue(result["needs_resync"])
        self.assertFalse(self.assembler.valid)


class TransportBatchAtomicTest(unittest.TestCase):
    def test_dropped_batch_is_whole_and_marks_resync(self):
        session = AgentSession(lambda a: {"ok": True},
                               lambda a, r: {"verified": True},
                               auth_token="t")
        server = DirectTransportServer(session, port=0)
        engine = VisualStreamEngine()
        full = engine.ingest(0, 0, W, H, scene((10, 10, 200, 120)),
                             context_width=W, force=True,
                             composite_base=True)
        server.push_screen_batch([(full.metadata(), full.data)])
        for step in range(4):
            frame = scene((60 + step * 90, 60, 300, 200))
            packets = engine.ingest_damage_tiles(
                0, 0, W, H, frame,
                [{"x": 0, "y": 0, "width": W, "height": 300}], quality=92)
            if packets:
                server.push_screen_batch(
                    [(p.metadata(), p.data) for p in packets])
        state = server.state()
        self.assertGreater(state["screen_batches_dropped"], 0)
        self.assertTrue(state["screen_resync_needed"])
        self.assertTrue(server.consume_resync_request())
        self.assertEqual(server.consume_resync_request(), "")
        # Every queued item is a whole batch, never a partial one.
        with server._screen_queue.condition:
            for frames, composite in server._screen_queue.items:
                self.assertGreaterEqual(len(frames), 1)


if __name__ == "__main__":
    unittest.main()

"""XShm and XDamage capture tests.

Pure tests run anywhere. Native tests run only when a real X display
is present in DISPLAY, and they assert the mechanism that actually
ran instead of assuming extensions exist.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "engine"))

from phoenixstream import VisualStreamEngine, resize_rgba  # noqa: E402
from phoenixx11 import WaylandRefusal, X11Backend, damage_tiles  # noqa: E402


class DamageTilesTest(unittest.TestCase):
    def test_rect_maps_to_touched_tiles_only(self):
        tiles = damage_tiles(
            [{"x": 250, "y": 190, "width": 120, "height": 80}],
            1920, 1080, tile=160)
        self.assertEqual(
            [(t["x"], t["y"]) for t in tiles],
            [(160, 160), (320, 160)])

    def test_empty_damage_no_tiles(self):
        self.assertEqual(damage_tiles([], 1920, 1080), [])

    def test_rect_clamped_to_screen(self):
        tiles = damage_tiles(
            [{"x": 1900, "y": 1070, "width": 500, "height": 500}],
            1920, 1080, tile=160)
        self.assertEqual(len(tiles), 1)
        self.assertEqual((tiles[0]["x"], tiles[0]["y"]), (1760, 960))
        self.assertEqual(tiles[0]["width"], 160)
        self.assertEqual(tiles[0]["height"], 120)


class StreamDamageTest(unittest.TestCase):
    def frame(self, value=0):
        return bytes([value, 0, 0, 255]) * (320 * 200)

    def test_empty_damage_deduplicates_and_saves_bytes(self):
        engine = VisualStreamEngine(heartbeat_seconds=60)
        first = engine.ingest(0, 0, 320, 200, self.frame(),
                              damage_regions=[{"x": 0, "y": 0,
                                               "width": 10, "height": 10}],
                              capture_method="MIT SHM XShmGetImage",
                              capture_ms=1.5)
        self.assertIsNotNone(first)
        self.assertEqual(first.capture_method, "MIT SHM XShmGetImage")
        self.assertEqual(first.metadata()["damage_regions"][0]["width"], 10)
        saved_before = engine.bytes_saved
        quiet = engine.ingest(0, 0, 320, 200, self.frame(),
                              damage_regions=[])
        self.assertIsNone(quiet)
        self.assertGreater(engine.bytes_saved, saved_before)

    def test_damage_regions_are_packet_regions(self):
        engine = VisualStreamEngine(heartbeat_seconds=60)
        engine.ingest(0, 0, 320, 200, self.frame(0), damage_regions=[])
        packet = engine.ingest(
            0, 0, 320, 200, self.frame(9),
            damage_regions=[{"x": 40, "y": 30, "width": 50, "height": 20}])
        self.assertIsNotNone(packet)
        self.assertEqual(packet.regions,
                         [{"x": 40, "y": 30, "width": 50, "height": 20}])

    def test_bgra_resize_swaps_channels_once(self):
        # One blue pixel in BGRA order: B=255 G=0 R=0 A=255.
        bgra = bytes([255, 0, 0, 255]) * (4 * 4)
        width, height, rgba = resize_rgba(4, 4, bgra, 2,
                                          pixel_format="BGRA")
        self.assertEqual((width, height), (2, 2))
        self.assertEqual(tuple(rgba[:4]), (0, 0, 255, 255))

    def test_crop_packet_region_privacy_paints(self):
        engine = VisualStreamEngine()
        crop = {"left": 100, "top": 50, "width": 40, "height": 30}
        packet = engine.crop_packet_region(
            bytes([200, 200, 200, 255]) * (40 * 30), crop,
            rectangles=[{"left": 100, "top": 50,
                         "right": 140, "bottom": 80}],
            capture_method="MIT SHM XShmGetImage", capture_ms=0.4)
        self.assertEqual(packet.phase, "crop")
        self.assertEqual(packet.redactions, 1)
        self.assertEqual(packet.capture_method, "MIT SHM XShmGetImage")


@unittest.skipUnless(os.environ.get("DISPLAY"),
                     "native X capture needs a real DISPLAY")
class NativeCaptureLiveTest(unittest.TestCase):
    def test_capture_frame_names_mechanism_and_damage(self):
        backend = X11Backend(os.environ["DISPLAY"])
        try:
            frame = backend.capture_frame()
            self.assertIn(frame["capture_method"],
                          ("MIT SHM XShmGetImage",
                           "Xlib get_image fallback"))
            self.assertEqual(len(frame["pixels"]),
                             frame["info"].width * frame["info"].height * 4)
            self.assertGreaterEqual(frame["sequence"], 1)
            state = backend.platform_state()
            self.assertIn("capture_path", state)
            changed = backend.changed_tiles()
            self.assertIn(changed["mechanism"],
                          ("XDamage regions", "tile signatures fallback"))
            if changed["mechanism"] == "tile signatures fallback":
                self.assertTrue(changed["fallback_reason"])
        finally:
            backend.close()


class WaylandRefusalTest(unittest.TestCase):
    def test_wayland_session_refused_plainly(self):
        old = dict(os.environ)
        os.environ["WAYLAND_DISPLAY"] = "wayland-1"
        os.environ["XDG_SESSION_TYPE"] = "wayland"
        try:
            with self.assertRaises(WaylandRefusal):
                X11Backend()
        finally:
            os.environ.clear()
            os.environ.update(old)


if __name__ == "__main__":
    unittest.main()

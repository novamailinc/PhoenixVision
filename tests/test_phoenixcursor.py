import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import phoenixcursor as cur


class SpriteTests(unittest.TestCase):
    def test_arrow_black_fill_white_outline(self):
        img = cur.render_cursor(120, "idle")
        self.assertEqual(img.size, (120, 120))
        px = img.load()
        # Centre of the arrow body is near black and opaque.
        r, g, b, a = px[52, 52]
        self.assertGreater(a, 240)
        self.assertLess(max(r, g, b), 40)
        # Corners stay transparent so the overlay shape is the arrow.
        self.assertEqual(px[2, 2][3], 0)
        # White outline pixels exist around the body.
        whites = sum(1 for y in range(120) for x in range(120)
                     if px[x, y][3] > 240 and min(px[x, y][:3]) > 245)
        self.assertGreater(whites, 200)

    def test_every_state_renders_distinct_badge(self):
        sprites = {}
        for state in cur.CURSOR_STATES:
            img = cur.render_cursor(96, state, phase=0.25)
            sprites[state] = img.tobytes()
        self.assertEqual(len(set(sprites.values())), len(cur.CURSOR_STATES))

    def test_unknown_state_falls_back_to_error(self):
        a = cur.render_cursor(64, "bogus").tobytes()
        b = cur.render_cursor(64, "error").tobytes()
        self.assertEqual(a, b)

    def test_click_pulse_and_press_scale_change_sprite(self):
        plain = cur.render_cursor(96, "working").tobytes()
        pulsed = cur.render_cursor(96, "working", pulse=0.5).tobytes()
        pressed = cur.render_cursor(96, "working", scale=0.88).tobytes()
        self.assertNotEqual(plain, pulsed)
        self.assertNotEqual(plain, pressed)

    def test_hotspot_is_arrow_tip(self):
        hx, hy = cur.hotspot_offset(100, 0.16)
        self.assertLess(hx, 50)
        self.assertLess(hy, 30)

    def test_bgra_premultiplied_for_windows(self):
        img = cur.render_cursor(32, "done")
        data = cur.bgra_bytes(img)
        self.assertEqual(len(data), 32 * 32 * 4)


class PathAndContextTests(unittest.TestCase):
    def test_curved_path_ends_exact_and_bows(self):
        path = cur.curved_path((0, 0), (400, 0), steps=20)
        self.assertEqual(path[-1], (400.0, 0.0))
        self.assertTrue(any(abs(y) > 5 for _, y in path[1:-1]))

    def test_context_move_click_drag_guide(self):
        ctx = cur.CursorContext("c1", window_title="Editor", x=10, y=10)
        path = ctx.move_to(300, 200)
        self.assertEqual((ctx.x, ctx.y), (300.0, 200.0))
        self.assertGreater(len(path), 2)
        ctx.set_state("working", "Clicking Save")
        snap = ctx.click(320, 220)
        self.assertEqual(snap["state"], "working")
        self.assertGreater(ctx.pulse_progress(now=ctx.pulse_started + 0.1), 0.0)
        ctx.drag_to(500, 400)
        self.assertGreater(len(ctx.trail), 10)
        ctx.guide_point(600, 300)
        self.assertEqual(ctx.snapshot()["guide"], {"x": 600.0, "y": 300.0})
        ctx.clear_guide()
        self.assertIsNone(ctx.snapshot()["guide"])

    def test_manager_separate_contexts_background_untouched(self):
        manager = cur.CursorManager()
        a = manager.create(agent="one", window_title="Editor", x=100, y=100)
        b = manager.create(agent="two", window_title="Browser", x=900, y=100)
        a.move_to(200, 300)
        b.set_state("thinking")
        snap = manager.snapshot()
        self.assertTrue(snap["user_cursor_untouched"])
        self.assertEqual(len(snap["contexts"]), 2)
        self.assertEqual((b.x, b.y), (900.0, 100.0))
        manager.set_mode("takeover")
        self.assertFalse(manager.snapshot()["user_cursor_untouched"])
        with self.assertRaises(ValueError):
            manager.set_mode("sideways")
        self.assertTrue(manager.remove(a.id))
        self.assertFalse(manager.remove(a.id))


class ControllerWiringTests(unittest.TestCase):
    def test_companion_cursor_carries_virtual_contexts(self):
        import phoenixcontroller as pc
        cursor = pc.CompanionCursor()
        snap = cursor.set("listening", 120, 240, label="Listening")
        self.assertEqual(snap["state"], "listening")
        virtual = snap["virtual_cursor"]
        self.assertTrue(virtual["user_cursor_untouched"])
        self.assertEqual(virtual["contexts"][0]["x"], 120.0)
        self.assertEqual(virtual["contexts"][0]["state"], "listening")


if __name__ == "__main__":
    unittest.main()

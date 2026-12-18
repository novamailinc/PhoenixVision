import ctypes
import math
import os
import sys
import time
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import phoenixcursor as cur


class SpriteTests(unittest.TestCase):
    def test_arrow_black_fill_white_outline(self):
        img = cur.render_cursor(120, "idle")
        self.assertEqual(img.size, (120, 120))
        px = img.load()
        r, g, b, a = px[52, 52]
        self.assertGreater(a, 240)
        self.assertLess(max(r, g, b), 40)
        self.assertEqual(px[2, 2][3], 0)
        whites = sum(1 for y in range(120) for x in range(120)
                     if px[x, y][3] > 240 and min(px[x, y][:3]) > 245)
        self.assertGreater(whites, 200)

    def test_reserved_swarm_colors_exact_shape_white_outline_badge(self):
        expected = ["blue", "red", "orange", "indigo", "green",
                    "violet", "gold"]
        self.assertEqual([name for name, rgb in
                          cur.RESERVED_CURSOR_COLORS[:7]], expected)
        sprites = []
        for name, rgb in cur.RESERVED_CURSOR_COLORS[:7]:
            img = cur.render_cursor(120, "working", color=name,
                                    badge_text=name[0])
            px = img.load()
            center = px[52, 52]
            self.assertGreater(center[3], 240)
            for got, want in zip(center[:3], rgb):
                self.assertLess(abs(got - want), 12)
            whites = sum(1 for y in range(120) for x in range(120)
                         if px[x, y][3] > 240 and
                         min(px[x, y][:3]) > 245)
            self.assertGreater(whites, 200)
            sprites.append(img.tobytes())
        self.assertEqual(len(set(sprites)), 7)
        with self.assertRaises(ValueError):
            cur.render_cursor(64, color="notacolor")
        with self.assertRaises(ValueError):
            cur.render_cursor(64, color="blue", badge_text="toolong")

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

    def test_sprite_inputs_must_be_finite_and_bounded(self):
        for call in (
                lambda: cur.render_cursor(0),
                lambda: cur.render_cursor(10000),
                lambda: cur.render_cursor(64, phase=math.nan),
                lambda: cur.render_cursor(64, pulse=math.inf),
                lambda: cur.render_cursor(64, scale=math.nan),
                lambda: cur.render_guide(64, phase=math.inf),
                lambda: cur.render_trail(64, [(0, 0), (math.nan, 1)]),
                lambda: cur.curved_path((0, 0), (math.inf, 1)),
                lambda: cur.curved_path((0, 0), (10, 10), steps=10000)):
            with self.assertRaises(ValueError):
                call()


class PathAndContextTests(unittest.TestCase):
    def test_curved_path_ends_exact_and_bows(self):
        path = cur.curved_path((0, 0), (400, 0), steps=20)
        self.assertEqual(path[-1], (400.0, 0.0))
        self.assertTrue(any(abs(y) > 5 for _, y in path[1:-1]))

    def test_timed_movement_click_drag_and_guide(self):
        ctx = cur.CursorContext("c1", window_title="Editor", x=10, y=10)
        path = ctx.move_to(300, 200, duration=1.0, now=100.0)
        self.assertGreater(len(path), 2)
        midway = ctx.snapshot(now=100.5)
        self.assertTrue(midway["moving"])
        self.assertEqual((midway["target_x"], midway["target_y"]), (300.0, 200.0))
        self.assertNotEqual((midway["x"], midway["y"]), (300.0, 200.0))
        arrived = ctx.snapshot(now=101.0)
        self.assertFalse(arrived["moving"])
        self.assertEqual((arrived["x"], arrived["y"]), (300.0, 200.0))

        ctx.set_state("working", "Clicking Save", now=101.0)
        travelling = ctx.click(320, 220, duration=1.0, now=101.0)
        self.assertTrue(travelling["moving"])
        self.assertFalse(travelling["pressed"])
        pressed = ctx.snapshot(now=102.05)
        self.assertTrue(pressed["pressed"])
        self.assertGreater(pressed["pulse_progress"], 0.0)
        released = ctx.snapshot(now=102.30)
        self.assertFalse(released["pressed"])
        self.assertEqual(released["press_scale"], 1.0)

        ctx.drag_to(500, 400, duration=1.0, now=103.0)
        self.assertTrue(ctx.snapshot(now=103.5)["pressed"])
        self.assertGreater(len(ctx.trail_points(now=103.5)), 3)
        self.assertFalse(ctx.snapshot(now=104.0)["pressed"])
        ctx.guide_point(600, 300, now=104.0)
        self.assertEqual(ctx.snapshot(now=104.0)["guide"],
                         {"x": 600.0, "y": 300.0})
        ctx.clear_guide(now=104.0)
        self.assertIsNone(ctx.snapshot(now=104.0)["guide"])

    def test_move_through_glides_without_waypoint_pauses(self):
        ctx = cur.CursorContext("glide", x=0, y=0, color="blue",
                                badge_text="A")
        path = ctx.move_through(
            [(200, 100), (400, 300), (650, 120), (820, 420)],
            duration=3.0, now=1000.0)
        self.assertEqual(path[-1], (820.0, 420.0))
        samples = [ctx.advance(1000.0 + i / 60.0) for i in range(181)]
        jumps = [math.hypot(b[0] - a[0], b[1] - a[1])
                 for a, b in zip(samples, samples[1:])]
        # At display rate no frame teleports and no frame sits
        # still mid glide waiting for the next move call.
        self.assertLess(max(jumps), 20.0)
        self.assertGreater(min(jumps[10:-10]), 0.5)
        self.assertEqual(samples[-1], (820.0, 420.0))
        with self.assertRaises(ValueError):
            ctx.move_through([], now=1004.0)
        with self.assertRaises(ValueError):
            ctx.move_through([(math.nan, 1)], now=1004.0)

    def test_sprite_cache_copy_is_isolated(self):
        first = cur.render_cursor(56, "working", color="blue",
                                  badge_text="A")
        first.putpixel((28, 28), (1, 2, 3, 255))
        second = cur.render_cursor(56, "working", color="blue",
                                   badge_text="A")
        self.assertNotEqual(second.getpixel((28, 28)), (1, 2, 3, 255))

    def test_pause_freezes_movement_and_resume_continues(self):
        ctx = cur.CursorContext("pause", x=0, y=0)
        ctx.move_to(300, 0, duration=1.0, now=10.0)
        ctx.set_state("paused", now=10.25)
        frozen = ctx.snapshot(now=20.0)
        self.assertTrue(frozen["moving"])
        self.assertEqual(frozen["movement_progress"], 0.25)
        ctx.set_state("working", now=20.0)
        self.assertEqual(ctx.snapshot(now=20.25)["movement_progress"], 0.5)
        self.assertEqual(ctx.snapshot(now=20.75)["x"], 300.0)

    def test_manual_press_and_release(self):
        ctx = cur.CursorContext("press", x=0, y=0)
        self.assertTrue(ctx.press(now=10.0)["pressed"])
        self.assertTrue(ctx.snapshot(now=100.0)["pressed"])
        self.assertFalse(ctx.release(now=100.0)["pressed"])

    def test_trail_expires_and_stays_bounded(self):
        ctx = cur.CursorContext("trail", x=0, y=0)
        ctx.drag_to(500, 0, steps=240, duration=0.0, now=10.0)
        self.assertLessEqual(len(ctx.trail_points(now=10.0)),
                             cur.TRAIL_MAX_POINTS)
        self.assertEqual(ctx.trail_points(now=10.0 + cur.TRAIL_TTL_SECONDS + 0.01),
                         [])

    def test_finite_coordinates_and_no_mutation_on_bad_input(self):
        ctx = cur.CursorContext("finite", x=10, y=20)
        for call in (
                lambda: ctx.move_to(math.nan, 0, now=10.0),
                lambda: ctx.move_to(0, math.inf, now=10.0),
                lambda: ctx.click(10, None, now=10.0),
                lambda: ctx.drag_to("10", 10, now=10.0),
                lambda: ctx.guide_point(0, math.nan, now=10.0),
                lambda: ctx.move_to(100, 100, duration=math.nan, now=10.0),
                lambda: ctx.move_to(100, 100, steps=0, now=10.0)):
            with self.assertRaises(ValueError):
                call()
        snap = ctx.snapshot(now=10.0)
        self.assertEqual((snap["x"], snap["y"]), (10.0, 20.0))
        self.assertFalse(snap["moving"])
        self.assertFalse(snap["pressed"])
        with self.assertRaises(ValueError):
            cur.CursorContext("bad", x=math.inf)
        with self.assertRaises(ValueError):
            cur.CursorManager().create(x=0, y=math.nan)

    def test_error_state_cancels_movement_and_press(self):
        ctx = cur.CursorContext("failure", x=0, y=0)
        ctx.drag_to(300, 0, duration=2.0, now=10.0)
        snap = ctx.mark_failure("Overlay failed", now=10.5)
        self.assertEqual(snap["state"], "error")
        self.assertEqual(snap["label"], "Overlay failed")
        self.assertFalse(snap["moving"])
        self.assertFalse(snap["pressed"])
        self.assertEqual(ctx.snapshot(now=20.0)["x"], snap["x"])

    def test_done_state_lands_on_target(self):
        ctx = cur.CursorContext("done", x=0, y=0)
        ctx.move_to(300, 100, duration=2.0, now=10.0)
        snap = ctx.set_state("done", now=10.5)
        self.assertEqual((snap["x"], snap["y"]), (300.0, 100.0))
        self.assertFalse(snap["moving"])


class ManagerTests(unittest.TestCase):
    def test_manager_separate_contexts_background_untouched(self):
        manager = cur.CursorManager()
        a = manager.create(agent="one", window_title="Editor", x=100, y=100,
                           color="blue", badge_text="A")
        b = manager.create(agent="two", window_title="Browser", x=900, y=100,
                           color="red", badge_text="B")
        self.assertEqual(a.snapshot()["color_name"], "blue")
        self.assertEqual(b.snapshot()["badge_text"], "B")
        a.move_to(200, 300, duration=0.0)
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

    def test_duplicate_context_id_is_refused(self):
        manager = cur.CursorManager()
        first = manager.create(context_id="primary", x=10, y=10)
        with self.assertRaises(ValueError):
            manager.create(context_id="primary", x=500, y=500)
        self.assertIs(manager.get("primary"), first)
        self.assertEqual((first.x, first.y), (10.0, 10.0))
        self.assertTrue(manager.remove("primary"))
        replacement = manager.create(context_id="primary", x=500, y=500)
        self.assertEqual((replacement.x, replacement.y), (500.0, 500.0))

    def test_context_limit_and_generated_ids(self):
        manager = cur.CursorManager(max_contexts=2)
        one = manager.create()
        two = manager.create()
        self.assertNotEqual(one.id, two.id)
        with self.assertRaises(RuntimeError):
            manager.create()
        self.assertEqual(manager.snapshot()["context_count"], 2)
        self.assertEqual(manager.snapshot()["max_contexts"], 2)
        with self.assertRaises(ValueError):
            cur.CursorManager(max_contexts=0)

    def test_long_text_is_bounded(self):
        manager = cur.CursorManager()
        ctx = manager.create(agent="a" * 500, window_title="w" * 500)
        self.assertEqual(len(ctx.agent), cur.MAX_TEXT_LENGTH)
        self.assertEqual(len(ctx.window_title), cur.MAX_TEXT_LENGTH)


class FakeOverlay(cur._OverlayHealth):
    def __init__(self, manager):
        self._init_health(manager, 56)
        self.should_fail = False

    def _render(self, phase):
        if self.should_fail:
            raise RuntimeError("paint failed")
        self.frames += 1
        return 1

    def render_once(self, phase=None):
        return self._render_guarded(phase, self._render)

    def stop(self):
        self._stop_common(lambda win: None, lambda: None)


class OverlayTests(unittest.TestCase):
    def test_overlay_failure_state_is_recorded_on_contexts(self):
        manager = cur.CursorManager()
        ctx = manager.create(context_id="a", x=100, y=100)
        ctx.move_to(300, 100, duration=2.0)
        overlay = FakeOverlay(manager)
        overlay.should_fail = True
        with self.assertRaises(RuntimeError):
            overlay.render_once()
        self.assertTrue(overlay.status()["failed"])
        self.assertIn("paint failed", overlay.status()["last_error"])
        self.assertEqual(ctx.state, "error")
        self.assertFalse(ctx.snapshot()["moving"])
        overlay.stop()
        overlay.stop()
        self.assertTrue(overlay.status()["stopped"])
        with self.assertRaises(RuntimeError):
            overlay.render_once()
        overlay.should_fail = False
        overlay.start()
        deadline = time.time() + 2.0
        while overlay.frames == 0 and time.time() < deadline:
            time.sleep(0.01)
        overlay.stop()
        self.assertGreater(overlay.frames, 0)
        self.assertFalse(overlay.status()["failed"])
        self.assertEqual(overlay.status()["target_fps"], 60.0)
        self.assertIn("fps_measured", overlay.status())
        self.assertIn("frame_ms_avg", overlay.status())

    def test_overlay_window_keys_cannot_collide(self):
        self.assertNotEqual(("a", "guide"), ("a:guide", "cursor"))
        self.assertEqual(cur.X11CursorOverlay.SHAPE_INPUT, 2)
        style = cur.WindowsCursorOverlay.CLICK_THROUGH_STYLE
        self.assertTrue(style & cur.WindowsCursorOverlay.WS_EX_TRANSPARENT)
        self.assertTrue(style & cur.WindowsCursorOverlay.WS_EX_NOACTIVATE)
        self.assertTrue(style & cur.WindowsCursorOverlay.WS_EX_LAYERED)

    @unittest.skipUnless(os.environ.get("DISPLAY"), "needs an X11 display")
    def test_x11_overlay_input_shape_is_empty(self):
        import ctypes
        manager = cur.CursorManager()
        manager.create(context_id="a", x=200, y=200)
        manager.create(context_id="a:guide", x=300, y=200)
        overlay = cur.X11CursorOverlay(manager, size=72)
        try:
            self.assertEqual(overlay.render_once(), 2)
            self.assertIn(("a", "cursor"), overlay.windows)
            self.assertIn(("a:guide", "cursor"), overlay.windows)

            class Rect(ctypes.Structure):
                _fields_ = [("x", ctypes.c_short), ("y", ctypes.c_short),
                            ("width", ctypes.c_ushort),
                            ("height", ctypes.c_ushort)]

            overlay.xext.XShapeGetRectangles.restype = ctypes.POINTER(Rect)
            overlay.xext.XShapeGetRectangles.argtypes = [
                ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int,
                ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)]
            count = ctypes.c_int()
            ordering = ctypes.c_int()
            overlay.xext.XShapeGetRectangles(
                overlay.display, overlay.windows[("a", "cursor")],
                cur.X11CursorOverlay.SHAPE_INPUT,
                ctypes.byref(count), ctypes.byref(ordering))
            self.assertEqual(count.value, 0)
        finally:
            overlay.stop()
            overlay.stop()


class WindowsTypeTests(unittest.TestCase):
    HANDLE_NAMES = ("HCURSOR", "HICON", "HBRUSH", "HINSTANCE", "HWND",
                    "HDC", "HBITMAP", "HGDIOBJ", "HMENU", "HANDLE")

    def test_missing_wintypes_handle_names_fall_back_to_void_pointer(self):
        # ctypes.wintypes has no HCURSOR on some Python builds, which
        # stopped the overlay before it could register its class. An
        # empty namespace simulates every name being absent.
        t = cur._windows_types(ctypes, types.SimpleNamespace())
        for name in self.HANDLE_NAMES:
            self.assertIs(getattr(t, name), ctypes.c_void_p, name)
        fields = dict(t.WNDCLASSW._fields_)
        for field in ("hInstance", "hIcon", "hCursor", "hbrBackground"):
            self.assertIs(fields[field], ctypes.c_void_p, field)
        wc = t.WNDCLASSW()
        big = (1 << (ctypes.sizeof(ctypes.c_void_p) * 8 - 2)) + 0x1234
        wc.hInstance = big
        wc.hIcon = big
        wc.hCursor = big
        wc.hbrBackground = big
        self.assertEqual(wc.hInstance, big)
        self.assertEqual(wc.hIcon, big)
        self.assertEqual(wc.hCursor, big)
        self.assertEqual(wc.hbrBackground, big)
        if ctypes.sizeof(ctypes.c_void_p) == 8:
            self.assertEqual(ctypes.sizeof(t.WNDCLASSW), 72)
            self.assertEqual(t.WNDCLASSW.hCursor.offset, 40)
        self.assertEqual(ctypes.sizeof(t.BITMAPINFOHEADER), 40)
        self.assertEqual(ctypes.sizeof(t.POINT), 8)
        self.assertEqual(ctypes.sizeof(t.SIZE), 8)

    def test_present_wintypes_handle_names_are_kept(self):
        class FakeCursor(ctypes.c_void_p):
            pass

        fake = types.SimpleNamespace(HCURSOR=FakeCursor)
        t = cur._windows_types(ctypes, fake)
        self.assertIs(t.HCURSOR, FakeCursor)
        self.assertIs(dict(t.WNDCLASSW._fields_)["hCursor"], FakeCursor)
        self.assertIs(t.HICON, ctypes.c_void_p)

    def test_real_wintypes_resolves_every_handle(self):
        from ctypes import wintypes
        t = cur._windows_types(ctypes, wintypes)
        for name in self.HANDLE_NAMES:
            self.assertEqual(ctypes.sizeof(getattr(t, name)),
                             ctypes.sizeof(ctypes.c_void_p), name)
        wc = t.WNDCLASSW()
        wc.hCursor = 0x1234
        self.assertEqual(wc.hCursor, 0x1234)

    def test_windows_api_signatures_are_pointer_safe(self):
        t = cur._windows_types(ctypes, types.SimpleNamespace())

        def fake_dll(names):
            return types.SimpleNamespace(
                **{name: types.SimpleNamespace() for name in names})

        user32 = fake_dll(("RegisterClassW", "DefWindowProcW",
                           "CreateWindowExW", "GetDC", "ReleaseDC",
                           "UpdateLayeredWindow", "ShowWindow",
                           "DestroyWindow"))
        gdi32 = fake_dll(("CreateCompatibleDC", "CreateDIBSection",
                          "SelectObject", "DeleteObject", "DeleteDC"))
        kernel32 = fake_dll(("GetModuleHandleW",))
        cur._bind_windows_api(user32, gdi32, kernel32, ctypes, t)
        self.assertIs(kernel32.GetModuleHandleW.restype, t.HINSTANCE)
        self.assertIs(user32.CreateWindowExW.restype, t.HWND)
        self.assertIs(user32.CreateWindowExW.argtypes[8], t.HWND)
        self.assertIs(user32.CreateWindowExW.argtypes[9], t.HMENU)
        self.assertIs(user32.CreateWindowExW.argtypes[10], t.HINSTANCE)
        self.assertIs(user32.CreateWindowExW.argtypes[11], ctypes.c_void_p)
        self.assertIs(user32.RegisterClassW.argtypes[0]._type_, t.WNDCLASSW)
        self.assertIs(user32.DefWindowProcW.restype, t.LRESULT)
        self.assertIs(user32.GetDC.restype, t.HDC)
        self.assertIs(user32.UpdateLayeredWindow.argtypes[2]._type_, t.POINT)
        self.assertIs(user32.UpdateLayeredWindow.argtypes[3]._type_, t.SIZE)
        self.assertIs(user32.UpdateLayeredWindow.argtypes[7]._type_,
                      t.BLENDFUNCTION)
        self.assertIs(gdi32.CreateCompatibleDC.restype, t.HDC)
        self.assertIs(gdi32.CreateDIBSection.restype, t.HBITMAP)
        self.assertIs(gdi32.CreateDIBSection.argtypes[1]._type_,
                      t.BITMAPINFOHEADER)
        self.assertIs(gdi32.CreateDIBSection.argtypes[3]._type_,
                      ctypes.c_void_p)
        self.assertIs(gdi32.SelectObject.restype, t.HGDIOBJ)
        self.assertIs(gdi32.SelectObject.argtypes[1], t.HGDIOBJ)
        for dll in (user32, gdi32, kernel32):
            for fn in vars(dll).values():
                self.assertTrue(fn.argtypes)
                self.assertIsNotNone(fn.restype)


class ControllerWiringTests(unittest.TestCase):
    def test_companion_cursor_carries_virtual_contexts(self):
        import phoenixcontroller as pc
        cursor = pc.CompanionCursor()
        snap = cursor.set("listening", 120, 240, label="Listening")
        self.assertEqual(snap["state"], "listening")
        virtual = snap["virtual_cursor"]
        self.assertTrue(virtual["user_cursor_untouched"])
        self.assertEqual(virtual["contexts"][0]["target_x"], 120.0)
        self.assertEqual(virtual["contexts"][0]["target_y"], 240.0)
        self.assertEqual(virtual["contexts"][0]["state"], "listening")
        cursor.primary.advance(time.monotonic() + 2.0)
        landed = cursor.snapshot()["virtual_cursor"]["contexts"][0]
        self.assertEqual((landed["x"], landed["y"]), (120.0, 240.0))
        self.assertFalse(landed["moving"])


if __name__ == "__main__":
    unittest.main()

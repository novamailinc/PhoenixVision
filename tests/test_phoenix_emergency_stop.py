import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))

from phoenixx11 import emergency_chord_pressed  # noqa: E402


# Keycodes used by the fake X server, one per keysym.
CODES = {
    0xFFE3: 37,   # Control left
    0xFFE4: 105,  # Control right
    0xFFE9: 64,   # Alt left
    0xFFEA: 108,  # Alt right
    0xFFE1: 50,   # Shift left
    0xFFE2: 62,   # Shift right
    0xFF1B: 9,    # Escape
}


class FakeConnection:
    def __init__(self, down_codes=(), fail=False):
        self.keymap = [0] * 32
        for code in down_codes:
            self.keymap[code // 8] |= 1 << (code % 8)
        self.fail = fail

    def query_keymap(self):
        if self.fail:
            raise RuntimeError("x server gone")
        return list(self.keymap)

    def keysym_to_keycodes(self, keysym):
        code = CODES.get(keysym)
        return [(code, 0)] if code else []


class EmergencyChordTests(unittest.TestCase):
    def test_full_left_chord_is_pressed(self):
        conn = FakeConnection([37, 64, 50, 9])
        self.assertTrue(emergency_chord_pressed(conn))

    def test_right_side_modifiers_count(self):
        conn = FakeConnection([105, 108, 62, 9])
        self.assertTrue(emergency_chord_pressed(conn))

    def test_mixed_sides_count(self):
        conn = FakeConnection([37, 108, 50, 9])
        self.assertTrue(emergency_chord_pressed(conn))

    def test_missing_escape_is_not_pressed(self):
        conn = FakeConnection([37, 64, 50])
        self.assertFalse(emergency_chord_pressed(conn))

    def test_missing_modifier_is_not_pressed(self):
        for down in ([64, 50, 9], [37, 50, 9], [37, 64, 9]):
            with self.subTest(down=down):
                self.assertFalse(
                    emergency_chord_pressed(FakeConnection(down)))

    def test_nothing_down_is_not_pressed(self):
        self.assertFalse(emergency_chord_pressed(FakeConnection()))

    def test_x_error_is_not_pressed_and_never_raises(self):
        self.assertFalse(
            emergency_chord_pressed(FakeConnection(fail=True)))


if __name__ == "__main__":
    unittest.main()

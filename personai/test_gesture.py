from __future__ import annotations

import unittest
from unittest.mock import patch

from .gesture import GestureEngine, _EMOTION_GESTURE, _GESTURES


class GestureWaveTests(unittest.TestCase):
    def test_all_waves_start_and_end_at_rest(self) -> None:
        for name, (_, waves) in _GESTURES.items():
            with self.subTest(gesture=name):
                for wave in waves.values():
                    self.assertAlmostEqual(wave(0.0), 0.0)
                    self.assertAlmostEqual(wave(1.0), 0.0)
                peak = max(
                    abs(wave(step / 40))
                    for wave in waves.values()
                    for step in range(41)
                )
                self.assertGreater(peak, 1.0)

    def test_every_supported_emotion_points_to_a_gesture(self) -> None:
        self.assertTrue(_EMOTION_GESTURE)
        self.assertTrue(set(_EMOTION_GESTURE.values()).issubset(_GESTURES))


class GestureEngineTests(unittest.TestCase):
    @patch("personai.gesture.random.uniform", return_value=8.0)
    @patch("personai.gesture.time.monotonic", return_value=10.0)
    def test_manual_gesture_samples_and_finishes(self, _clock, _uniform) -> None:
        engine = GestureEngine()
        engine.idle_enabled = False
        engine.play("tilt")

        with patch("personai.gesture.time.monotonic", return_value=10.8):
            offsets = engine.sample()
        self.assertGreater(abs(offsets["ParamAngleZ"]), 1.0)

        with patch("personai.gesture.time.monotonic", return_value=11.61):
            self.assertEqual(engine.sample(), {})
        self.assertIsNone(engine._active)

    @patch("personai.gesture.random.choice", return_value="tilt")
    @patch("personai.gesture.random.uniform", return_value=8.0)
    @patch("personai.gesture.time.monotonic", side_effect=[0.0, 5.0, 5.0, 5.8])
    def test_idle_gesture_starts_at_deadline(self, _clock, _uniform, _choice) -> None:
        engine = GestureEngine()
        engine._next_idle = 5.0

        self.assertEqual(engine.sample(), {})
        offsets = engine.sample()

        self.assertAlmostEqual(offsets["ParamAngleZ"], 16.0 * 0.4, places=5)
        _choice.assert_called_once_with(["tilt", "sway", "nod"])

    @patch("personai.gesture.time.monotonic", return_value=1.0)
    def test_unknown_gesture_does_not_replace_active_one(self, _clock) -> None:
        engine = GestureEngine()
        engine.play("nod")
        active = engine._active

        engine.play("missing")

        self.assertIs(engine._active, active)


if __name__ == "__main__":
    unittest.main()

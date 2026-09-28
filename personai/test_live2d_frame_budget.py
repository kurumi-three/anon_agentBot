"""Exercise Qt repaint caching and interaction/idle transitions without a GPU."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import QPoint
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication
from shiboken6 import delete

from personai.desktop.live2d_pet import ACTIVE_FRAME_MS, IDLE_FRAME_MS, Live2DPet


class FrameBudgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.renderer = Mock()
        self.handle = SimpleNamespace(canvas_w=100, canvas_h=200, mouth_open=None)
        self.renderer.load_model.return_value = self.handle
        def frame(handle, width, height):
            image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
            image.fill(QColor('blue'))
            return image
        self.renderer.render.side_effect = frame
        with patch('personai.desktop.live2d_pet.Live2DRenderer.instance', return_value=self.renderer), patch('personai.config.load_app_config', return_value={}):
            self.pet = Live2DPet('missing.model3.json', 80, lambda *a: None)
        self.addCleanup(self.cleanup)
        self.pet.show()
        self.pet._timer.stop()
        self.app.processEvents()
        self.pet._timer.stop()

    def cleanup(self):
        self.pet.hide()
        delete(self.pet)

    def test_repeated_expose_reuses_pixels_but_tick_and_resize_draw(self):
        self.renderer.render.reset_mock()
        for _ in range(5):
            self.pet.repaint()
        self.renderer.render.assert_not_called()
        self.pet._tick()
        self.pet.repaint()
        self.assertEqual(self.renderer.render.call_count, 1)
        self.pet.setFixedDisplaySize(100)
        self.pet.repaint()
        self.assertEqual(self.renderer.render.call_count, 2)
        self.assertEqual(self.pet._cached_frame.width(), round(100 * self.pet.devicePixelRatioF()))

    def test_speech_and_emotion_restore_active_rate_then_idle_recovers(self):
        self.assertEqual(self.pet._timer.interval(), IDLE_FRAME_MS)
        self.pet.set_mouth_level(.5)
        self.assertEqual(self.pet._timer.interval(), ACTIVE_FRAME_MS)
        # Continuous audio must not keep restarting an active timer.
        with patch.object(self.pet._timer, 'setInterval') as set_interval:
            self.pet.set_mouth_level(.7)
            set_interval.assert_not_called()
        self.pet.set_mouth_level(0)
        self.pet._active_until = 0
        with patch('personai.desktop.live2d_pet.QCursor.pos', return_value=QPoint(-10000, -10000)):
            self.pet._tick()
        self.assertEqual(self.pet._timer.interval(), IDLE_FRAME_MS)
        self.pet.set_emotion('开心')
        self.assertEqual(self.pet._timer.interval(), ACTIVE_FRAME_MS)

    def test_hide_stops_timer_and_show_resumes(self):
        self.pet._timer.start()
        self.pet.hide()
        self.assertFalse(self.pet._timer.isActive())
        self.pet.show()
        self.assertTrue(self.pet._timer.isActive())


if __name__ == '__main__':
    unittest.main()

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
        def frame(handle, width, height, visible_height=None):
            image = QImage(width, height if visible_height is None else visible_height,
                           QImage.Format.Format_ARGB32_Premultiplied)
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


class FramePresetTests(unittest.TestCase):
    """帧率档位解析 + 自适应降档(渲染跟不上时自动退一档)。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _pet(self, config=None):
        renderer = Mock()
        handle = SimpleNamespace(canvas_w=100, canvas_h=200, mouth_open=None)
        renderer.load_model.return_value = handle

        def frame(handle, width, height, visible_height=None):
            image = QImage(width, height if visible_height is None else visible_height,
                           QImage.Format.Format_ARGB32_Premultiplied)
            image.fill(QColor('blue'))
            return image

        renderer.render.side_effect = frame
        with patch('personai.desktop.live2d_pet.Live2DRenderer.instance', return_value=renderer), \
                patch('personai.config.load_app_config', return_value=config or {}):
            pet = Live2DPet('missing.model3.json', 80, lambda *a: None)
        self.addCleanup(delete, pet)
        pet._timer.stop()
        return pet

    def test_default_preset_is_smooth(self):
        pet = self._pet()
        self.assertEqual(pet._timer.interval(), 33)
        self.assertEqual((pet._idle_interval, pet._active_interval), (33, 16))

    def test_saver_preset_is_slower_and_survives_bad_values(self):
        pet = self._pet({'companionFps': 'saver'})
        self.assertEqual((pet._idle_interval, pet._active_interval), (66, 33))
        broken = self._pet({'companionFps': 'turbo'})
        self.assertEqual((broken._idle_interval, broken._active_interval), (33, 16))

    def test_slow_render_steps_down_one_preset(self):
        pet = self._pet()
        pet._adapt_skip = 0
        pet._render_ms = 14.0           # 超 16ms 预算的 65%
        for _ in range(50):
            pet._adapt_interval(pet._active_interval, True)
        self.assertEqual((pet._idle_interval, pet._active_interval), (33, 33))
        self.assertEqual(pet._preset_floor, 1)
        # 14ms 在 33ms 预算里已经够用,不该继续往下掉:自适应是「够用就停」
        for _ in range(200):
            pet._adapt_interval(pet._active_interval, True)
        self.assertEqual((pet._idle_interval, pet._active_interval), (33, 33))
        # 真的更慢(30ms)才退到最保守档,并且降到底就不动了
        pet._render_ms = 30.0
        for _ in range(500):
            pet._adapt_interval(pet._active_interval, True)
        self.assertEqual((pet._idle_interval, pet._active_interval), (66, 33))
        self.assertEqual(pet._preset_floor, 2)

    def test_startup_spikes_do_not_downgrade(self):
        pet = self._pet()
        pet._adapt_skip = 45
        pet._render_ms = 200.0          # 首帧编译 shader 的典型量级
        for _ in range(44):
            pet._adapt_interval(pet._active_interval, True)
        self.assertEqual((pet._idle_interval, pet._active_interval), (33, 16))
        self.assertEqual(pet._preset_floor, 0)

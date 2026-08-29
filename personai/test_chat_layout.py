"""聊天布局：气泡在立绘**旁边**而不是下面。

这是纯几何关系,不需要 GL 也不需要真模型,离屏就能钉住。
之前返工过一轮(先做成了「气泡在下方的深色面板」),所以值得有回归保护。
"""
from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from personai import window_pet as wp  # noqa: E402


def _ensure_app() -> QApplication:
    app = QApplication.instance()
    return app if isinstance(app, QApplication) else QApplication([])


class ChatLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = _ensure_app()

    def setUp(self) -> None:
        self.pet = wp.PetWindow()
        self.pet.show()
        self._settle()

    def tearDown(self) -> None:
        self.pet.close()
        self.pet.deleteLater()

    def _settle(self) -> None:
        for _ in range(6):
            self._app.processEvents()

    def test_bubbles_sit_beside_the_sprite_not_below(self) -> None:
        self.pet.set_chat_visible(True)
        self._settle()

        msg = self.pet._msg_area
        sprite = self.pet._sprite_host

        self.assertLess(msg.x(), sprite.x(), "气泡区必须在立绘左边")
        # 竖直方向要重叠 —— 「在旁边」而不是「在下面」
        msg_bottom = msg.y() + msg.height()
        sprite_bottom = sprite.y() + sprite.height()
        overlap = min(msg_bottom, sprite_bottom) - max(msg.y(), sprite.y())
        self.assertGreater(overlap, 0, "气泡与立绘必须在同一行、竖直方向有重叠")

    def test_footer_spans_below_both(self) -> None:
        self.pet.set_chat_visible(True)
        self._settle()

        footer = self.pet._panel
        self.assertGreaterEqual(
            footer.y(),
            self.pet._sprite_host.y(),
            "输入条在下方",
        )

    def test_footer_is_narrow_and_right_aligned(self) -> None:
        """输入条不横跨整宽:收窄靠右,落在立绘下方(参考 Nori 的摆法)。

        横跨整宽时又长又空,而且视觉重心整个偏了。
        """
        self.pet.set_chat_visible(True)
        self._settle()

        footer = self.pet._panel
        self.assertLess(footer.width(), self.pet.width(), "输入条必须比整宽窄")
        self.assertEqual(footer.width(), wp.CHAT_FOOTER_WIDTH)
        # 右边缘贴着窗口右边(允许几像素边距)
        self.assertLessEqual(
            abs((footer.x() + footer.width()) - self.pet.width()), 6
        )
        # 起点要落在立绘那一侧,而不是从最左边的气泡列开始
        self.assertGreater(footer.x(), self.pet._msg_area.x())

    def test_collapsed_hides_chat_and_shrinks(self) -> None:
        self.pet.set_chat_visible(True)
        self._settle()
        expanded = self.pet.width()

        self.pet.set_chat_visible(False)
        self._settle()

        self.assertFalse(self.pet._msg_area.isVisible())
        self.assertFalse(self.pet._panel.isVisible())
        self.assertLess(self.pet.width(), expanded, "收起后窗口要变窄")

    def test_right_edge_stays_anchored_across_toggles(self) -> None:
        # 桌宠停在屏幕右下角:展开时气泡往左长,立绘不该跟着跑
        self.pet.set_chat_visible(True)
        self._settle()
        right = self.pet.geometry().right()

        self.pet.set_chat_visible(False)
        self._settle()
        self.assertEqual(self.pet.geometry().right(), right)

        self.pet.set_chat_visible(True)
        self._settle()
        self.assertEqual(self.pet.geometry().right(), right)

    def test_toggle_is_stable(self) -> None:
        # 来回切不能越切越大/越切越小
        self.pet.set_chat_visible(True)
        self._settle()
        first = self.pet.size()
        for _ in range(3):
            self.pet.set_chat_visible(False)
            self._settle()
            self.pet.set_chat_visible(True)
            self._settle()
        self.assertEqual(self.pet.size(), first)

    def test_bubble_fits_inside_message_column(self) -> None:
        from personai.chat_panel import _Bubble

        bubble = _Bubble("测试文本", "assistant")
        self.assertLess(
            bubble.maximumWidth(),
            wp.CHAT_MSG_WIDTH,
            "气泡最大宽度必须小于气泡区宽度,否则会被裁掉",
        )


if __name__ == "__main__":
    unittest.main()

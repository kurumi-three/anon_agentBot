"""聊天布局：单栏竖排——消息在上、立绘在中、输入条钉在底。

这块返工过多轮（先是"气泡在下方的深色面板"，又错做成"左右两栏"），
几何关系全靠肉眼对图,所以把它钉成测试。纯几何,离屏就能跑。
"""
from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from personai.agent.harness import HarnessRuntime
from personai.desktop import pet_window as wp  # noqa: E402


def _ensure_app() -> QApplication:
    app = QApplication.instance()
    return app if isinstance(app, QApplication) else QApplication([])


class ChatLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = _ensure_app()

    def setUp(self) -> None:
        self.pet = wp.PetWindow(harness=HarnessRuntime())
        self.pet.show()
        self._settle()

    def tearDown(self) -> None:
        self.pet.close()
        self.pet.deleteLater()

    def _settle(self) -> None:
        for _ in range(6):
            self._app.processEvents()

    def test_single_column_top_to_bottom_order(self) -> None:
        """消息 → 立绘 → 输入条,竖着排。

        曾经错做成左右两栏(气泡一栏、立绘一栏),视觉上和参考图差很远。
        """
        self.pet.set_chat_visible(True)
        self._settle()

        msg = self.pet._msg_area
        sprite = self.pet._sprite_host
        footer = self.pet._panel

        self.assertLess(msg.y(), sprite.y(), "消息区在立绘上方")
        self.assertLess(sprite.y(), footer.y(), "立绘在输入条上方")
        # 竖排 = 不重叠:消息区底边不越过立绘顶边
        self.assertLessEqual(msg.y() + msg.height(), sprite.y() + 2)

    def test_window_is_portrait_when_chatting(self) -> None:
        self.pet.set_chat_visible(True)
        self._settle()
        self.assertGreater(
            self.pet.height(), self.pet.width(), "聊天时窗口应是竖长的"
        )

    def test_window_height_matches_visible_rows_and_spacing(self) -> None:
        self.pet.set_chat_visible(True)
        self._settle()
        layout = self.pet.layout()
        expected = (
            self.pet._msg_area.height()
            + self.pet._sprite_host.height()
            + self.pet._panel.height()
            + layout.spacing() * 2
        )
        self.assertEqual(
            self.pet.height(),
            expected,
            "固定窗口高度不能小于三行控件与两个布局间距之和",
        )

    def test_sprite_stays_right_aligned(self) -> None:
        """立绘右对齐:桌宠锚在屏幕右下角,右对齐才能开合聊天时待在原地。"""
        self.pet.set_chat_visible(True)
        self._settle()
        sprite = self.pet._sprite_host
        self.assertLessEqual(
            abs((sprite.x() + sprite.width()) - self.pet.width()), 8
        )

    def test_footer_matches_column_and_is_right_aligned(self) -> None:
        self.pet.set_chat_visible(True)
        self._settle()

        footer = self.pet._panel
        self.assertEqual(footer.width(), wp.CHAT_FOOTER_WIDTH)
        self.assertEqual(footer.width(), wp.CHAT_COLUMN_WIDTH)
        self.assertLessEqual(
            abs((footer.x() + footer.width()) - self.pet.width()), 6
        )

    def test_messages_sink_to_bottom(self) -> None:
        """消息不够撑满时要沉到底,紧贴立绘头顶,而不是吊在顶部。

        靠 msg_layout 的弹簧在 index 0 实现;清空对话时那根弹簧必须留着。
        """
        self.pet.set_chat_visible(True)
        self._settle()
        layout = self.pet.chat.msg_layout

        self.assertIsNone(
            layout.itemAt(0).widget(), "index 0 必须是弹簧(spacer),不是气泡"
        )

        self.pet.chat._add_bubble("测试", "assistant")
        self._settle()
        self.assertIsNone(layout.itemAt(0).widget(), "加气泡后弹簧仍在最上")
        self.assertIsNotNone(
            layout.itemAt(layout.count() - 1).widget(), "新气泡追加在末尾"
        )

        self.pet.chat._clear_messages()
        self._settle()
        self.assertIsNone(
            layout.itemAt(0).widget(), "清空后弹簧不能被一起删掉"
        )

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
        self.pet.set_chat_visible(True)
        self._settle()
        first = self.pet.size()
        for _ in range(3):
            self.pet.set_chat_visible(False)
            self._settle()
            self.pet.set_chat_visible(True)
            self._settle()
        self.assertEqual(self.pet.size(), first)

    def test_bubble_fits_inside_column(self) -> None:
        from personai.desktop.chat_panel import _Bubble

        bubble = _Bubble("测试文本", "assistant")
        self.assertLess(
            bubble.maximumWidth(),
            wp.CHAT_COLUMN_WIDTH,
            "气泡最大宽度必须小于整栏宽度,否则会被裁掉",
        )

    def test_long_reply_bottom_visible_in_reparented_message_area(self) -> None:
        from PySide6.QtCore import QPoint

        self.pet.set_chat_visible(True)
        bubble = self.pet.chat._add_bubble("长回复自动换行。" * 150, "assistant")
        self._settle()
        area = self.pet.chat.scroll
        bar = area.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)
        self.assertEqual(bar.value(), bar.maximum())
        self.assertGreaterEqual(bubble.height(), bubble.heightForWidth(bubble.width()))
        bottom = bubble.mapTo(area.viewport(), QPoint(0, bubble.height())).y()
        self.assertGreater(bottom, 0)
        self.assertLessEqual(bottom, area.viewport().height())
        self.assertLessEqual(self.pet._msg_area.geometry().bottom(), self.pet._sprite_host.y())
        self.assertLessEqual(self.pet._sprite_host.geometry().bottom(), self.pet._panel.y())

    def test_composer_never_overlaps_sprite_when_its_height_changes(self) -> None:
        """输入条需求变高时窗口必须跟着长高，不能靠压立绘腾地方。

        输入条 hasHeightForWidth=True，sizeHint() 会低估；只按 sizeHint() 算窗口
        高度时，一出现气泡输入条就长 13px，QVBoxLayout 只能把它往上顶。
        """
        self.pet.set_chat_visible(True)
        self._settle()
        for text in ("短句", "长回复自动换行。" * 150):
            self.pet.chat._add_bubble(text, "assistant")
            self._settle()
            sprite = self.pet._sprite_host
            panel = self.pet._panel
            self.assertLessEqual(
                sprite.geometry().bottom(), panel.y(), "立绘不能压住输入条"
            )
            self.assertEqual(
                self.pet.height(),
                self.pet._msg_area.height() + sprite.height() + panel.height(),
                "窗口高度必须等于三行控件之和（间距已含在输入条上边距里）",
            )
            self.assertEqual(
                panel.geometry().bottom(), self.pet.height() - 1, "输入条应贴底"
            )


if __name__ == "__main__":
    unittest.main()

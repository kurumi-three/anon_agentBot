"""Real Qt layout checks; no models, microphones or network."""
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication
from personai.desktop.chat_panel import ChatPanel


class ChatScrollTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.config = patch("personai.desktop.chat_panel.load_app_config", return_value={})
        self.config.start()
        self.addCleanup(self.config.stop)
        self.panel = ChatPanel()
        self.panel.resize(360, 300)
        self.panel.show()
        self.addCleanup(self.panel.deleteLater)
        self.addCleanup(self.panel.close)
        self.settle()

    def settle(self):
        for _ in range(12):
            self.app.processEvents()

    def assert_latest_visible(self, bubble):
        self.settle()
        bar = self.panel.scroll.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)
        self.assertEqual(bar.value(), bar.maximum())
        bottom = bubble.mapTo(self.panel.scroll.viewport(), QPoint(0, bubble.height())).y()
        self.assertLessEqual(bottom, self.panel.scroll.viewport().height())
        self.assertGreater(bottom, 0)
        self.assertGreaterEqual(bubble.height(), bubble.heightForWidth(bubble.width()))

    def test_final_reply_without_stream_flush_scrolls_and_fits(self):
        self.panel._cur_bubble = self.panel._add_bubble("▍", "assistant")
        bubble = self.panel._cur_bubble
        self.panel._on_done("长回复中的一行内容。\n" * 60)
        self.assert_latest_visible(bubble)

    def test_streaming_updates_follow_layout_growth(self):
        bubble = self.panel._add_bubble("▍", "assistant")
        self.panel._cur_bubble = bubble
        for i in (30, 60, 90):
            self.panel._cur_text = "这是一段自动换行的长文本。" * i
            self.panel._stream_dirty = True
            self.panel._flush_stream_paint()
            self.assert_latest_visible(bubble)

    def test_narrowing_and_composer_growth_do_not_cover_messages(self):
        bubble = self.panel._add_bubble("内容自动换行。" * 100, "assistant")
        self.panel.resize(260, 300)
        self.panel.input.setPlainText("多行输入\n" * 8)
        self.assert_latest_visible(bubble)
        viewport_right = bubble.mapTo(self.panel.scroll.viewport(), QPoint(bubble.width(), 0)).x()
        self.assertLessEqual(viewport_right, self.panel.scroll.viewport().width())
        self.assertLessEqual(self.panel.scroll.geometry().bottom(), self.panel.footer.y())

    def test_code_like_output_remains_literal(self):
        bubble = self.panel._add_bubble("<div>你好</div>\n<answer>不会被吞掉</answer>", "assistant")
        self.assertEqual(bubble.textFormat(), Qt.TextFormat.PlainText)

    def test_history_can_be_scrolled_when_content_is_unchanged(self):
        self.panel._add_bubble("历史记录\n" * 60, "assistant")
        self.settle()
        bar = self.panel.scroll.verticalScrollBar()
        bar.setValue(0)
        self.settle()
        self.assertEqual(bar.value(), 0)

    def test_multiple_recent_messages_are_visible_together(self):
        bubbles = [
            self.panel._add_bubble("第一条回复", "assistant"),
            self.panel._add_bubble("第二个问题", "user"),
            self.panel._add_bubble("第二条回复", "assistant"),
        ]
        self.settle()
        self.assertTrue(all(b.isVisible() for b in bubbles))
        self.assertIs(self.panel.messages_area, self.panel.scroll)

    def test_new_message_pushes_history_up_and_follows_tail(self):
        old = self.panel._add_bubble("旧回复\n" * 20, "assistant")
        self.settle()
        bar = self.panel.scroll.verticalScrollBar()
        before = bar.maximum()
        self.assertGreater(before, 0)
        new = self.panel._add_bubble("最新回复", "assistant")
        self.settle()
        self.assertGreaterEqual(bar.maximum(), before)
        self.assertEqual(bar.value(), bar.maximum())
        self.assertTrue(old.isVisible())
        self.assertTrue(new.isVisible())

    def test_clear_keeps_scroll_layout_spacer(self):
        self.panel._add_bubble("旧回复", "assistant")
        self.panel._clear_messages()
        self.settle()
        self.assertEqual(self.panel.msg_layout.count(), 1)
        self.assertFalse(self.panel.clear_btn.isVisible())

    def test_old_bubbles_fade_but_history_can_be_restored(self):
        first = self.panel._add_bubble("第一条\n" * 30, "assistant")
        second = self.panel._add_bubble("第二条\n" * 10, "user")
        third = self.panel._add_bubble("第三条\n" * 10, "assistant")
        self.settle()
        # 断开滚动联动再验。这条链是「滚到底就淡出旧气泡」,与本用例要测的
        # 「滚上去恢复历史」无关;而 _scroll_to_bottom 排的 singleShot 会在
        # settle() 里把滚动条又拉到底、重新触发淡出,断言随套件负载随机失败
        # (单跑必过、全量偶挂)。这里只隔离干扰源,不改被测行为。
        self.panel.scroll.verticalScrollBar().valueChanged.disconnect(
            self.panel._on_scroll_value_changed
        )
        self.panel._fade_excess_bubbles()
        self.panel._bubble_animations[first].setDuration(0)
        self.panel._bubble_animations[first].stop()
        self.panel._bubble_effects[first].setOpacity(0.0)
        self.assertEqual(self.panel._bubble_effects[first].opacity(), 0.0)
        self.panel._restore_bubbles()
        self.settle()
        self.assertEqual(self.panel._bubble_effects[first].opacity(), 1.0)
        self.assertTrue(first.isVisible())
        self.assertTrue(second.isVisible())
        self.assertTrue(third.isVisible())


if __name__ == "__main__":
    unittest.main()

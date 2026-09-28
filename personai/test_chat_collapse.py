"""聊天框要有一眼能找到的出口:「收起」按钮 + Esc,都收起聊天回全身立绘。

以前唯一的收起方式是双击立绘——不直观,而且用户得记得。
"""
from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, Qt  # noqa: E402
from PySide6.QtGui import QKeyEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from personai.desktop import pet_window as wp  # noqa: E402


def _ensure_app() -> QApplication:
    app = QApplication.instance()
    return app if isinstance(app, QApplication) else QApplication([])


class CollapseChatTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = _ensure_app()

    def setUp(self) -> None:
        self.pet = wp.PetWindow()
        self.pet.show()
        self.pet.set_chat_visible(True)
        for _ in range(4):
            self._app.processEvents()

    def tearDown(self) -> None:
        self.pet.close()
        self.pet.deleteLater()

    def test_collapse_button_is_always_visible_while_chatting(self) -> None:
        btn = self.pet.chat.collapse_btn
        self.assertFalse(btn.isHidden(), "聊天打开时「收起」必须一直露着,不像清空/重试那样按需出现")

    def test_collapse_button_hides_chat(self) -> None:
        self.assertTrue(self.pet._chat_visible)
        self.pet.chat.collapse_btn.click()
        for _ in range(4):
            self._app.processEvents()
        self.assertFalse(self.pet._chat_visible, "点「收起」要真的收起聊天")
        self.assertFalse(self.pet._msg_area.isVisible())
        self.assertFalse(self.pet._panel.isVisible())

    def test_escape_in_input_hides_chat(self) -> None:
        inp = self.pet.chat.input
        inp.setFocus()
        esc = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(inp, esc)
        for _ in range(4):
            self._app.processEvents()
        self.assertFalse(self.pet._chat_visible, "输入框里按 Esc 要收起聊天")

    def test_escape_does_not_eat_typed_text(self) -> None:
        # Esc 只收起,不能把没发出去的草稿清掉
        inp = self.pet.chat.input
        inp.setPlainText("还没发的草稿")
        esc = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(inp, esc)
        self.assertEqual(inp.toPlainText(), "还没发的草稿")

    def test_reopen_after_collapse_works(self) -> None:
        self.pet.chat.collapse_btn.click()
        for _ in range(4):
            self._app.processEvents()
        self.pet.set_chat_visible(True)
        for _ in range(4):
            self._app.processEvents()
        self.assertTrue(self.pet._chat_visible)
        self.assertTrue(self.pet._msg_area.isVisible())


if __name__ == "__main__":
    unittest.main()

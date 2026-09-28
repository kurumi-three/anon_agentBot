"""桌宠空间关闭后重开的回归测试。

bug:TaskCanvasWindow.closeEvent 会拆掉 WebEngineView(view=None),
而托盘永久缓存窗口对象——关过一次再打开只会 _present 一个空壳窗,
表现为「桌宠空间打开后什么都没有」。修复后托盘发现画布已拆芯即丢弃重建。

用假画布类注入,不真的拉起 QtWebEngine。
"""
from __future__ import annotations

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402
from PySide6.QtCore import QObject, Signal

from personai.desktop import tray as tray_mod  # noqa: E402
from personai.desktop.tray import TrayController  # noqa: E402


def _ensure_app() -> QApplication:
    app = QApplication.instance()
    return app if isinstance(app, QApplication) else QApplication([])


class _FakeCanvas(QObject):
    admin_requested = Signal(str)
    instances: list["_FakeCanvas"] = []

    def __init__(self, manager, parent=None) -> None:
        super().__init__(parent)
        self.view = object()  # 活的 WebEngineView 替身
        self.deleted = False
        _FakeCanvas.instances.append(self)

    def deleteLater(self) -> None:
        self.deleted = True

    def close(self) -> None:
        pass


class CanvasReopenTests(unittest.TestCase):
    def setUp(self) -> None:
        self.app = _ensure_app()
        _FakeCanvas.instances = []
        self.tc = TrayController(QWidget(), workspace_manager=object())
        self.addCleanup(self.tc.shutdown)

    def _open(self) -> None:
        with patch(
            "personai.desktop.task_window.TaskCanvasWindow", _FakeCanvas
        ), patch.object(tray_mod, "_present"):
            self.tc._open_task_canvas()

    def test_reuses_live_canvas(self) -> None:
        self._open()
        first = self.tc._task_canvas
        self._open()
        self.assertIs(self.tc._task_canvas, first, "没关过的画布应复用(快速调回)")
        self.assertEqual(len(_FakeCanvas.instances), 1)

    def test_rebuilds_after_teardown(self) -> None:
        self._open()
        first = self.tc._task_canvas
        first.view = None  # 模拟 closeEvent → _teardown_web 之后的状态
        self._open()
        self.assertIsNot(self.tc._task_canvas, first, "拆过芯的画布必须重建")
        self.assertTrue(first.deleted, "空壳应被 deleteLater 回收")
        self.assertIsNotNone(self.tc._task_canvas.view)
        self.assertEqual(len(_FakeCanvas.instances), 2)

    def test_reopen_after_rebuild_reuses_again(self) -> None:
        self._open()
        self.tc._task_canvas.view = None
        self._open()
        second = self.tc._task_canvas
        self._open()
        self.assertIs(self.tc._task_canvas, second)
        self.assertEqual(len(_FakeCanvas.instances), 2)

    def test_destroying_old_canvas_does_not_forget_replacement(self) -> None:
        self._open()
        first = self.tc._task_canvas
        first.view = None
        self._open()
        second = self.tc._task_canvas

        self.tc._forget_task_canvas(first)

        self.assertIs(self.tc._task_canvas, second)

    def test_destroying_current_canvas_clears_cache(self) -> None:
        self._open()
        current = self.tc._task_canvas
        self.tc._forget_task_canvas(current)
        self.assertIsNone(self.tc._task_canvas)

    def test_tray_opens_web_admin(self) -> None:
        with patch.object(self.tc._admin_launcher, "open") as open_admin:
            self.tc._open_web_admin()
            open_admin.assert_called_once_with()

    def test_canvas_and_tray_share_admin_launcher(self) -> None:
        with patch.object(self.tc._admin_launcher, "open") as open_admin:
            self._open()
            self.tc._task_canvas.admin_requested.emit("memory")
            open_admin.assert_called_once_with("memory")


if __name__ == "__main__":
    unittest.main()

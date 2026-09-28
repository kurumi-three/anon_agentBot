"""托盘通知线程安全单测:后台线程调 show_message,实际投递必须回主线程。

背景:scheduler_service 的日记/GitHub 速报动作在 daemon 线程里调
notification_service.notify → TrayController.show_message。修复前它直接
tray.showMessage(跨线程碰 Qt GUI,未定义行为);修复后经 _message_requested
信号排队回主线程。本测试验证的就是这条信号通路的线程归属。
"""
from __future__ import annotations

import os
import threading
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from personai.desktop.tray import TrayController  # noqa: E402


def _ensure_app() -> QApplication:
    app = QApplication.instance()
    return app if isinstance(app, QApplication) else QApplication([])


class TrayNotifyThreadingTests(unittest.TestCase):
    def test_worker_thread_message_is_delivered_on_main_thread(self) -> None:
        app = _ensure_app()
        pet = QWidget()
        tc = TrayController(pet)
        received: list[tuple[str, str, threading.Thread]] = []
        tc._message_requested.connect(
            lambda t, b: received.append((t, b, threading.current_thread()))
        )

        worker = threading.Thread(
            target=lambda: tc.show_message("日记写好了", "点开看看"), daemon=True
        )
        worker.start()
        worker.join(2.0)

        # 队列连接要跑一轮事件循环才投递
        deadline = time.monotonic() + 2.0
        while not received and time.monotonic() < deadline:
            QCoreApplication.processEvents()
        self.assertTrue(received, "信号没有投递到主线程")
        title, body, thread = received[0]
        self.assertEqual(title, "日记写好了")
        self.assertEqual(body, "点开看看")
        self.assertIs(thread, threading.main_thread())

    def test_main_thread_call_still_works(self) -> None:
        _ensure_app()
        pet = QWidget()
        tc = TrayController(pet)
        received: list[str] = []
        tc._message_requested.connect(lambda t, b: received.append(t))
        tc.show_message("提醒")
        QCoreApplication.processEvents()
        self.assertEqual(received, ["提醒"])


if __name__ == "__main__":
    unittest.main()

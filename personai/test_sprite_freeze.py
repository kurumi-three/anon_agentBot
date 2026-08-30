"""立绘「点一下就卡住不动」的回归测试。

现象：聊天时点立绘，有时桌宠就定格不动了，日志还一片干净。

两条成因，各自钉一组：
1. mouseReleaseEvent 丢了 → _dragging 永远 True → _tick 里的视线跟随
   被 `not self._dragging` 挡掉，再也不恢复。右键菜单的嵌套事件循环、
   点击瞬间整窗 setFixedSize、鼠标抓取被抢走，都会丢松开事件。
2. 渲染静默失败 → paintEvent 不绘制 → 定格在上一帧，且不留任何日志。
"""
from __future__ import annotations

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from personai.live2d_pet import Live2DPet  # noqa: E402


def _ensure_app() -> QApplication:
    app = QApplication.instance()
    return app if isinstance(app, QApplication) else QApplication([])


class _Bare(Live2DPet):
    """绕开 __init__（要 GL 和真模型），只装配自愈逻辑用得到的字段。"""

    def __init__(self) -> None:  # noqa: D107
        pass


def _stuck_pet(released_calls: list):
    pet = _Bare()
    pet._dragging = True
    pet._moved = False
    pet._press_pos = None
    pet._no_button_ticks = 0
    pet._on_drag_window = lambda pos, pressed: released_calls.append(pressed)
    return pet


class StuckDragHealTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = _ensure_app()

    def test_lost_release_is_healed_after_a_few_frames(self) -> None:
        calls: list = []
        pet = _stuck_pet(calls)

        with patch.object(
            QApplication, "mouseButtons", return_value=Qt.MouseButton.NoButton
        ):
            for _ in range(5):
                pet._heal_stuck_drag()

        self.assertFalse(pet._dragging, "没按键却还 dragging,必须自愈")
        self.assertEqual(calls, [None], "自愈时要补发一次「松开」通知窗口")

    def test_does_not_fire_on_the_very_first_frame(self) -> None:
        """刚按下时系统按键状态可能还没同步,不能立刻判定丢事件。"""
        calls: list = []
        pet = _stuck_pet(calls)

        with patch.object(
            QApplication, "mouseButtons", return_value=Qt.MouseButton.NoButton
        ):
            pet._heal_stuck_drag()

        self.assertTrue(pet._dragging, "第一帧不许自愈,避开按下瞬间的竞态")
        self.assertEqual(calls, [])

    def test_real_drag_is_left_alone(self) -> None:
        calls: list = []
        pet = _stuck_pet(calls)

        with patch.object(
            QApplication, "mouseButtons", return_value=Qt.MouseButton.LeftButton
        ):
            for _ in range(10):
                pet._heal_stuck_drag()

        self.assertTrue(pet._dragging, "真的按着就不能打断拖动")
        self.assertEqual(calls, [])

    def test_counter_resets_when_button_comes_back(self) -> None:
        # 抖动:没按键→按键→没按键,不该攒够次数就误伤
        calls: list = []
        pet = _stuck_pet(calls)

        with patch.object(
            QApplication, "mouseButtons", return_value=Qt.MouseButton.NoButton
        ):
            pet._heal_stuck_drag()
            pet._heal_stuck_drag()
        with patch.object(
            QApplication, "mouseButtons", return_value=Qt.MouseButton.LeftButton
        ):
            pet._heal_stuck_drag()

        self.assertTrue(pet._dragging)
        self.assertEqual(pet._no_button_ticks, 0, "按键回来要清零重数")

    def test_heal_survives_callback_failure(self) -> None:
        pet = _Bare()
        pet._dragging = True
        pet._moved = False
        pet._press_pos = None
        pet._no_button_ticks = 0

        def _boom(pos, pressed):
            raise RuntimeError("boom")

        pet._on_drag_window = _boom
        with patch.object(
            QApplication, "mouseButtons", return_value=Qt.MouseButton.NoButton
        ):
            for _ in range(4):
                pet._heal_stuck_drag()  # 不许抛

        self.assertFalse(pet._dragging, "回调炸了也要把状态清干净")

    def test_not_dragging_is_a_noop(self) -> None:
        calls: list = []
        pet = _stuck_pet(calls)
        pet._dragging = False
        pet._no_button_ticks = 7

        with patch.object(
            QApplication, "mouseButtons", return_value=Qt.MouseButton.NoButton
        ):
            pet._heal_stuck_drag()

        self.assertEqual(pet._no_button_ticks, 0)
        self.assertEqual(calls, [])


class RenderFailureIsLoggedTests(unittest.TestCase):
    """渲染静默失败必须留痕,否则用户报「卡住」时日志一片干净。"""

    def test_make_current_failure_is_counted_and_logged(self) -> None:
        from personai.live2d_render import Live2DRenderer

        renderer = Live2DRenderer.__new__(Live2DRenderer)
        renderer._ctx = None
        renderer._surface = None
        renderer._make_current_fails = 0

        with patch("personai.live2d_render._log") as log:
            self.assertFalse(renderer._make_current())
            self.assertEqual(renderer._make_current_fails, 1)
            self.assertTrue(log.warning.called, "第一次失败就要记一笔")

    def test_repeated_failures_are_throttled(self) -> None:
        from personai.live2d_render import Live2DRenderer

        renderer = Live2DRenderer.__new__(Live2DRenderer)
        renderer._ctx = None
        renderer._surface = None
        renderer._make_current_fails = 0

        with patch("personai.live2d_render._log") as log:
            for _ in range(50):
                renderer._make_current()
            # 30fps 下不能每帧刷一行:只在 1/30/300/3000 次时记
            self.assertLessEqual(log.warning.call_count, 3)
        self.assertEqual(renderer._make_current_fails, 50)


if __name__ == "__main__":
    unittest.main()

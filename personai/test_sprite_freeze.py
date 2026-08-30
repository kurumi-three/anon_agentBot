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
import time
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


class _FakeTop:
    """假的顶层窗口，只记录被标脏了几次。"""

    def __init__(self) -> None:
        self.update_calls = 0

    def update(self) -> None:
        self.update_calls += 1


class _TickBare(Live2DPet):
    """只验证 tick 的提交策略，不触碰 QWidget/GL。"""

    def __init__(self) -> None:  # noqa: D107
        self.repaint_calls = 0
        self.update_calls = 0
        self._top = None

    def repaint(self) -> None:
        self.repaint_calls += 1

    def update(self) -> None:
        self.update_calls += 1

    def window(self):
        return self._top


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


class FrameSubmissionTests(unittest.TestCase):
    """每帧必须标脏**整个顶层窗口**,且不能同步阻塞。

    两条来自现场的约束，方向相反，必须同时满足：

    1. 不能每帧同步 repaint()。整条绘制链(GL 渲染 + GPU 回读 + 裁剪 +
       分层窗口重合成)一旦超过 33ms，GUI 线程就只剩画图，输入被饿死——
       现象是「立绘不动，连字都打不进去」。

    2. 不能只标脏立绘自己。健康检查证明帧确实画出来了、像素确实在变
       (poseChanged/visibleImageChanged 都是 True)，但屏幕不更新，
       **连用户打的字也不更新**。输入框和立绘是不同的子控件，两个都不刷，
       说明陈旧的是整个透明窗口的表面。分层窗口的局部提交在分数缩放
       (dpr=1.25)下不可靠，只有整窗提交才可靠。
    """

    def _pet(self, top=None):
        pet = _TickBare()
        pet._ticks = 0
        pet._handle = None
        pet._dragging = False
        pet._last_forced_commit = 0.0
        pet._top = top
        pet._heal_stuck_drag = lambda: None  # type: ignore[method-assign]
        pet._publish_liveness = lambda: None  # type: ignore[method-assign]
        pet._maybe_log_display_health = lambda: None  # type: ignore[method-assign]
        pet._refresh_composited_surface = lambda: setattr(  # type: ignore[method-assign]
            pet, "forced_commits", getattr(pet, "forced_commits", 0) + 1
        )
        return pet

    def test_tick_dirties_the_whole_top_level_window(self) -> None:
        top = _FakeTop()
        pet = self._pet(top)
        pet._last_forced_commit = time.monotonic()  # 刚强刷过

        pet._tick()

        self.assertEqual(top.update_calls, 1, "必须标脏整窗,否则分层表面提交不可靠")
        self.assertEqual(pet.update_calls, 0, "不该只标脏立绘自己")
        self.assertEqual(pet.repaint_calls, 0, "每帧不许同步强制重绘")

    def test_falls_back_to_self_when_there_is_no_window(self) -> None:
        pet = self._pet(None)
        pet._last_forced_commit = time.monotonic()

        pet._tick()

        self.assertEqual(pet.update_calls, 1, "拿不到顶层窗口时退回标脏自己")

    def test_forced_commit_is_throttled_to_about_once_a_second(self) -> None:
        top = _FakeTop()
        pet = self._pet(top)
        pet._last_forced_commit = 0.0  # 从没强刷过 → 第一帧补一次

        pet._tick()
        first = getattr(pet, "forced_commits", 0)
        for _ in range(60):  # 约两秒的帧数
            pet._tick()

        self.assertEqual(first, 1, "隔了足够久就该补一次强刷")
        self.assertLessEqual(
            getattr(pet, "forced_commits", 0), 2, "同步强刷必须限流,不能回到每帧一次"
        )
        self.assertEqual(top.update_calls, 61, "每帧都要标脏整窗")

    def test_geometry_change_still_forces_a_composited_refresh(self) -> None:
        """限流不能把「几何变化后强刷」这条防线一起削掉。"""
        import inspect

        src = inspect.getsource(Live2DPet.set_display_state)
        self.assertIn("_refresh_composited_surface", src)
        refresh = inspect.getsource(Live2DPet._refresh_composited_surface)
        self.assertIn("repaint", refresh, "定点刷新仍要真的强制提交")
        self.assertIn("top", refresh, "强刷必须落到顶层窗口,不能只刷立绘")


class RenderSizeFollowsRequestTests(unittest.TestCase):
    """渲染尺寸要跟随请求值,别让调用方每帧做平滑缩放。"""

    def test_render_size_updates_when_widget_shape_changes(self) -> None:
        import inspect

        from personai.live2d_render import Live2DRenderer

        src = inspect.getsource(Live2DRenderer.render)
        self.assertIn("handle.render_size != (width, height)", src)
        self.assertNotIn(
            "if handle.render_size is None:",
            src,
            "只在首帧赋值会让聊天态一直按全身尺寸渲染,再每帧缩放一次",
        )


if __name__ == "__main__":
    unittest.main()

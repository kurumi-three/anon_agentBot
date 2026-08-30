"""GL 上下文守护 + GUI 卡死看门狗的回归测试。

背景：用户报「聊天开合几次后再点立绘，桌宠卡住，连它盖住那片屏幕的
其它软件都点不动了」。整片屏幕失效说明卡的是 GUI 线程本身——桌宠是
置顶窗口，主线程一卡，Windows 既重绘不了它、点击也无处可去。

排查发现全项目有四处原生 Live2D 调用没有当前 GL 上下文，且全在点击路径上。
在上下文外调 Cubism 是未定义行为，可能把显卡驱动卡在 GUI 线程上。
"""
from __future__ import annotations

import os
import threading
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from personai.live2d_render import Live2DRenderer  # noqa: E402


class _FakeModel:
    """记录每次原生调用时上下文是否是 current。"""

    def __init__(self, ctx) -> None:
        self._ctx = ctx
        self.calls: list[tuple[str, bool]] = []

    def _rec(self, name):
        self.calls.append((name, self._ctx.current))

    def HitPart(self, x, y, top_only):  # noqa: N802
        self._rec("HitPart")
        return ["PartHead"]

    def StartRandomMotion(self, group):  # noqa: N802
        self._rec("StartRandomMotion")

    def SetExpression(self, expr):  # noqa: N802
        self._rec("SetExpression")

    def AddExpression(self, expr):  # noqa: N802
        self._rec("AddExpression")

    def RemoveExpression(self, expr):  # noqa: N802
        self._rec("RemoveExpression")


class _FakeCtx:
    def __init__(self, ok: bool = True) -> None:
        self.current = False
        self._ok = ok
        self.done_calls = 0

    def makeCurrent(self, _surface):  # noqa: N802
        if not self._ok:
            return False
        self.current = True
        return True

    def doneCurrent(self):  # noqa: N802
        self.current = False
        self.done_calls += 1


class _Handle:
    def __init__(self, model) -> None:
        self.model = model
        self.emotion_expr = None
        self.gaze = None


def _renderer(ctx_ok: bool = True):
    r = Live2DRenderer.__new__(Live2DRenderer)
    ctx = _FakeCtx(ctx_ok)
    r._ctx = ctx
    r._surface = object()
    r._ok = True
    r._disposed = False
    r._make_current_fails = 0
    return r, ctx, _Handle(_FakeModel(ctx))


class NativeCallsNeedGlContextTests(unittest.TestCase):
    """每一次原生调用都必须发生在 current 上下文里。"""

    def test_hit_part_runs_inside_context(self) -> None:
        r, ctx, handle = _renderer()
        hits = r.hit_part(handle, 10.0, 20.0)
        self.assertEqual(hits, ["PartHead"])
        self.assertEqual(handle.model.calls, [("HitPart", True)])
        self.assertFalse(ctx.current, "用完要 doneCurrent,不能一直霸占上下文")

    def test_start_random_motion_runs_inside_context(self) -> None:
        r, ctx, handle = _renderer()
        r.start_random_motion(handle, "Idle")
        self.assertEqual(handle.model.calls, [("StartRandomMotion", True)])
        self.assertFalse(ctx.current)

    def test_set_expression_runs_inside_context(self) -> None:
        r, ctx, handle = _renderer()
        r.set_expression(handle, "exp01")
        self.assertEqual(handle.model.calls, [("SetExpression", True)])
        self.assertFalse(ctx.current)

    def test_emotion_expression_add_and_remove_inside_context(self) -> None:
        r, ctx, handle = _renderer()
        r.set_emotion_expression(handle, "smile")
        r.set_emotion_expression(handle, "angry")
        names = [c[0] for c in handle.model.calls]
        self.assertEqual(names, ["AddExpression", "RemoveExpression", "AddExpression"])
        self.assertTrue(
            all(inside for _n, inside in handle.model.calls),
            "Add/RemoveExpression 都必须在上下文内",
        )
        self.assertFalse(ctx.current)

    def test_no_native_call_when_context_unavailable(self) -> None:
        # 拿不到上下文时宁可不动作,也绝不裸调原生 API
        r, _ctx, handle = _renderer(ctx_ok=False)
        self.assertEqual(r.hit_part(handle, 1, 1), [])
        r.start_random_motion(handle, "Idle")
        r.set_expression(handle, "exp01")
        r.set_emotion_expression(handle, "smile")
        self.assertEqual(handle.model.calls, [], "上下文不可用时一次都不许调")

    def test_context_released_even_when_native_call_raises(self) -> None:
        r, ctx, handle = _renderer()

        def _boom(*_a):
            raise RuntimeError("boom")

        handle.model.StartRandomMotion = _boom
        r.start_random_motion(handle, "Idle")  # 不许抛
        self.assertFalse(ctx.current, "原生调用炸了也要 doneCurrent,否则上下文泄漏")

    def test_drag_needs_no_context(self) -> None:
        # drag 是纯 Python 计算,不该为它白白切上下文
        r, ctx, handle = _renderer()
        r.drag(handle, 0.5, -0.5)
        self.assertEqual(handle.model.calls, [])
        self.assertEqual(ctx.done_calls, 0)
        self.assertIsNotNone(handle.gaze)


class UiStallWatchdogTests(unittest.TestCase):
    """GUI 卡住时,只有独立线程能抓到现场——Qt 定时器自己也跟着卡了。"""

    def test_stall_is_detected_and_logged_once(self) -> None:
        from unittest.mock import patch

        from personai.ui_watchdog import UiStallWatchdog

        dog = UiStallWatchdog(stall_seconds=1.0)
        dog._gui_thread_id = threading.get_ident()
        dog._last_beat = time.monotonic() - 5.0  # 装作已经卡了 5 秒

        with patch("personai.ui_watchdog._log") as log:
            watcher = threading.Thread(target=dog._watch, daemon=True)
            watcher.start()
            time.sleep(1.6)
            dog.stop()
            watcher.join(2.0)

            self.assertTrue(log.error.called, "卡死必须报错并打栈")
            self.assertEqual(log.error.call_count, 1, "同一次卡死只报一次,不刷屏")

    def test_healthy_gui_is_not_reported(self) -> None:
        from unittest.mock import patch

        from personai.ui_watchdog import UiStallWatchdog

        dog = UiStallWatchdog(stall_seconds=5.0)
        dog._last_beat = time.monotonic()

        with patch("personai.ui_watchdog._log") as log:
            watcher = threading.Thread(target=dog._watch, daemon=True)
            watcher.start()
            time.sleep(1.3)
            dog.stop()
            watcher.join(2.0)
            self.assertFalse(log.error.called, "没卡就不许报")

    def test_recovery_is_logged_and_rearms(self) -> None:
        from unittest.mock import patch

        from personai.ui_watchdog import UiStallWatchdog

        dog = UiStallWatchdog(stall_seconds=1.0)
        dog._reported = True
        with patch("personai.ui_watchdog._log") as log:
            dog._beat()
            self.assertTrue(log.info.called, "恢复要记一行")
        self.assertFalse(dog._reported, "恢复后要重新武装,下次还能报")

    def test_main_stack_is_capturable(self) -> None:
        from personai.ui_watchdog import UiStallWatchdog

        dog = UiStallWatchdog()
        dog._gui_thread_id = threading.get_ident()
        stack = dog._main_stack()
        self.assertIn("test_main_stack_is_capturable", stack, "栈里要能看到调用点")


if __name__ == "__main__":
    unittest.main()

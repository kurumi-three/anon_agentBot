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


class SpriteLivenessTests(unittest.TestCase):
    """进程活着 ≠ 立绘在动。

    实测教训：一次真实卡死里,GUI 线程完全正常、渲染失败计数是 0,
    日志一片干净——因为「渲染一切正常」和「渲染循环压根没跑」在日志里
    长得一模一样。这组测试钉的就是把这两种情况分开报。
    """

    def _dog(self, snap):
        from personai.ui_watchdog import UiStallWatchdog

        return UiStallWatchdog(stall_seconds=1.0, sprite_liveness=lambda: snap)

    def test_tick_stopped_is_reported_as_loop_stalled(self) -> None:
        from unittest.mock import patch

        old = time.monotonic() - 30
        dog = self._dog({"at": old, "frames": 7, "visible": True})
        dog._last_frames = 7
        dog._frames_since = old

        with patch("personai.ui_watchdog._log") as log:
            dog._check_sprite()
            self.assertTrue(log.error.called)
            msg = log.error.call_args[0][0]
            self.assertIn("渲染循环已停摆", msg, "tick 停了要明确报「循环停摆」")

    def test_ticking_but_no_frames_is_reported_differently(self) -> None:
        from unittest.mock import patch

        now = time.monotonic()
        dog = self._dog({"at": now, "frames": 7, "visible": True})
        dog._last_frames = 7
        dog._frames_since = now - 30  # 帧数 30 秒没涨,但 tick 是新鲜的

        with patch("personai.ui_watchdog._log") as log:
            dog._check_sprite()
            self.assertTrue(log.error.called)
            msg = log.error.call_args[0][0]
            self.assertIn("没有出新帧", msg, "tick 在跑就该报另一种成因")

    def test_advancing_frames_are_quiet(self) -> None:
        from unittest.mock import patch

        now = time.monotonic()
        dog = self._dog({"at": now, "frames": 8, "visible": True})
        dog._last_frames = 7
        dog._frames_since = now - 30

        with patch("personai.ui_watchdog._log") as log:
            dog._check_sprite()
            self.assertFalse(log.error.called, "帧数在涨就不许报")

    def test_changing_pose_with_frozen_visible_image_is_reported(self) -> None:
        """模型参数在动不能掩盖聊天裁剪区域已经像素级定格。"""
        from unittest.mock import patch

        now = time.monotonic()
        snap = {
            "at": now,
            "frames": 8,
            "visible": True,
            "pose_signature": "pose-new",
            "image_signature": "image-frozen",
        }
        dog = self._dog(snap)
        dog._last_frames = 7
        dog._last_pose_signature = "pose-old"
        dog._pose_since = now - 10
        dog._last_image_signature = "image-frozen"
        dog._image_since = now - 10

        with patch("personai.ui_watchdog._log") as log:
            dog._check_sprite()

        self.assertTrue(log.error.called)
        self.assertIn("可见图像", log.error.call_args[0][0])
        self.assertIn("模型参数仍在变化", log.error.call_args[0][2])

    def test_visible_image_change_recovers_and_rearms_signature_watch(self) -> None:
        from unittest.mock import patch

        now = time.monotonic()
        dog = self._dog(
            {
                "at": now,
                "frames": 8,
                "visible": True,
                "pose_signature": "pose",
                "image_signature": "image-new",
            }
        )
        dog._last_frames = 7
        dog._last_image_signature = "image-old"
        dog._image_since = now - 10
        dog._signature_reported = True

        with patch("personai.ui_watchdog._log") as log:
            dog._check_sprite()

        self.assertFalse(dog._signature_reported)
        self.assertTrue(log.info.called)
        self.assertIn("可见图像已恢复变化", log.info.call_args[0][0])

    def test_changing_visible_image_never_reports_signature_freeze(self) -> None:
        from unittest.mock import patch

        now = time.monotonic()
        dog = self._dog(
            {
                "at": now,
                "frames": 8,
                "visible": True,
                "pose_signature": "pose",
                "image_signature": "image-new",
            }
        )
        dog._last_frames = 7
        dog._last_image_signature = "image-old"
        dog._image_since = now - 10

        with patch("personai.ui_watchdog._log") as log:
            dog._check_sprite()

        self.assertFalse(log.error.called)

    def test_hidden_sprite_is_not_reported(self) -> None:
        from unittest.mock import patch

        # 反作弊隐藏桌宠时渲染本来就该停,不是故障
        dog = self._dog({"at": time.monotonic() - 30, "frames": 7, "visible": False})
        with patch("personai.ui_watchdog._log") as log:
            dog._check_sprite()
            self.assertFalse(log.error.called)

    def test_recovery_is_logged_and_rearms(self) -> None:
        from unittest.mock import patch

        now = time.monotonic()
        dog = self._dog({"at": now, "frames": 9, "visible": True})
        dog._last_frames = 8
        dog._sprite_reported = True

        with patch("personai.ui_watchdog._log") as log:
            dog._check_sprite()
            self.assertTrue(log.info.called)
        self.assertFalse(dog._sprite_reported, "恢复后要重新武装")

    def test_missing_provider_is_a_noop(self) -> None:
        from unittest.mock import patch

        from personai.ui_watchdog import UiStallWatchdog

        # Doro 兜底立绘没有 _liveness,拿不到就只盯 GUI 线程
        dog = UiStallWatchdog(stall_seconds=1.0, sprite_liveness=lambda: None)
        with patch("personai.ui_watchdog._log") as log:
            dog._check_sprite()
            self.assertFalse(log.error.called)

    def test_provider_failure_does_not_kill_watchdog(self) -> None:
        from unittest.mock import patch

        from personai.ui_watchdog import UiStallWatchdog

        def _boom():
            raise RuntimeError("boom")

        dog = UiStallWatchdog(stall_seconds=1.0, sprite_liveness=_boom)
        with patch("personai.ui_watchdog._log"):
            dog._check_sprite()  # 不许抛


class StaleSurfaceSelfHealTests(unittest.TestCase):
    """一直在出新帧、屏幕却纹丝不动 → 分层窗口表面陈旧,自己纠正。

    这个故障取决于显示器缩放、窗口移动等环境因素,开发机上复现不出来。
    多轮排查里我在自己机器上怎么测都是「屏幕在刷新」,用户那边却一直卡——
    所以改成让它在用户机器上自己发现、自己修,并留下日志。
    """

    def _dog(self, snap, shots):
        from personai import ui_watchdog as uw

        dog = uw.UiStallWatchdog(stall_seconds=1.0, sprite_liveness=lambda: snap)
        seq = list(shots)
        dog._grab = staticmethod(lambda _r: seq.pop(0) if seq else None)  # type: ignore
        return dog

    def _snap(self, frames, **kw):
        base = {
            "screen_rect": (0, 0, 100, 100),
            "visible": True,
            "dragging": False,
            "frames": frames,
            "image_signature": f"sig{frames}",  # 应用画出来的内容在变
            "widget_size": (260, 152),
            "window_size": (400, 542),
            "dpr": 1.25,
            "ticks": 100,
        }
        base.update(kw)
        return base

    def _advance(self, dog, snap, frames_seq):
        for f in frames_seq:
            snap["frames"] = f
            snap["image_signature"] = f"sig{f}"
            dog._check_screen()

    def test_identical_screen_while_drawing_triggers_repair(self) -> None:
        from unittest.mock import patch

        emitted = []
        snap = self._snap(0)
        dog = self._dog(snap, [b"same", b"same", b"same"])
        dog.surface_stale.connect(lambda: emitted.append(1))

        with patch("personai.ui_watchdog._log"):
            self._advance(dog, snap, (100, 200, 300))

        self.assertTrue(emitted, "画了却不刷新,必须自己纠正")

    def test_signature_only_accelerates_never_blocks(self) -> None:
        """签名是**加速证据**,不是硬门槛。

        真实事故:签名约 3 次/秒才更新,而看门狗每秒采样一次 —— 拿它做硬门槛
        时会因采样锯齿反复读到同一个值,把真卡住整个漏掉(用户报「卡住了」
        而日志一条都没有)。所以拿不到佐证时只是等更久,不是永远不报。
        """
        from unittest.mock import patch
        from personai import ui_watchdog as uw

        emitted = []
        snap = self._snap(0, image_signature="frozen")
        dog = self._dog(snap, [b"same"] * (uw.STALE_SAMPLES_NO_PROOF + 3))
        dog.surface_stale.connect(lambda: emitted.append(1))

        with patch("personai.ui_watchdog._log"):
            for i in range(uw.STALE_SAMPLES_NO_PROOF + 2):
                snap["frames"] = 100 * (i + 1)
                snap["image_signature"] = "frozen"  # 签名一直不变
                dog._check_screen()

        self.assertTrue(emitted, "没有佐证也必须在长窗口后报出来,不能永远漏掉")

    def test_proof_fires_sooner_than_no_proof(self) -> None:
        """有佐证时用短窗口,尽快恢复画面。"""
        from unittest.mock import patch
        from personai import ui_watchdog as uw

        self.assertLess(uw.STALE_SAMPLES, uw.STALE_SAMPLES_NO_PROOF)

        emitted = []
        snap = self._snap(0)
        dog = self._dog(snap, [b"same"] * 5)
        dog.surface_stale.connect(lambda: emitted.append(1))

        with patch("personai.ui_watchdog._log"):
            # 第一次调用只是建基线,之后才开始累计陈旧轮数
            self._advance(dog, snap, (100, 200, 300))

        self.assertTrue(emitted, "有佐证时应当在短窗口内就动手")

    def test_changing_screen_never_triggers_repair(self) -> None:
        from unittest.mock import patch

        emitted = []
        snap = self._snap(0)
        dog = self._dog(snap, [b"a", b"b", b"c", b"d"])
        dog.surface_stale.connect(lambda: emitted.append(1))

        with patch("personai.ui_watchdog._log"):
            self._advance(dog, snap, (100, 200, 300, 400))

        self.assertEqual(emitted, [], "屏幕在变就不许乱修")

    def test_idle_app_is_not_mistaken_for_stale(self) -> None:
        """没画几帧时屏幕本来就该不变,不能当成故障。"""
        from unittest.mock import patch

        emitted = []
        snap = self._snap(0)
        dog = self._dog(snap, [b"same", b"same", b"same"])
        dog.surface_stale.connect(lambda: emitted.append(1))

        with patch("personai.ui_watchdog._log"):
            self._advance(dog, snap, (1, 2, 3))  # 几乎没画

        self.assertEqual(emitted, [])

    def test_dragging_is_skipped(self) -> None:
        from unittest.mock import patch

        emitted = []
        snap = self._snap(0, dragging=True)
        dog = self._dog(snap, [b"same"] * 4)
        dog.surface_stale.connect(lambda: emitted.append(1))

        with patch("personai.ui_watchdog._log"):
            self._advance(dog, snap, (100, 200, 300))

        self.assertEqual(emitted, [], "拖动中窗口本来就在动,不判定")

    def test_hidden_is_skipped(self) -> None:
        from unittest.mock import patch

        emitted = []
        snap = self._snap(0, visible=False)
        dog = self._dog(snap, [b"same"] * 4)
        dog.surface_stale.connect(lambda: emitted.append(1))

        with patch("personai.ui_watchdog._log"):
            self._advance(dog, snap, (100, 200, 300))

        self.assertEqual(emitted, [])

    def test_grab_failure_is_harmless(self) -> None:
        from unittest.mock import patch

        from personai import ui_watchdog as uw

        dog = uw.UiStallWatchdog(stall_seconds=1.0, sprite_liveness=lambda: self._snap(100))
        dog._grab = staticmethod(lambda _r: None)  # type: ignore
        with patch("personai.ui_watchdog._log"):
            dog._check_screen()  # 缺 mss / 抓屏失败都不许抛

    def test_repair_is_wired_in_app(self) -> None:
        import inspect

        from personai import app

        src = inspect.getsource(app.run)
        self.assertIn("surface_stale.connect", src, "信号必须接到修复动作上")
        self.assertIn("_force_surface_commit", src)


if __name__ == "__main__":
    unittest.main()

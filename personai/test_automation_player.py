"""自动游玩状态机单测。

全部针对纯逻辑 / 可注入依赖，不需要真游戏、不需要 Windows、不发一次真点击：
- decide_action 是纯函数，直接喂状态
- 循环部分用假 window_control / 假 guard 打桩，只验证「什么时候该停」
"""
from __future__ import annotations

import unittest
from unittest.mock import patch

from personai.automation.player import (
    Action,
    GalgamePlayer,
    STUCK_WINDOW,
    decide_action,
)
from personai.automation.types import ClickTarget, WindowHandle


def _target(x: int = 100, y: int = 200) -> ClickTarget:
    return ClickTarget(x=x, y=y, description="t")


def _window(process: str = "game.exe") -> WindowHandle:
    return WindowHandle(
        hwnd=1234, title="My VN", process=process, x=0, y=0, width=1280, height=720
    )


class _FakeGuard:
    """只记录调用、按预设放行/拒绝的假门控。"""

    def __init__(self, ok: bool = True, reason: str = "") -> None:
        self._ok = ok
        self._reason = reason
        self.checks = 0

    def check(self, window, **_kwargs):  # noqa: ANN001
        self.checks += 1
        return self._ok, self._reason

    def record_success(self) -> None:
        pass

    def record_failure(self, reason: str) -> None:
        pass


class DecideDialogueTest(unittest.TestCase):
    def test_dialogue_clicks_continue(self) -> None:
        action = decide_action(
            "dialogue",
            {"continue_button": _target(640, 612)},
            state_history=["dialogue"],
        )
        self.assertEqual(action.kind, "click")
        assert action.target is not None
        self.assertEqual((action.target.x, action.target.y), (640, 612))

    def test_dialogue_without_target_waits(self) -> None:
        action = decide_action("dialogue", {}, state_history=["dialogue"])
        self.assertEqual(action.kind, "wait")


class DecideChoiceTest(unittest.TestCase):
    def _meta(self):
        return {
            "choices": [
                ("去图书馆", _target(500, 300)),
                ("回教室", _target(500, 360)),
                ("上天台", _target(500, 420)),
            ]
        }

    def test_choice_uses_decider_index(self) -> None:
        action = decide_action(
            "choice", self._meta(), state_history=["choice"], choose_fn=lambda _t: 2
        )
        self.assertEqual(action.kind, "click")
        assert action.target is not None
        self.assertEqual(action.target.y, 420)
        self.assertIn("上天台", action.reason)

    def test_choice_defaults_to_first_without_decider(self) -> None:
        action = decide_action("choice", self._meta(), state_history=["choice"])
        assert action.target is not None
        self.assertEqual(action.target.y, 300)

    def test_out_of_range_index_falls_back_to_first(self) -> None:
        action = decide_action(
            "choice", self._meta(), state_history=["choice"], choose_fn=lambda _t: 99
        )
        assert action.target is not None
        self.assertEqual(action.target.y, 300)

    def test_decider_exception_falls_back_to_first(self) -> None:
        def boom(_texts):
            raise RuntimeError("model down")

        action = decide_action(
            "choice", self._meta(), state_history=["choice"], choose_fn=boom
        )
        self.assertEqual(action.kind, "click")
        assert action.target is not None
        self.assertEqual(action.target.y, 300)

    def test_decider_receives_option_texts(self) -> None:
        seen: list[list[str]] = []

        def spy(texts):
            seen.append(texts)
            return 1

        decide_action("choice", self._meta(), state_history=["choice"], choose_fn=spy)
        self.assertEqual(seen, [["去图书馆", "回教室", "上天台"]])

    def test_choice_without_candidates_waits(self) -> None:
        action = decide_action("choice", {"choices": []}, state_history=["choice"])
        self.assertEqual(action.kind, "wait")


class DecideSafetyTest(unittest.TestCase):
    def test_menu_pauses_instead_of_clicking(self) -> None:
        # 存档/读档界面点错代价高，必须停手
        action = decide_action("menu", {}, state_history=["menu"])
        self.assertEqual(action.kind, "pause")
        self.assertTrue(action.is_terminal)

    def test_cg_waits_longer(self) -> None:
        action = decide_action("cg", {}, state_history=["cg"])
        self.assertEqual(action.kind, "wait")
        self.assertGreater(action.wait_seconds, 0)

    def test_unknown_waits(self) -> None:
        action = decide_action("unknown", {}, state_history=["unknown"])
        self.assertEqual(action.kind, "wait")

    def test_stuck_history_pauses(self) -> None:
        action = decide_action(
            "unknown", {}, state_history=["unknown"] * STUCK_WINDOW
        )
        self.assertEqual(action.kind, "pause")

    def test_long_dialogue_run_is_not_stuck(self) -> None:
        # 连续对话是正常推进，不能因此暂停
        action = decide_action(
            "dialogue",
            {"continue_button": _target()},
            state_history=["dialogue"] * (STUCK_WINDOW + 5),
        )
        self.assertEqual(action.kind, "click")


class PlayerLoopTest(unittest.TestCase):
    def test_requires_window_title(self) -> None:
        stats = GalgamePlayer("").run()
        self.assertEqual(stats.rounds, 0)
        self.assertIn("必须显式指定目标窗口", stats.stopped_reason)

    def test_stops_when_window_missing(self) -> None:
        with patch(
            "personai.automation.window_control.find_window_by_title", return_value=None
        ):
            stats = GalgamePlayer("VN", guard=_FakeGuard()).run()
        self.assertIn("找不到标题匹配", stats.stopped_reason)

    def test_stops_when_guard_rejects(self) -> None:
        guard = _FakeGuard(ok=False, reason="UI 自动化未开启")
        with patch(
            "personai.automation.window_control.find_window_by_title",
            return_value=_window(),
        ):
            stats = GalgamePlayer("VN", guard=guard).run()
        self.assertIn("安全门控拒绝", stats.stopped_reason)
        self.assertIn("UI 自动化未开启", stats.stopped_reason)

    def test_menu_state_pauses_loop_without_clicking(self) -> None:
        guard = _FakeGuard()
        with patch(
            "personai.automation.window_control.find_window_by_title",
            return_value=_window(),
        ), patch.object(
            GalgamePlayer, "_observe", return_value=("menu", {})
        ), patch(
            "personai.automation.input_sender.click_window"
        ) as click:
            stats = GalgamePlayer("VN", guard=guard, interval_seconds=0.5).run()
        click.assert_not_called()
        self.assertEqual(stats.clicks, 0)
        self.assertIn("菜单", stats.stopped_reason)

    def test_max_rounds_stops_loop(self) -> None:
        guard = _FakeGuard()
        with patch(
            "personai.automation.window_control.find_window_by_title",
            return_value=_window(),
        ), patch.object(
            GalgamePlayer, "_observe", return_value=("unknown", {})
        ):
            player = GalgamePlayer(
                "VN", guard=guard, interval_seconds=0.5, max_rounds=3
            )
            stats = player.run()
        # 3 轮 unknown 还没到卡死窗口，应因轮数上限停止
        self.assertEqual(stats.rounds, 3)
        self.assertIn("最大轮数", stats.stopped_reason)

    def test_dialogue_rounds_send_clicks(self) -> None:
        guard = _FakeGuard()
        with patch(
            "personai.automation.window_control.find_window_by_title",
            return_value=_window(),
        ), patch.object(
            GalgamePlayer,
            "_observe",
            return_value=("dialogue", {"continue_button": _target(640, 600)}),
        ), patch(
            "personai.automation.input_sender.click_window"
        ) as click:
            stats = GalgamePlayer(
                "VN", guard=guard, interval_seconds=0.5, max_rounds=4
            ).run()
        self.assertEqual(click.call_count, 4)
        self.assertEqual(stats.clicks, 4)

    def test_observe_failure_does_not_stop_immediately(self) -> None:
        guard = _FakeGuard()
        with patch(
            "personai.automation.window_control.find_window_by_title",
            return_value=_window(),
        ), patch.object(GalgamePlayer, "_observe", return_value=None):
            stats = GalgamePlayer(
                "VN", guard=guard, interval_seconds=0.5, max_rounds=2
            ).run()
        # 截图失败只记 unknown 继续，不是立刻退出
        self.assertEqual(stats.rounds, 2)
        self.assertEqual(stats.state_history, ["unknown", "unknown"])


if __name__ == "__main__":
    unittest.main()

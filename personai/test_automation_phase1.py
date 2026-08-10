"""Phase 1：safety_guard + input_sender + 配置门控 单测。

不真的点鼠标——win32gui.PostMessage 全部 mock 掉。重点验证：
  - 默认关闭时写工具不注册
  - 开启后反作弊/越界/白名单/连续失败锁定都能拦住
  - 通过门控时 PostMessage 被调用正确次数
"""
from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from personai.automation.input_sender import VK_CODES, _resolve_vk, click_window, send_key
from personai.automation.safety_guard import (
    SafetyError,
    SafetyGuard,
    get_safety_guard,
    reset_safety_guard_for_tests,
)
from personai.automation.types import WindowHandle
from personai.config import atomic_write_json
from personai.tools.policy import UIAutomationConfig, load_uiautomation_config
from personai.tools.registry import (
    ToolRegistry,
    get_default_registry,
    reset_default_registry_for_tests,
)


def _win(**kwargs) -> WindowHandle:
    base = dict(
        hwnd=4242,
        title="My Visual Novel",
        process="game.exe",
        x=100,
        y=50,
        width=1280,
        height=720,
    )
    base.update(kwargs)
    return WindowHandle(**base)


class UIAutomationConfigTest(unittest.TestCase):
    def test_defaults_disabled(self) -> None:
        cfg = load_uiautomation_config({})
        self.assertFalse(cfg.enabled)
        # 反作弊默认不阻断：桌宠是 overlay/GUI 自动化，不触发内核级反作弊
        self.assertFalse(cfg.deny_anti_cheat)
        self.assertEqual(cfg.allowed_processes, [])
        self.assertEqual(cfg.max_consecutive_failures, 3)

    def test_loads_section(self) -> None:
        cfg = load_uiautomation_config(
            {
                "tools": {
                    "uiAutomation": {
                        "enabled": True,
                        "allowedProcesses": ["renpy*", "game.exe"],
                        "denyAntiCheat": False,
                        "requireForeground": True,
                        "maxConsecutiveFailures": 5,
                    }
                }
            }
        )
        self.assertTrue(cfg.enabled)
        self.assertEqual(cfg.allowed_processes, ["renpy*", "game.exe"])
        self.assertFalse(cfg.deny_anti_cheat)
        self.assertTrue(cfg.require_foreground)
        self.assertEqual(cfg.max_consecutive_failures, 5)


class SafetyGuardTest(unittest.TestCase):
    def setUp(self) -> None:
        reset_safety_guard_for_tests()
        self.guard = SafetyGuard(
            config=UIAutomationConfig(enabled=True, max_consecutive_failures=3)
        )

    def tearDown(self) -> None:
        reset_safety_guard_for_tests()

    def test_disabled_rejects(self) -> None:
        self.guard.config = UIAutomationConfig(enabled=False)
        ok, err = self.guard.check(_win(), client_x=10, client_y=10)
        self.assertFalse(ok)
        self.assertIn("未开启", err)

    def test_anti_cheat_rejected_only_when_opted_in(self) -> None:
        # 默认（denyAntiCheat=False）只告警不阻断；显式打开才拒绝
        window = _win(
            title="三角洲行动",
            process="DeltaForceClient-Win64-Shipping.exe",
        )
        self.guard.config = UIAutomationConfig(enabled=True, deny_anti_cheat=True)
        with patch("personai.automation.window_control.available", return_value=True):
            ok, err = self.guard.check(window, client_x=100, client_y=100)
        self.assertFalse(ok)
        self.assertIn("反作弊", err)

    def test_whitelist_blocks_unknown_process(self) -> None:
        self.guard.config = UIAutomationConfig(
            enabled=True, allowed_processes=["renpy.exe", "ddl*"]
        )
        with patch("personai.automation.window_control.available", return_value=True), patch(
            "personai.automation.window_control.verify_click_safe",
            return_value=(True, ""),
        ):
            ok, err = self.guard.check(_win(process="notepad.exe"), client_x=10, client_y=10)
        self.assertFalse(ok)
        self.assertIn("白名单", err)

    def test_whitelist_allows_glob(self) -> None:
        self.guard.config = UIAutomationConfig(
            enabled=True, allowed_processes=["game*"]
        )
        with patch("personai.automation.window_control.available", return_value=True), patch(
            "personai.automation.window_control.verify_click_safe",
            return_value=(True, ""),
        ):
            ok, err = self.guard.check(_win(process="game.exe"), client_x=10, client_y=10)
        self.assertTrue(ok, err)

    def test_locks_after_consecutive_failures(self) -> None:
        for i in range(3):
            self.guard.record_failure(f"fail-{i}")
        self.assertTrue(self.guard.locked)
        ok, err = self.guard.check(_win(), client_x=10, client_y=10)
        self.assertFalse(ok)
        self.assertIn("安全锁", err)

    def test_reset_clears_lock(self) -> None:
        for _ in range(3):
            self.guard.record_failure("x")
        self.guard.reset()
        self.assertFalse(self.guard.locked)
        self.assertEqual(self.guard.failure_count, 0)

    def test_success_resets_failure_count(self) -> None:
        self.guard.record_failure("a")
        self.guard.record_failure("b")
        self.guard.record_success()
        self.assertEqual(self.guard.failure_count, 0)
        self.assertFalse(self.guard.locked)


class InputSenderTest(unittest.TestCase):
    def setUp(self) -> None:
        reset_safety_guard_for_tests()
        self.guard = SafetyGuard(config=UIAutomationConfig(enabled=True))
        self.window = _win()

    def tearDown(self) -> None:
        reset_safety_guard_for_tests()

    def test_click_posts_down_and_up(self) -> None:
        mock_gui = MagicMock()
        mock_gui.ScreenToClient.return_value = (640, 600)
        mock_gui.GetClientRect.return_value = (0, 0, 1280, 720)
        with patch("personai.automation.window_control.available", return_value=True), patch(
            "personai.automation.window_control.verify_click_safe",
            return_value=(True, ""),
        ), patch.dict("sys.modules", {"win32gui": mock_gui}), patch(
            "personai.automation.input_sender.time.sleep", return_value=None
        ):
            # input_sender 内部 `import win32gui`，需要 patch 它用的名字
            with patch("personai.automation.input_sender.win32gui", mock_gui, create=True):
                # 因为是函数内 import，patch 模块级不够；直接 patch builtins 路径
                import personai.automation.input_sender as mod

                real_click = mod.click_window

                # 重新绑定：让函数体内的 import win32gui 拿到 mock
                import builtins

                real_import = builtins.__import__

                def fake_import(name, *args, **kwargs):
                    if name == "win32gui":
                        return mock_gui
                    return real_import(name, *args, **kwargs)

                with patch("builtins.__import__", side_effect=fake_import):
                    click_window(self.window, 640, 600, guard=self.guard)

        self.assertEqual(mock_gui.PostMessage.call_count, 2)
        down_call, up_call = mock_gui.PostMessage.call_args_list
        self.assertEqual(down_call.args[0], self.window.hwnd)
        self.assertEqual(down_call.args[1], 0x0201)  # WM_LBUTTONDOWN
        self.assertEqual(up_call.args[1], 0x0202)  # WM_LBUTTONUP
        self.assertEqual(self.guard.failure_count, 0)

    def test_click_blocked_records_failure(self) -> None:
        self.guard.config = UIAutomationConfig(enabled=False)
        with self.assertRaises(SafetyError):
            click_window(self.window, 10, 10, guard=self.guard)
        self.assertEqual(self.guard.failure_count, 1)

    def test_send_key_space(self) -> None:
        mock_gui = MagicMock()
        import builtins

        real_import = builtins.__import__

        def fake_import(name, *args, **kwargs):
            if name == "win32gui":
                return mock_gui
            return real_import(name, *args, **kwargs)

        with patch("personai.automation.window_control.available", return_value=True), patch(
            "personai.automation.input_sender.time.sleep", return_value=None
        ), patch("builtins.__import__", side_effect=fake_import):
            send_key(self.window, "space", guard=self.guard)

        self.assertEqual(mock_gui.PostMessage.call_count, 2)
        down_call = mock_gui.PostMessage.call_args_list[0]
        self.assertEqual(down_call.args[1], 0x0100)  # WM_KEYDOWN
        self.assertEqual(down_call.args[2], VK_CODES["space"])

    def test_resolve_vk(self) -> None:
        self.assertEqual(_resolve_vk("enter"), 0x0D)
        self.assertEqual(_resolve_vk("A"), ord("A"))
        self.assertEqual(_resolve_vk("0x20"), 0x20)
        self.assertIsNone(_resolve_vk(""))
        self.assertIsNone(_resolve_vk("not-a-key"))


class WriteToolRegistrationTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data = self._tmp.name
        self._old = os.environ.get("PERSONAI_DATA_DIR")
        os.environ["PERSONAI_DATA_DIR"] = self.data
        reset_default_registry_for_tests()

    def tearDown(self) -> None:
        if self._old is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old
        reset_default_registry_for_tests()
        self._tmp.cleanup()

    def test_default_excludes_write_tools(self) -> None:
        reg = get_default_registry()
        self.assertIsNone(reg.get("click_game_window"))
        self.assertIsNone(reg.get("send_game_key"))
        # 只读工具始终在
        self.assertIsNotNone(reg.get("detect_game_state"))

    def test_enabled_registers_write_tools(self) -> None:
        atomic_write_json(
            os.path.join(self.data, "app-config.json"),
            {"tools": {"uiAutomation": {"enabled": True}}},
        )
        from personai.automation.tools import maybe_register_uiautomation_tools

        reg = ToolRegistry()
        maybe_register_uiautomation_tools(reg)
        self.assertIsNotNone(reg.get("click_game_window"))
        self.assertIsNotNone(reg.get("send_game_key"))
        spec = reg.get("click_game_window")
        self.assertTrue(spec.requires_confirmation)
        self.assertEqual(spec.risk, "high")

    def test_click_tool_requires_title(self) -> None:
        atomic_write_json(
            os.path.join(self.data, "app-config.json"),
            {"tools": {"uiAutomation": {"enabled": True}}},
        )
        from personai.automation.tools import tool_click_game_window

        result = tool_click_game_window({"x": 10, "y": 10})
        self.assertFalse(result.ok)
        self.assertIn("window_title", result.error)


if __name__ == "__main__":
    unittest.main()

"""set_capability 元工具 + 语音确认逻辑的单测。

全部不碰真实 .personai/app-config.json：self_config 的读写是薄封装，
测试里直接替换。重点验证两类安全面：
  1. 白名单 —— 只能开关 webAccess/uiAutomation；selfEdit、未知能力、非布尔全拒；
  2. 语音确认判定 —— 否定优先、反问不当同意、听不清默认不放行。
"""
from __future__ import annotations

import unittest

import personai.tools.registry as registry_mod
from personai.tools import self_config, voice_confirm
from personai.tools.policy import (
    SELF_CONFIG_ALLOWED_CAPABILITIES,
    load_selfconfig_config,
)
from personai.tools.registry import ToolRegistry


class ParseConfirmReplyTest(unittest.TestCase):
    """语音确认判定：安全默认是「没听懂就不放行」。"""

    def test_affirmative(self) -> None:
        for text in ("可以", "好的", "行", "嗯", "对", "没问题", "同意", "yes", "可以开"):
            self.assertIs(voice_confirm.parse_confirm_reply(text), True, text)

    def test_negative_first(self) -> None:
        # 否定优先 —— 这些含「可以/开」等肯定子串，也必须判成拒绝
        for text in ("不用", "不要", "不行", "不可以", "不用开", "别开", "算了", "拒绝", "no", "以后再说"):
            self.assertIs(voice_confirm.parse_confirm_reply(text), False, text)

    def test_question_is_unknown_not_approve(self) -> None:
        # 反问/追问绝不能当同意
        for text in ("嗯？什么", "嗯?", "什么", "为什么", "确定吗", "啥意思"):
            self.assertIsNone(voice_confirm.parse_confirm_reply(text), text)

    def test_unrelated_is_unknown(self) -> None:
        for text in ("今天天气不错", "哈哈哈", ""):
            self.assertIsNone(voice_confirm.parse_confirm_reply(text), text)

    def test_approval_from_reply(self) -> None:
        approve = voice_confirm.approval_from_reply("可以")
        reject = voice_confirm.approval_from_reply("不用")
        self.assertEqual(approve["decision"], "approve")
        self.assertEqual(reject["decision"], "reject")
        self.assertIsNone(voice_confirm.approval_from_reply("嗯？什么"))

    def test_rejected_helper(self) -> None:
        self.assertEqual(voice_confirm.rejected("超时")["decision"], "reject")


class BuildConfirmQuestionTest(unittest.TestCase):
    def test_set_capability_open(self) -> None:
        question = voice_confirm.build_confirm_question(
            {
                "action": {
                    "name": "set_capability",
                    "arguments": {"capability": "webAccess", "enabled": True},
                }
            }
        )
        self.assertIn("开启", question)
        self.assertIn("联网", question)

    def test_set_capability_close(self) -> None:
        question = voice_confirm.build_confirm_question(
            {
                "action": {
                    "name": "set_capability",
                    "arguments": {"capability": "uiAutomation", "enabled": False},
                }
            }
        )
        self.assertIn("关闭", question)

    def test_unknown_tool_falls_back(self) -> None:
        question = voice_confirm.build_confirm_question(
            {"name": "other_tool", "message": "执行 xyz"}
        )
        self.assertIn("other_tool", question)


class _Patched:
    """临时替换 self_config 的配置读写与 registry 失效，测试后还原。"""

    def __init__(self, cfg: dict) -> None:
        self.cfg = cfg
        self.written: list[dict] = []
        self.invalidated = 0

    def __enter__(self) -> "_Patched":
        self._orig_read = self_config._read_app_config
        self._orig_write = self_config._write_app_config
        self._orig_load = self_config.load_selfconfig_config
        self._orig_invalidate = registry_mod.invalidate_default_registry
        self_config._read_app_config = lambda: self.cfg
        self_config._write_app_config = self.written.append
        self_config.load_selfconfig_config = lambda c=None: load_selfconfig_config(
            self.cfg
        )

        def _fake_invalidate() -> None:
            self.invalidated += 1

        registry_mod.invalidate_default_registry = _fake_invalidate
        return self

    def __exit__(self, *exc: object) -> None:
        self_config._read_app_config = self._orig_read
        self_config._write_app_config = self._orig_write
        self_config.load_selfconfig_config = self._orig_load
        registry_mod.invalidate_default_registry = self._orig_invalidate


def _cfg(selfconfig_enabled: bool = True, web_enabled: bool = False) -> dict:
    return {
        "tools": {
            "selfConfig": {"enabled": selfconfig_enabled},
            "webAccess": {"enabled": web_enabled},
        }
    }


class SetCapabilityTest(unittest.TestCase):
    def test_selfconfig_disabled_rejected(self) -> None:
        with _Patched(_cfg(selfconfig_enabled=False)) as env:
            result = self_config.tool_set_capability(
                {"capability": "webAccess", "enabled": True}
            )
        self.assertFalse(result.ok)
        self.assertEqual(env.written, [])

    def test_whitelist_blocks_selfedit(self) -> None:
        with _Patched(_cfg()) as env:
            result = self_config.tool_set_capability(
                {"capability": "selfEdit", "enabled": True}
            )
        self.assertFalse(result.ok)
        self.assertIn("selfEdit", result.error)
        self.assertEqual(env.written, [])

    def test_whitelist_blocks_selfconfig_itself(self) -> None:
        with _Patched(_cfg()) as env:
            result = self_config.tool_set_capability(
                {"capability": "selfConfig", "enabled": False}
            )
        self.assertFalse(result.ok)
        self.assertEqual(env.written, [])

    def test_non_boolean_rejected(self) -> None:
        with _Patched(_cfg()) as env:
            result = self_config.tool_set_capability(
                {"capability": "webAccess", "enabled": "随便"}
            )
        self.assertFalse(result.ok)
        self.assertEqual(env.written, [])

    def test_enable_web_writes_and_invalidates(self) -> None:
        with _Patched(_cfg(web_enabled=False)) as env:
            result = self_config.tool_set_capability(
                {"capability": "webAccess", "enabled": True}
            )
        self.assertTrue(result.ok, result.error)
        self.assertEqual(len(env.written), 1)
        self.assertTrue(env.written[0]["tools"]["webAccess"]["enabled"])
        self.assertEqual(env.invalidated, 1)
        self.assertIn("联网", result.content)

    def test_disable_uiautomation(self) -> None:
        cfg = _cfg()
        cfg["tools"]["uiAutomation"] = {"enabled": True}
        with _Patched(cfg) as env:
            result = self_config.tool_set_capability(
                {"capability": "uiAutomation", "enabled": False}
            )
        self.assertTrue(result.ok, result.error)
        self.assertFalse(env.written[0]["tools"]["uiAutomation"]["enabled"])

    def test_noop_when_already_in_state(self) -> None:
        with _Patched(_cfg(web_enabled=True)) as env:
            result = self_config.tool_set_capability(
                {"capability": "webAccess", "enabled": True}
            )
        self.assertTrue(result.ok)
        self.assertIn("本来就是", result.content)

    def test_string_boolean_accepted(self) -> None:
        # 模型偶尔把 true 发成字符串，明确值应当接受
        with _Patched(_cfg(web_enabled=False)) as env:
            result = self_config.tool_set_capability(
                {"capability": "webAccess", "enabled": "true"}
            )
        self.assertTrue(result.ok, result.error)
        self.assertTrue(env.written[0]["tools"]["webAccess"]["enabled"])

    def test_whitelist_constant(self) -> None:
        self.assertEqual(
            set(SELF_CONFIG_ALLOWED_CAPABILITIES), {"webAccess", "uiAutomation"}
        )


class ApprovalMemoryTest(unittest.TestCase):
    """授权记忆与免打扰快速通道：同一能力只问一次。"""

    @staticmethod
    def _interaction(capability: str, enabled) -> dict:
        return {
            "action": {
                "name": "set_capability",
                "arguments": {"capability": capability, "enabled": enabled},
            }
        }

    def test_disable_request_auto_approved(self) -> None:
        with _Patched(_cfg(web_enabled=True)):
            fast = self_config.precheck_capability_confirmation(
                self._interaction("webAccess", False)
            )
        self.assertIsNotNone(fast)
        self.assertEqual(fast["decision"], "approve")

    def test_already_enabled_auto_approved(self) -> None:
        with _Patched(_cfg(web_enabled=True)):
            fast = self_config.precheck_capability_confirmation(
                self._interaction("webAccess", True)
            )
        self.assertIsNotNone(fast)
        self.assertEqual(fast["decision"], "approve")

    def test_fresh_enable_still_asks(self) -> None:
        with _Patched(_cfg(web_enabled=False)):
            fast = self_config.precheck_capability_confirmation(
                self._interaction("webAccess", True)
            )
        self.assertIsNone(fast)

    def test_previous_approval_skips_asking(self) -> None:
        cfg = _cfg(web_enabled=False)
        with _Patched(cfg) as env:
            self_config.remember_capability_approval("webAccess")
            self.assertTrue(self_config.is_capability_approved("webAccess"))
            fast = self_config.precheck_capability_confirmation(
                self._interaction("webAccess", True)
            )
        self.assertEqual(len(env.written), 1)
        self.assertIn(
            "webAccess",
            env.written[0]["tools"]["selfConfig"]["approvedCapabilities"],
        )
        self.assertIsNotNone(fast)
        self.assertEqual(fast["decision"], "approve")

    def test_remember_rejects_non_whitelist(self) -> None:
        with _Patched(_cfg()) as env:
            self_config.remember_capability_approval("selfEdit")
        self.assertEqual(env.written, [])

    def test_other_tool_interaction_ignored(self) -> None:
        with _Patched(_cfg()):
            fast = self_config.precheck_capability_confirmation(
                {"action": {"name": "click_game_window", "arguments": {}}}
            )
        self.assertIsNone(fast)

    def test_remember_if_capability_only_on_enable(self) -> None:
        with _Patched(_cfg()) as env:
            self_config.remember_approval_if_capability(
                self._interaction("uiAutomation", False)
            )
            self.assertEqual(env.written, [])
            self_config.remember_approval_if_capability(
                self._interaction("uiAutomation", True)
            )
            self.assertEqual(len(env.written), 1)


class RegisterTest(unittest.TestCase):
    def _build(self, enabled: bool) -> ToolRegistry:
        reg = ToolRegistry()
        orig = self_config.load_selfconfig_config
        self_config.load_selfconfig_config = lambda c=None: load_selfconfig_config(
            _cfg(selfconfig_enabled=enabled)
        )
        try:
            self_config.maybe_register_self_config_tool(reg)
        finally:
            self_config.load_selfconfig_config = orig
        return reg

    def test_not_registered_when_disabled(self) -> None:
        self.assertIsNone(self._build(False).get("set_capability"))

    def test_registered_when_enabled(self) -> None:
        spec = self._build(True).get("set_capability")
        self.assertIsNotNone(spec)
        assert spec is not None
        self.assertTrue(spec.requires_confirmation)
        self.assertEqual(spec.risk, "high")


if __name__ == "__main__":
    unittest.main()

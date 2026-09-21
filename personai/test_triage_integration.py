"""分诊层单测：在真实对话 runtime 调用链上验证降级、工具表、提示注入。

完整路径: chat_api._run_with_tools → triage → narrowed → hint_text → tool loop。
"""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from personai import triage
from personai.runtimes.chat_api import ChatApiRuntimeHandle


class TriageIntegrationTest(unittest.TestCase):
    def test_triage_disabled_uses_full_registry(self) -> None:
        """decision.enabled=false 或决策层加载失败时，走原表不收窄。"""
        request = SimpleNamespace(
            mode="default",
            timeout=30,
            max_tokens=None,
            task_contract=None,
            approved_plan=None,
            messages=[{"role": "user", "content": "今天天气"}],
            provider_session_id=None,
            session_id="test",
            turn_id="t1",
        )
        runtime = ChatApiRuntimeHandle(
            request=request,
            events=SimpleNamespace(
                on_interaction=MagicMock(),
                on_tool_evidence=None,
            ),
            stream_fn=MagicMock(),
            resolve_by_id=lambda _: None,
            resolve_default=lambda _: {},
        )
        with (
            patch("personai.triage.triage_message", return_value=None),
            patch("personai.tools.registry.get_default_registry") as mock_reg,
            patch("personai.tools.loop.run_tool_loop_with_fallback", return_value="done") as mock_loop,
        ):
            mock_reg.return_value = SimpleNamespace(
                openai_tools=lambda: [],
                list_specs=lambda: [],
            )
            runtime._run_with_tools(None, lambda _: None)
            # 传给 loop 的 registry 应该就是 get_default_registry 返回的原表
            called_registry = mock_loop.call_args[1]["registry"]
            self.assertIs(called_registry, mock_reg.return_value)

    def test_triage_enabled_narrows_registry_and_injects_hint(self) -> None:
        """decision 返回了分诊结果，工具表被收窄、提示被注入到 system。"""
        request = SimpleNamespace(
            mode="default",
            timeout=30,
            max_tokens=None,
            task_contract=None,
            approved_plan=None,
            messages=[
                {"role": "system", "content": "你是桌宠"},
                {"role": "user", "content": "今天天气"},
            ],
            provider_session_id=None,
            session_id="test",
            turn_id="t1",
        )
        runtime = ChatApiRuntimeHandle(
            request=request,
            events=SimpleNamespace(
                on_interaction=MagicMock(),
                on_tool_evidence=None,
            ),
            stream_fn=MagicMock(),
            resolve_by_id=lambda _: None,
            resolve_default=lambda _: {},
        )
        tr = triage.Triage(
            probabilities={"web": 0.9},
            drop=frozenset({"screen", "workspace"}),
            hint=frozenset({"web"}),
        )
        with (
            patch("personai.triage.triage_message", return_value=tr),
            patch("personai.tools.registry.get_default_registry") as mock_reg,
            patch("personai.tools.loop.run_tool_loop_with_fallback", return_value="done") as mock_loop,
        ):
            from personai.tools.registry import ToolRegistry
            from personai.tools.types import ToolSpec

            full_reg = ToolRegistry()
            full_reg.register(ToolSpec(name="web_search", description="", parameters={}, handler=lambda _: ""))
            full_reg.register(ToolSpec(name="get_screen_summary", description="", parameters={}, handler=lambda _: ""))
            full_reg.register(ToolSpec(name="list_files", description="", parameters={}, handler=lambda _: ""))
            mock_reg.return_value = full_reg

            runtime._run_with_tools(None, lambda _: None)

            # 传给 loop 的 registry 应该是收窄后的，少了 screen 和 workspace 组的工具
            called_registry = mock_loop.call_args[1]["registry"]
            called_names = {s.name for s in called_registry.list_specs()}
            self.assertIn("web_search", called_names)
            self.assertNotIn("get_screen_summary", called_names)
            self.assertNotIn("list_files", called_names)

            # 传给 loop 的 messages 应该在 system 末尾加了提示
            called_messages = mock_loop.call_args[0][0]
            system_content = called_messages[0]["content"]
            self.assertIn("你是桌宠", system_content)
            self.assertIn("联网", system_content)


if __name__ == "__main__":
    unittest.main()

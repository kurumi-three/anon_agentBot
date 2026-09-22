"""桌宠聊天面板(chat_panel)接入消息分诊后的行为：收窄工具表、注入提示、可降级。

与 test_chat_panel_tools 同一套离屏 worker 驱动法：不建窗口,直接调 _run_stream。
"""
from __future__ import annotations

import os
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("PERSONAI_DECISION_ENABLED", "0")

from personai import chat_panel, triage  # noqa: E402
from personai.tools.policy import ToolsConfig
from personai.tools.registry import ToolRegistry
from personai.tools.types import ChatCompletionResult, ToolCall, ToolSpec


class ChatPanelTriageTest(unittest.TestCase):
    def _run(self, triage_result):
        seen: dict = {}
        registry = ToolRegistry()
        registry.register(ToolSpec(name="web_search", description="t", parameters={},
                                   handler=lambda _: "source result"))
        registry.register(ToolSpec(name="get_screen_summary", description="t", parameters={},
                                   handler=lambda _: "screen"))
        panel = SimpleNamespace(
            _mode="default",
            _messages=[{"role": "user", "content": "今天天气怎么样"}],
            _emotion_enabled=False,
            _signals=SimpleNamespace(
                delta=SimpleNamespace(emit=lambda _t: None),
                done=SimpleNamespace(emit=lambda text, stopped: seen.setdefault("done", text)),
                failed=SimpleNamespace(emit=lambda msg: seen.setdefault("failed", msg)),
            ),
        )

        def complete(messages, **kwargs):
            seen["tools"] = sorted(t["function"]["name"] for t in (kwargs.get("tools") or []))
            seen["system"] = messages[0]["content"]
            return ChatCompletionResult(tool_calls=[ToolCall("c1", "web_search")])

        def stream(messages, **kwargs):
            text = "查到了。"
            if kwargs.get("on_delta"):
                kwargs["on_delta"](text)
            return text

        with (
            patch.object(chat_panel, "build_system_prompt", return_value="Pet persona"),
            patch.object(chat_panel, "_tail_history", side_effect=lambda messages: messages),
            patch.object(chat_panel, "stream_chat", side_effect=stream),
            patch("personai.provider_client.complete_chat_result", side_effect=complete),
            patch("personai.provider_client.resolve_model_config", return_value=object()),
            patch("personai.tools.registry.get_default_registry", return_value=registry),
            patch("personai.tools.policy.load_tools_config", return_value=ToolsConfig(max_rounds=1)),
            patch("personai.triage.triage_message", return_value=triage_result) as tm,
        ):
            chat_panel.ChatPanel._run_stream(panel, threading.Event())
            seen["triage_call"] = tm.call_args
        return seen

    def test_triage_narrows_tools_and_appends_hint(self) -> None:
        result = triage.Triage(
            probabilities={"web": 0.9, "screen": 0.1, "workspace": 0.1},
            drop=frozenset({"screen", "workspace"}),
            hint=frozenset({"web"}),
        )
        seen = self._run(result)
        self.assertEqual(seen["tools"], ["web_search"])
        self.assertTrue(seen["system"].startswith("Pet persona"))
        self.assertIn("本轮判断", seen["system"])
        self.assertIn("联网", seen["system"])
        self.assertEqual(seen.get("done"), "查到了。")
        self.assertNotIn("failed", seen)
        args, kwargs = seen["triage_call"]
        self.assertEqual(args[0], "今天天气怎么样")
        self.assertEqual(kwargs["history"][-1]["content"], "今天天气怎么样")

    def test_no_triage_keeps_full_registry_and_plain_system(self) -> None:
        seen = self._run(None)
        self.assertEqual(seen["tools"], ["get_screen_summary", "web_search"])
        # 工具引导仍由 run_tool_loop_with_fallback 追加,但没有分诊那句「本轮判断」
        self.assertTrue(seen["system"].startswith("Pet persona"))
        self.assertNotIn("本轮判断", seen["system"])
        self.assertEqual(seen.get("done"), "查到了。")


if __name__ == "__main__":
    unittest.main()

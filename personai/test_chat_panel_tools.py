"""Exercise the ordinary chat worker without constructing windows/listeners."""
from __future__ import annotations

import os
os.environ.setdefault("PERSONAI_DECISION_ENABLED", "0")  # 测试不加载本地决策模型
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from personai import chat_panel  # noqa: E402
from personai.tools.policy import ToolsConfig
from personai.tools.registry import ToolRegistry
from personai.tools.types import ChatCompletionResult, ToolCall, ToolSpec


class ChatPanelToolsTest(unittest.TestCase):
    def run_worker(self, *, fallback: bool, invalid: bool):
        requests, streams, executed, deltas, answers, errors = [], [], [], [], [], []
        registry = ToolRegistry()
        registry.register(ToolSpec(name="web_search", description="test", parameters={},
                                  handler=lambda _: executed.append(True) or "source result"))
        panel = SimpleNamespace(
            _mode="default", _messages=[{"role": "user", "content": "联网查资料"}],
            _emotion_enabled=False,
            _signals=SimpleNamespace(
                delta=SimpleNamespace(emit=deltas.append),
                done=SimpleNamespace(emit=lambda text, stopped: answers.append((text, stopped))),
                failed=SimpleNamespace(emit=errors.append),
            ),
        )
        config = object()

        def complete(messages, **kwargs):
            requests.append(messages)
            if fallback and len(requests) == 2:
                raise TimeoutError("simulated timeout")
            return ChatCompletionResult(tool_calls=[ToolCall("c1", "web_search")])

        def stream(messages, **kwargs):
            self.assertIs(kwargs["config"], config)
            self.assertIn("source result", str(messages))
            streams.append(messages)
            raw = "<｜｜DSML｜｜tool_calls>" if invalid else "已查到资料，仍需核实。"
            for char in raw:
                if kwargs.get("on_delta"):
                    kwargs["on_delta"](char)
                self.assertEqual(deltas, [])
            return raw

        with (
            patch.object(chat_panel, "build_system_prompt", return_value="Pet persona"),
            patch.object(chat_panel, "_tail_history", side_effect=lambda messages: messages),
            patch.object(chat_panel, "stream_chat", side_effect=stream),
            patch("personai.provider_client.complete_chat_result", side_effect=complete),
            patch("personai.provider_client.resolve_model_config", return_value=config),
            patch("personai.tools.registry.get_default_registry", return_value=registry),
            patch("personai.tools.policy.load_tools_config",
                  return_value=ToolsConfig(max_rounds=2 if fallback else 1)),
        ):
            chat_panel.ChatPanel._run_stream(panel, threading.Event())
        self.assertEqual(executed, [True])
        self.assertEqual(len(requests), 2 if fallback else 1)
        self.assertEqual(len(streams), 1)
        if invalid:
            self.assertEqual(deltas, [])
            self.assertEqual(answers, [])
            self.assertEqual(len(errors), 1)
            self.assertIn("未生成有效答复", errors[0])
        else:
            self.assertEqual(deltas, ["已查到资料，仍需核实。"])
            self.assertEqual(answers, [(deltas[0], False)])
            self.assertEqual(errors, [])

    def test_budget_finalization_is_guarded(self):
        self.run_worker(fallback=False, invalid=True)

    def test_exception_fallback_is_guarded(self):
        self.run_worker(fallback=True, invalid=True)

    def test_valid_summary_is_published_once(self):
        self.run_worker(fallback=False, invalid=False)

    def test_valid_fallback_is_published_once(self):
        self.run_worker(fallback=True, invalid=False)


if __name__ == "__main__":
    unittest.main()

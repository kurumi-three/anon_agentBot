"""Harness uses the complete registry without invoking the reserved local model."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch


from personai.agent.runtime import RuntimeEvents
from personai.agent.runtimes.chat_api import ChatApiRuntimeHandle
from personai.tools.policy import ToolsConfig
from personai.tools.registry import ToolRegistry
from personai.tools.types import ChatCompletionResult, ToolCall, ToolSpec


class ToolModelRoutingTest(unittest.TestCase):
    def setUp(self):
        self.registry = ToolRegistry()
        self.executed, self.requests = [], []
        for name in ("sheet_compare", "web_search"):
            self.registry.register(ToolSpec(name, "能力：" + name, {},
                lambda _, name=name: self.executed.append(name) or "result"))
        self.request = SimpleNamespace(mode="default", timeout=2, max_tokens=None,
            messages=[{"role": "system", "content": "Pet persona"}, {"role": "user", "content": "比较表格"}],
            provider_session_id=None, session_id="s1", turn_id="t1")
        self.runtime = ChatApiRuntimeHandle(self.request, RuntimeEvents(),
            stream_fn=lambda *_a, **_k: "done", resolve_by_id=lambda _: None,
            resolve_default=lambda _: None, complete_fn=self.complete)

    def complete(self, messages, **kwargs):
        self.requests.append((list(messages), kwargs))
        if len(self.requests) == 1:
            return ChatCompletionResult(tool_calls=[ToolCall("c1", "sheet_compare")])
        return ChatCompletionResult(content="done")

    def run_loop(self):
        with patch("personai.decision.is_enabled", return_value=True), \
             patch("personai.decision.decide", side_effect=AssertionError("unexpected local inference")) as advice, \
             patch("personai.tools.registry.get_default_registry", return_value=self.registry), \
             patch("personai.tools.policy.load_tools_config", return_value=ToolsConfig(max_rounds=2)):
            result = self.runtime._run_with_tools(None, lambda _: None)
        self.assertEqual(result, "done")
        self.assertEqual(self.executed, ["sheet_compare"])
        self.assertEqual({x["function"]["name"] for x in self.requests[0][1]["tools"]},
                         {"sheet_compare", "web_search"})
        advice.assert_not_called()
        self.assertNotIn("[PersonAI 本轮能力建议]", str(self.runtime._messages))

    def test_registered_tool_executes_without_local_model(self):
        self.run_loop()
        self.assertNotIn("[PersonAI 本轮能力建议]", str(self.requests))

    def test_new_user_requirement_prevents_stale_tool_execution(self):
        pending = []
        original = self.runtime._complete_fn
        def complete(messages, **kwargs):
            if not self.requests:
                pending.append({"role": "user", "content": "先别处理，说明即可"})
            else:
                self.assertNotIn("[PersonAI 本轮能力建议]", str(messages))
            return original(messages, **kwargs)
        def checkpoint():
            result = list(pending)
            pending.clear()
            return result
        self.runtime._complete_fn = complete
        self.runtime._checkpoint = checkpoint
        self.runtime._controls = object()
        with patch("personai.decision.decide", side_effect=AssertionError("unexpected local inference")), \
             patch("personai.tools.registry.get_default_registry", return_value=self.registry):
            self.assertEqual(self.runtime._run_with_tools(None, lambda _: None), "done")
        self.assertEqual(self.executed, [])
        self.assertEqual(len(self.requests), 2)


if __name__ == "__main__":
    unittest.main()

"""Exercise ordinary chat through the same capability-advice tool loop."""
from __future__ import annotations

import os
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("PERSONAI_DECISION_ENABLED", "0")

from personai import chat_panel, triage
from personai.tools.policy import ToolsConfig
from personai.tools.registry import ToolRegistry
from personai.tools.types import ChatCompletionResult, ToolCall, ToolSpec


class ChatPanelTriageTest(unittest.TestCase):
    def run_worker(self, result):
        seen = {}
        registry = ToolRegistry()
        registry.register(ToolSpec("plg_sheet_compare", "比较电子表格", {}, lambda _: "compared"))
        registry.register(ToolSpec("web_search", "搜索网页", {}, lambda _: "searched"))
        panel = SimpleNamespace(_mode="default", _messages=[{"role": "user", "content": "比较表格"}],
            _emotion_enabled=False, _signals=SimpleNamespace(
                delta=SimpleNamespace(emit=lambda _: None),
                done=SimpleNamespace(emit=lambda text, stopped: seen.setdefault("done", text)),
                failed=SimpleNamespace(emit=lambda msg: seen.setdefault("failed", msg))))
        def complete(messages, **kwargs):
            seen["tools"] = {t["function"]["name"] for t in kwargs["tools"]}
            seen["messages"] = list(messages)
            return ChatCompletionResult(tool_calls=[ToolCall("c1", "plg_sheet_compare")])
        def stream(messages, **kwargs):
            seen["final"] = list(messages)
            return "比较好了"
        with patch.object(chat_panel, "build_system_prompt", return_value="Pet persona"), \
             patch.object(chat_panel, "_tail_history", side_effect=lambda m: m), \
             patch.object(chat_panel, "stream_chat", side_effect=stream), \
             patch("personai.provider_client.complete_chat_result", side_effect=complete), \
             patch("personai.provider_client.resolve_model_config", return_value=object()), \
             patch("personai.tools.registry.get_default_registry", return_value=registry), \
             patch("personai.tools.policy.load_tools_config", return_value=ToolsConfig(max_rounds=1)), \
             patch("personai.triage.triage_message", return_value=result) as advice:
            chat_panel.ChatPanel._run_stream(panel, threading.Event())
        self.assertEqual(seen["tools"], {"web_search", "plg_sheet_compare"})
        self.assertTrue(seen["messages"][0]["content"].startswith("Pet persona"))
        self.assertEqual(seen.get("done"), "比较好了")
        self.assertNotIn("failed", seen)
        self.assertNotIn(triage.HINT_MARKER, str(seen["final"]))
        self.assertIs(advice.call_args.kwargs["registry"], registry)
        self.assertEqual(panel._messages, [{"role": "user", "content": "比较表格"}])
        return seen

    def test_advice_does_not_remove_a_low_scoring_plugin(self):
        seen = self.run_worker(triage.Triage(
            probabilities={"plg_sheet_compare": 0.01, "web_search": 0.8},
            recommended=("web_search",)))
        self.assertIn(triage.HINT_MARKER, str(seen["messages"]))

    def test_no_advice_still_supports_new_plugins(self):
        seen = self.run_worker(None)
        self.assertNotIn(triage.HINT_MARKER, str(seen["messages"]))


if __name__ == "__main__":
    unittest.main()

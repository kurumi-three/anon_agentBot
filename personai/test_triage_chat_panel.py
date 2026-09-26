"""Exercise ordinary chat through the same capability-advice tool loop."""
from __future__ import annotations

import os
import threading
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("PERSONAI_DECISION_ENABLED", "0")

from personai import chat_panel, triage
from personai.agent_host import AgentHost
from personai.agent_runtime import RuntimeAdapterRegistry
from personai.conversation import ConversationService
from personai.desktop_chat import DesktopConversation
from personai.runtimes.chat_api import ChatApiRuntimeAdapter
from personai.tools.policy import ToolsConfig
from personai.tools.registry import ToolRegistry
from personai.tools.types import ChatCompletionResult, ToolCall, ToolSpec


class ChatPanelTriageTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, {'PERSONAI_DATA_DIR': temp.name})
        env.start()
        self.addCleanup(env.stop)

    def run_worker(self, result):
        seen = {}
        registry = ToolRegistry()
        registry.register(ToolSpec("plg_sheet_compare", "比较电子表格", {}, lambda _: "compared"))
        registry.register(ToolSpec("web_search", "搜索网页", {}, lambda _: "searched"))
        panel = SimpleNamespace(_mode="default", _messages=[{"role": "user", "content": "比较表格"}],
            _emotion_enabled=False, _last_input_via_voice=False, _signals=SimpleNamespace(
                delta=SimpleNamespace(emit=lambda _: None),
                done=SimpleNamespace(emit=lambda text, stopped: seen.setdefault("done", text)),
                failed=SimpleNamespace(emit=lambda msg: seen.setdefault("failed", msg)),
                confirm=SimpleNamespace(emit=lambda *_: None),
                reset=SimpleNamespace(emit=lambda: None)))
        def complete(messages, **kwargs):
            seen["tools"] = {t["function"]["name"] for t in kwargs["tools"]}
            seen["messages"] = list(messages)
            return ChatCompletionResult(tool_calls=[ToolCall("c1", "plg_sheet_compare")])
        def stream(messages, **kwargs):
            seen["final"] = list(messages)
            return "比较好了"
        runtimes = RuntimeAdapterRegistry()
        runtimes.register(ChatApiRuntimeAdapter(stream_fn=stream,
            resolve_default=lambda _: object(), complete_fn=complete))
        host = AgentHost(runtime_registry=runtimes)
        self.addCleanup(host.clear_runtime_bindings)
        panel._conversation = DesktopConversation(service=ConversationService(host=host))
        with patch("personai.conversation.build_conversation_prompt", return_value="Pet persona"), \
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

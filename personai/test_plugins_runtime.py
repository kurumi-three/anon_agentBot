from __future__ import annotations

import os
os.environ.setdefault("PERSONAI_DECISION_ENABLED", "0")  # 测试不加载本地决策模型
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from personai.agent import sessions as agent_sessions, tool_evidence
from personai.agent.host import AgentHost
from personai.agent.runtime import RuntimeEvents
from personai.assistant_identity import ASSISTANT_TARGET_ID
from personai.plugins.manager import PluginManager
from personai.agent.runtimes.chat_api import ChatApiRuntimeAdapter
from personai.tools.registry import ToolRegistry, reset_default_registry_for_tests
from personai.tools.types import ChatCompletionResult, ToolCall

EXAMPLE = Path(__file__).resolve().parent.parent / "examples/plugins/text-utils"


class PluginHostTest(unittest.TestCase):
    def test_real_plugin_awaits_confirmation_and_persists_evidence(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"PERSONAI_DATA_DIR": temp}):
            manager = PluginManager(Path(temp) / "plugins")
            host = AgentHost()
            handle = None
            try:
                row = manager.install(EXAMPLE)
                manager.enable(row["id"], trusted=True, python=sys.executable, expected_digest=row["digest"])
                registry = ToolRegistry()
                manager.register_tools(registry)
                name = registry.list_specs()[0].name
                requests, interactions = [], []
                waiting, finished = threading.Event(), threading.Event()

                def complete(messages, **kwargs):
                    requests.append(messages)
                    if len(requests) == 1:
                        return ChatCompletionResult(tool_calls=[ToolCall("stats", name, {"text": "你好 MCP"})])
                    self.assertTrue(any(m.get("role") == "tool" and "characters" in m["content"] for m in messages))
                    return ChatCompletionResult(content="已通过文本插件完成统计。")

                def interaction(value):
                    if value.get("type") == "confirmation" and value.get("status") == "waiting":
                        interactions.append(value)
                        waiting.set()

                host.register_runtime_adapter(ChatApiRuntimeAdapter(
                    complete_fn=complete, stream_fn=lambda *_a, **_k: self.fail("unneeded fallback"),
                    resolve_default=lambda _: SimpleNamespace(api_key="test-key"), tools_enabled=True,
                ), replace=True)
                with (
                    patch("personai.agent.host._default_host", host),
                    patch("personai.assistant_identity.build_task_prompt", return_value="Pet"),
                    patch("personai.tools.registry.get_default_registry", return_value=registry),
                ):
                    result = host.start_agent(
                        ASSISTANT_TARGET_ID, content="用插件统计文字", kind="task",
                        events=RuntimeEvents(on_interaction=interaction, on_finished=lambda _: finished.set()),
                    )
                    session_id = result["sessionId"]
                    self.assertTrue(waiting.wait(4))
                    self.assertFalse(manager._active, "Waiting for approval must not start a plugin.")
                    handle = host._runtime_binding(session_id).handle
                    self.assertTrue(handle.respond_interaction(interactions[0]["interactionId"], "approve")["ok"])
                    self.assertTrue(finished.wait(5))
                    self.assertTrue(handle.wait(2))
                self.assertEqual(agent_sessions.get_session(session_id)["status"], "completed")
                evidence = tool_evidence.page(session_id)
                self.assertEqual(evidence["total"], 1)
                self.assertEqual(evidence["items"][0]["status"], "completed")
                self.assertTrue(evidence["items"][0]["executed"])
                self.assertEqual(len(requests), 2)
                self.assertFalse(manager._active)
            finally:
                if handle:
                    handle.cancel()
                    handle.wait(2)
                manager.shutdown()
                host.clear_runtime_bindings()
                reset_default_registry_for_tests()


if __name__ == "__main__":
    unittest.main()

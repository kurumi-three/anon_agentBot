"""Missing data is handled generically, separately from permission approval."""
from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from personai import triage
from personai.plugins.manager import PluginManager
from personai.tools.loop import run_tool_loop_with_fallback
from personai.tools.registry import ToolRegistry
from personai.tools.types import ChatCompletionResult, ToolCall, ToolSpec


class RequiredArgumentsTest(unittest.TestCase):
    def setUp(self):
        self.registry = ToolRegistry()
        self.executed = []
        self.registry.register(ToolSpec("sheet_compare", "比较并保存表格", {
            "type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"],
        }, lambda args: self.executed.append(args) or "saved", requires_confirmation=True))

    def run_loop(self, args, *, approve=True, stopped=lambda: False):
        requests, confirmations, evidence = [], [], []
        def complete(messages, **kwargs):
            requests.append(list(messages))
            if len(requests) == 1:
                return ChatCompletionResult(tool_calls=[ToolCall("c1", "sheet_compare", args)])
            return ChatCompletionResult(content="请提供文件路径" if not args else "finished")
        with patch("personai.decision.is_enabled", return_value=False):
            result = run_tool_loop_with_fallback(
                [{"role": "user", "content": "比较表格"}], registry=self.registry,
                complete_fn=complete, stream_fn=None, plain_stream=lambda _: self.fail("unexpected fallback"),
                max_rounds=2, on_tool_evidence=evidence.append, should_stop=stopped,
                request_approval=lambda p: confirmations.append(p) or
                    {"decision": "approve" if approve else "reject"})
        return result, requests, confirmations, evidence

    def test_missing_fields_do_not_execute_or_request_approval(self):
        result, requests, confirmations, evidence = self.run_loop({})
        self.assertEqual(result, "请提供文件路径")
        self.assertEqual(self.executed, [])
        self.assertEqual(confirmations, [])
        body = json.loads(next(m["content"] for m in requests[-1] if m["role"] == "tool"))
        self.assertEqual(body["status"], "needs_input")
        self.assertEqual(body["missing"], ["path"])
        self.assertEqual(evidence[-1]["status"], "skipped")
        self.assertIs(evidence[-1]["executed"], False)

    def test_followup_with_parameters_still_needs_approval(self):
        self.run_loop({})
        self.run_loop({"path": "sheet.csv"}, approve=False)
        self.assertEqual(self.executed, [])
        _, _, confirmations, evidence = self.run_loop({"path": "sheet.csv"})
        self.assertEqual(self.executed, [{"path": "sheet.csv"}])
        self.assertEqual(len(confirmations), 1)
        self.assertEqual(evidence[-1]["status"], "completed")

    def test_direct_registry_cannot_bypass_missing_argument_check(self):
        result = self.registry.execute(ToolCall("c1", "sheet_compare", {}))
        self.assertFalse(result.ok)
        self.assertEqual(self.executed, [])

    def test_only_absent_keys_count_as_missing(self):
        for value in (None, False, 0, ""):
            self.assertIsNone(self.registry.validate_arguments(ToolCall("c1", "sheet_compare", {"path": value})))
        self.assertFalse(self.registry.execute(ToolCall("c1", "sheet_compare", [])).ok)

    def test_cancelled_request_does_not_infer_or_execute(self):
        result, requests, confirmations, evidence = self.run_loop({"path": "sheet.csv"}, stopped=lambda: True)
        self.assertEqual((result, requests, confirmations, evidence), ("", [], [], []))
        self.assertEqual(self.executed, [])

    def test_plugin_metadata_automatically_participates_without_permission_change(self):
        record = {"id": "calendar", "enabled": True, "generation": "g1", "manifest": {"name": "日历"},
                  "tools": [{"name": "schedule", "description": "创建日历事件",
                             "inputSchema": {"type": "object", "required": ["date"]}}]}
        manager = PluginManager()
        with patch.object(manager, "list_plugins", return_value=[record]):
            manager.register_tools(self.registry)
        spec = next(s for s in self.registry.list_specs() if s.name.startswith("plg_"))
        self.assertIn(spec.name, triage.build_questions(self.registry)["tool"]["criteria"])
        self.assertTrue(spec.requires_confirmation)
        self.assertEqual(spec.risk, "high")
        self.assertIsNotNone(self.registry.validate_arguments(ToolCall("c1", spec.name, {})))


if __name__ == "__main__":
    unittest.main()

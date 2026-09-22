"""消息分诊单测：问题集契约、降级行为、工具收窄逻辑。"""
from __future__ import annotations

import unittest

from personai import triage
from personai.tools.registry import ToolRegistry
from personai.tools.types import ToolSpec


class TriageTest(unittest.TestCase):
    def test_questions_contract(self) -> None:
        """问题集必须是三个 noul,名字对应三个工具组。"""
        self.assertEqual(set(triage.QUESTIONS), set(triage.TOOL_GROUPS))
        for group, q in triage.QUESTIONS.items():
            self.assertEqual(q["type"], "noul")
            self.assertIsInstance(q["instructions"], str)
            self.assertGreater(len(q["instructions"]), 5)

    def test_build_state_clips_and_abbreviates(self) -> None:
        state = triage.build_state(
            "今天" + "天" * 500,
            history=[
                {"role": "user", "content": "a" * 200},
                {"role": "assistant", "content": "b" * 200},
            ],
        )
        self.assertIn("用户这句话", state)
        self.assertLess(len(state["用户这句话"]), 410)
        self.assertIn("最近对话", state)
        self.assertEqual(len(state["最近对话"]), 2)
        self.assertNotIn("用户前台窗口", state)

    def test_build_state_drops_trailing_duplicate_of_current_message(self) -> None:
        """调用方通常把这句话也 append 进了 history,不能在「最近对话」里再出现一次。"""
        state = triage.build_state(
            "今天天气",
            history=[
                {"role": "user", "content": "你好"},
                {"role": "assistant", "content": "你好呀"},
                {"role": "user", "content": "今天天气"},
            ],
        )
        self.assertEqual(state["最近对话"], ["用户：你好", "桌宠：你好呀"])

    def test_from_answers_applies_thresholds(self) -> None:
        ans = {
            "web": {"noul": 0.95},
            "screen": {"noul": 0.10},
            "workspace": {"noul": 0.50},
        }
        tr = triage.from_answers(ans)
        self.assertEqual(tr.probabilities["web"], 0.95)
        self.assertIn("screen", tr.drop)
        self.assertNotIn("workspace", tr.drop)
        self.assertIn("web", tr.hint)
        self.assertNotIn("workspace", tr.hint)

    def test_dropped_tools_maps_groups_to_names(self) -> None:
        tr = triage.Triage(drop=frozenset({"web", "screen"}))
        dropped = tr.dropped_tools()
        self.assertIn("web_search", dropped)
        self.assertIn("web_fetch", dropped)
        self.assertIn("get_screen_summary", dropped)
        self.assertNotIn("list_files", dropped)

    def test_hint_text_renders_only_hinted_groups(self) -> None:
        tr = triage.Triage(hint=frozenset({"web"}))
        text = tr.hint_text()
        self.assertIn("联网", text)
        self.assertNotIn("屏幕", text)

    def test_narrow_registry_removes_dropped_only(self) -> None:
        registry = ToolRegistry()
        registry.register(ToolSpec(name="web_search", description="", parameters={}, handler=lambda _: ""))
        registry.register(ToolSpec(name="list_files", description="", parameters={}, handler=lambda _: ""))
        registry.register(ToolSpec(name="save_memory", description="", parameters={}, handler=lambda _: ""))
        tr = triage.Triage(drop=frozenset({"web"}))
        narrowed = triage.narrow_registry(registry, tr)
        names = {s.name for s in narrowed.list_specs()}
        self.assertNotIn("web_search", names)
        self.assertIn("list_files", names)
        self.assertIn("save_memory", names)

    def test_narrow_registry_returns_original_when_no_triage(self) -> None:
        registry = ToolRegistry()
        registry.register(ToolSpec(name="web_search", description="", parameters={}, handler=lambda _: ""))
        narrowed = triage.narrow_registry(registry, None)
        self.assertIs(narrowed, registry)

    def test_triage_message_returns_none_on_empty_or_no_decision(self) -> None:
        self.assertIsNone(triage.triage_message(""))
        self.assertIsNone(triage.triage_message("   "))


if __name__ == "__main__":
    unittest.main()

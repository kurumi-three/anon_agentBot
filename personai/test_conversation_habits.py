"""对话习惯（procedural memory）的存储、证据机制与注入测试。

重点覆盖「证据计数」——这是与 memory.py 事实记忆的核心区别：
明确反馈一次即生效，弱信号要两次，出现反例会被推翻。
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from personai.conversation_habits import (
    ACTIVATE_THRESHOLD,
    MAX_EVIDENCE,
    MAX_HABITS,
    MIN_SAMPLES_FOR_STATS,
    _parse_habits,
    build_habits_section,
    clear_all,
    delete_entry,
    habit_counts,
    is_enabled,
    learn_from_conversation,
    learn_from_feedback,
    list_entries,
    load_store,
    observe_turn,
    record_turn,
    reinforce,
    save_store,
    set_enabled,
)


class HabitsTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self._old_data_dir = os.environ.get("PERSONAI_DATA_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["PERSONAI_DATA_DIR"] = self._tmp.name
        self.data_dir = Path(self._tmp.name)
        self.store_path = self.data_dir / "memory" / "conversation-habits.json"

    def tearDown(self) -> None:
        if self._old_data_dir is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old_data_dir
        self._tmp.cleanup()

    def _reinforce(self, dimension: str, value: str, **kwargs) -> None:
        store = load_store()
        reinforce(store, dimension, value, **kwargs)
        save_store(store)


class LoadSaveTest(HabitsTestBase):
    def test_missing_file_returns_empty_structure(self) -> None:
        store = load_store()
        self.assertEqual(store["habits"], {})
        self.assertEqual(store["signals"]["msgCount"], 0)

    def test_corrupt_file_is_quarantined(self) -> None:
        # 习惯是攒出来的，坏文件留在原地会被静默清零；必须留现场
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        self.store_path.write_text("{ not json", encoding="utf-8")
        store = load_store()
        self.assertEqual(store["habits"], {})
        self.assertFalse(self.store_path.exists())
        self.assertTrue(list(self.store_path.parent.glob("*.corrupt-*")))

    def test_garbage_shape_falls_back_to_empty(self) -> None:
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        self.store_path.write_text('["unexpected"]', encoding="utf-8")
        self.assertEqual(load_store()["habits"], {})


class EvidenceTest(HabitsTestBase):
    """证据计数：这是习惯与事实的分界线。"""

    def test_explicit_feedback_activates_immediately(self) -> None:
        # 用户直接说出口的要求最可靠，一次就该生效
        self.assertEqual(learn_from_feedback("这个回复太长了，说重点"), 1)
        entries = list_entries()
        self.assertEqual(len(entries), 1)
        self.assertTrue(entries[0]["active"])
        self.assertIn("简短", entries[0]["detail"])

    def test_weak_signal_needs_two_hits(self) -> None:
        # 单次 LLM 推断不算习惯——防止一次巧合变成永久规则
        self._reinforce("tone", "用口语化的语气", source="llm")
        self.assertFalse(list_entries()[0]["active"])
        self.assertEqual(build_habits_section(), "")

        self._reinforce("tone", "用口语化的语气", source="llm")
        self.assertTrue(list_entries()[0]["active"])
        self.assertIn("口语化", build_habits_section())

    def test_opposite_signal_weakens_then_replaces(self) -> None:
        # 习惯会变：从「要详细」变成「要简短」必须能推翻
        learn_from_feedback("详细点，展开说说")
        self.assertIn("详细", list_entries()[0]["detail"])

        learn_from_feedback("太长了，说重点")
        entries = list_entries()
        self.assertEqual(len(entries), 1)
        self.assertIn("简短", entries[0]["detail"])

    def test_single_weak_counter_signal_does_not_flip(self) -> None:
        # 一次弱反例只削弱、不该直接翻盘
        learn_from_feedback("太长了，说重点")  # evidence=2
        self._reinforce("reply_length", "回复可以详细展开", source="llm")
        entries = list_entries()
        self.assertIn("简短", entries[0]["detail"], "一次弱反例不该翻盘")
        self.assertFalse(entries[0]["active"], "但应被削弱到失效")

    def test_evidence_is_capped(self) -> None:
        for _ in range(MAX_EVIDENCE + 3):
            self._reinforce("tone", "用口语化的语气", source="llm")
        detail = list_entries()[0]["detail"]
        self.assertIn(f"证据 {MAX_EVIDENCE}", detail)

    def test_capped_habit_can_still_be_overturned(self) -> None:
        # 封顶后仍要能改——否则老习惯永远推不翻
        for _ in range(MAX_EVIDENCE + 2):
            self._reinforce("reply_length", "回复要简短", source="llm")
        for _ in range(MAX_EVIDENCE):
            self._reinforce("reply_length", "回复可以详细展开", weight=2, source="user_feedback")
        self.assertIn("详细", list_entries()[0]["detail"])

    def test_unknown_dimension_is_rejected(self) -> None:
        store = load_store()
        self.assertFalse(reinforce(store, "not_a_dimension", "x"))
        self.assertFalse(reinforce(store, "tone", "   "))

    def test_evicts_least_supported_when_over_limit(self) -> None:
        store = load_store()
        # 造满：所有维度各一条，再多塞就得淘汰
        for i in range(MAX_HABITS + 4):
            store["habits"][f"dim_{i}"] = {
                "value": f"v{i}",
                "evidence": 1 if i == 0 else 5,
                "source": "llm",
                "active": True,
                "updatedAt": f"2026-01-{i + 1:02d}T00:00:00.000Z",
            }
        reinforce(store, "tone", "用口语化的语气")
        self.assertLessEqual(len(store["habits"]), MAX_HABITS)
        self.assertNotIn("dim_0", store["habits"], "证据最少的先被淘汰")


class FeedbackRuleTest(HabitsTestBase):
    def test_plain_question_learns_nothing(self) -> None:
        # 普通提问不该被当成风格要求
        self.assertEqual(learn_from_feedback("帮我看看这个报错是什么意思"), 0)
        self.assertEqual(list_entries(), [])

    def test_autonomy_feedback(self) -> None:
        learn_from_feedback("你别老问我了，直接做")
        self.assertTrue(any("少确认" in e["detail"] for e in list_entries()))

    def test_empty_message_is_noop(self) -> None:
        self.assertEqual(learn_from_feedback(""), 0)
        self.assertEqual(learn_from_feedback("   "), 0)


class SignalsTest(HabitsTestBase):
    def test_stats_wait_for_enough_samples(self) -> None:
        # 样本不够时只累积，不下结论
        for _ in range(MIN_SAMPLES_FOR_STATS - 1):
            record_turn("短句", via_voice=True)
        self.assertEqual(list_entries(), [])
        self.assertEqual(load_store()["signals"]["msgCount"], MIN_SAMPLES_FOR_STATS - 1)

    def test_short_messages_derive_brevity_habit(self) -> None:
        for _ in range(MIN_SAMPLES_FOR_STATS + 2):
            record_turn("短句", via_voice=False)
        self.assertTrue(any("简短" in e["detail"] for e in list_entries()))

    def test_voice_ratio_derives_spoken_style(self) -> None:
        for _ in range(MIN_SAMPLES_FOR_STATS + 5):
            record_turn("我想说的是这样一段比较长的内容用来避免触发简短判定", via_voice=True)
        self.assertTrue(
            any("语音" in e["detail"] for e in list_entries()),
            "语音占比高应推出口语化习惯",
        )

    def test_counts_report_turns(self) -> None:
        record_turn("你好啊", via_voice=False)
        self.assertEqual(habit_counts()["turns"], 1)


class LlmLayerTest(HabitsTestBase):
    def test_parse_habits_strips_code_fence(self) -> None:
        raw = '```json\n{"habits":[{"dimension":"tone","value":"轻松点"}]}\n```'
        self.assertEqual(_parse_habits(raw), [("tone", "轻松点")])

    def test_parse_habits_rejects_bad_payloads(self) -> None:
        self.assertEqual(_parse_habits("not json"), [])
        self.assertEqual(_parse_habits('{"habits":"nope"}'), [])
        self.assertEqual(_parse_habits('{"habits":[{"dimension":"bogus","value":"x"}]}'), [])

    @patch("personai.provider_client.complete_chat")
    def test_llm_failure_is_silent(self, complete) -> None:
        complete.side_effect = RuntimeError("provider down")
        self.assertEqual(learn_from_conversation("我们聊聊这个话题吧", "好的"), 0)

    @patch("personai.provider_client.complete_chat")
    def test_llm_result_is_recorded_as_weak(self, complete) -> None:
        complete.return_value = '{"habits":[{"dimension":"tone","value":"轻松点"}]}'
        self.assertEqual(learn_from_conversation("我们聊聊这个话题吧", "好的"), 1)
        self.assertFalse(list_entries()[0]["active"], "LLM 归纳是弱信号，单次不生效")

    @patch("personai.provider_client.complete_chat")
    def test_short_message_skips_llm(self, complete) -> None:
        self.assertEqual(learn_from_conversation("嗯", "好的"), 0)
        complete.assert_not_called()


class InjectionTest(HabitsTestBase):
    def test_empty_store_injects_nothing(self) -> None:
        self.assertEqual(build_habits_section(), "")

    def test_only_active_habits_are_injected(self) -> None:
        learn_from_feedback("太长了，说重点")            # active
        self._reinforce("tone", "用正式的语气", source="llm")  # 观察中
        section = build_habits_section()
        self.assertIn("简短", section)
        self.assertNotIn("正式", section, "观察期的习惯不该影响回复")

    def test_section_has_conflict_rule(self) -> None:
        learn_from_feedback("太长了，说重点")
        self.assertIn("以当前为准", build_habits_section())


class ToggleTest(HabitsTestBase):
    def test_enabled_by_default(self) -> None:
        self.assertTrue(is_enabled())

    def test_disabled_stops_learning_and_injection(self) -> None:
        learn_from_feedback("太长了，说重点")
        set_enabled(False)
        self.assertEqual(build_habits_section(), "", "关掉后不该再注入")

        observe_turn("详细点，展开说说", "好的")
        self.assertIn("简短", list_entries()[0]["detail"], "关掉后不该再学新习惯")

    def test_toggle_preserves_other_config_keys(self) -> None:
        config = self.data_dir / "app-config.json"
        config.write_text(json.dumps({"voiceEnabled": True}), encoding="utf-8")
        set_enabled(False)
        data = json.loads(config.read_text(encoding="utf-8"))
        self.assertTrue(data["voiceEnabled"])
        self.assertFalse(data["conversationHabitsEnabled"])


class ManagementTest(HabitsTestBase):
    def test_delete_entry(self) -> None:
        learn_from_feedback("太长了，说重点")
        key = list_entries()[0]["key"]
        self.assertTrue(delete_entry(key))
        self.assertEqual(list_entries(), [])
        self.assertFalse(delete_entry(key))

    def test_clear_all(self) -> None:
        learn_from_feedback("太长了，说重点")
        record_turn("你好", via_voice=False)
        clear_all()
        self.assertEqual(list_entries(), [])
        self.assertEqual(habit_counts()["turns"], 0)

    def test_counts_split_active_and_pending(self) -> None:
        learn_from_feedback("太长了，说重点")
        self._reinforce("tone", "用正式的语气", source="llm")
        counts = habit_counts()
        self.assertEqual(counts["active"], 1)
        self.assertEqual(counts["pending"], 1)
        self.assertEqual(counts["total"], 2)

    def test_pending_entry_shows_remaining_hits(self) -> None:
        self._reinforce("tone", "用正式的语气", source="llm")
        self.assertIn(
            f"还差 {ACTIVATE_THRESHOLD - 1} 次", list_entries()[0]["detail"]
        )


class ObserveTurnTest(HabitsTestBase):
    @patch("personai.provider_client.complete_chat")
    def test_observe_turn_runs_rule_layers_without_provider(self, complete) -> None:
        # provider 挂掉时规则层照常学习——这是分层的意义
        complete.side_effect = RuntimeError("provider down")
        observe_turn("你回复太长了，说重点", "好的", via_voice=True)
        self.assertTrue(any("简短" in e["detail"] for e in list_entries()))
        self.assertEqual(load_store()["signals"]["voiceCount"], 1)


if __name__ == "__main__":
    unittest.main()

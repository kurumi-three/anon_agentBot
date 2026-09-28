"""决策卡 store 的行为测试:解析/存取/检索/事件 + on_summary 沉淀联动。"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from personai import decision_cards, event_bus


_SUMMARY = (
    "结论:优先采用本地服务层统一接入。\n"
    "关键依据:三种路径中服务层对上层改动最小。\n"
    "风险/取舍:内嵌启动快但耦合高。\n"
    "下一步:先封装 provider 调用,再补契约测试。"
)


class DecisionCardsTest(unittest.TestCase):
    def setUp(self) -> None:
        self._old_data_dir = os.environ.get("PERSONAI_DATA_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["PERSONAI_DATA_DIR"] = self._tmp.name
        self._events: list = []
        self._unsubscribe = event_bus.subscribe(
            self._events.append, event_types={"knowledge.updated"}
        )

    def tearDown(self) -> None:
        self._unsubscribe()
        if self._old_data_dir is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old_data_dir
        self._tmp.cleanup()

    @property
    def store_path(self) -> Path:
        return Path(self._tmp.name) / "knowledge" / "decision-cards.json"

    def test_add_card_parses_four_sections(self) -> None:
        card = decision_cards.add_card_from_summary(
            "sess-1", "整理本地模型接入方案\n补充说明", _SUMMARY, ["通用帮手", "执行帮手"]
        )

        assert card is not None
        self.assertEqual(card["title"], "整理本地模型接入方案")
        self.assertEqual(card["conclusion"], "优先采用本地服务层统一接入。")
        self.assertEqual(card["evidence"], "三种路径中服务层对上层改动最小。")
        self.assertEqual(card["risks"], "内嵌启动快但耦合高。")
        self.assertEqual(card["next"], "先封装 provider 调用,再补契约测试。")
        self.assertEqual(card["participants"], ["通用帮手", "执行帮手"])
        self.assertTrue(self.store_path.is_file())

    def test_unstructured_summary_falls_back_to_conclusion(self) -> None:
        card = decision_cards.add_card_from_summary("sess-2", "自由格式", "就是一段没有小标题的话。")

        assert card is not None
        self.assertEqual(card["conclusion"], "就是一段没有小标题的话。")
        self.assertEqual(card["evidence"], "")

    def test_empty_summary_is_skipped(self) -> None:
        self.assertIsNone(decision_cards.add_card_from_summary("sess-3", "题目", "   "))
        self.assertEqual(decision_cards.list_cards(), [])

    def test_same_session_replaces_previous_card(self) -> None:
        decision_cards.add_card_from_summary("sess-4", "题目", "第一版结论。")
        decision_cards.add_card_from_summary("sess-4", "题目", "第二版结论。")

        cards = decision_cards.list_cards()
        self.assertEqual(len(cards), 1)
        self.assertIn("第二版", cards[0]["raw"])

    def test_find_relevant_ranks_matching_topic_first(self) -> None:
        decision_cards.add_card_from_summary("sess-a", "本地模型接入方案", _SUMMARY)
        decision_cards.add_card_from_summary("sess-b", "房间美术升级", "结论:换成瓦片贴图。")

        hits = decision_cards.find_relevant("再谈模型接入的灰度顺序")
        self.assertTrue(hits)
        self.assertEqual(hits[0]["sessionId"], "sess-a")
        self.assertTrue(all(c["sessionId"] != "sess-b" for c in hits))

    def test_find_relevant_can_exclude_session(self) -> None:
        decision_cards.add_card_from_summary("sess-self", "模型接入", "结论:A。")

        hits = decision_cards.find_relevant("模型接入", exclude_session_id="sess-self")
        self.assertEqual(hits, [])

    def test_mark_used_and_remove(self) -> None:
        card = decision_cards.add_card_from_summary("sess-5", "模型接入", "结论:A。")
        assert card is not None

        decision_cards.mark_used([card["id"]])
        reloaded = decision_cards.list_cards()[0]
        self.assertEqual(reloaded["usedCount"], 1)
        self.assertTrue(reloaded["lastUsedAt"])

        self.assertTrue(decision_cards.remove_card(card["id"]))
        self.assertFalse(decision_cards.remove_card(card["id"]))
        self.assertEqual(decision_cards.list_cards(), [])

    def test_events_published_on_writes(self) -> None:
        card = decision_cards.add_card_from_summary("sess-6", "模型接入", "结论:A。")
        assert card is not None
        decision_cards.mark_used([card["id"]])
        decision_cards.remove_card(card["id"])

        self.assertGreaterEqual(len(self._events), 3)
        for event in self._events:
            event_type = event.get("type") if isinstance(event, dict) else getattr(event, "type", "")
            self.assertEqual(event_type, "knowledge.updated")

    def test_build_prior_knowledge_formats_and_counts_usage(self) -> None:
        decision_cards.add_card_from_summary("sess-7", "本地模型接入方案", _SUMMARY)

        block = decision_cards.build_prior_knowledge("模型接入怎么落地")
        self.assertIn("[过往相关决策]", block)
        self.assertIn("本地模型接入方案", block)
        self.assertLessEqual(len(block), 620)
        self.assertEqual(decision_cards.list_cards()[0]["usedCount"], 1)

        self.assertEqual(decision_cards.build_prior_knowledge("毫不相关的养花问题"), "")


class _StubHost:
    """PersistedDiscussionEvents 只需要这四个方法;全部记录调用即可。"""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def append_message(self, session_id, **kwargs):  # noqa: ANN001, ANN003
        self.calls.append(("append_message", session_id, kwargs.get("kind")))
        return {"id": "m1"}

    def start_turn(self, session_id, member_id):  # noqa: ANN001
        self.calls.append(("start_turn", session_id, member_id))
        return {"id": "t1"}

    def finish_turn(self, turn_id, status):  # noqa: ANN001
        self.calls.append(("finish_turn", turn_id, status))

    def settle_session(self, session_id, status):  # noqa: ANN001
        self.calls.append(("settle_session", session_id, status))


class OnSummarySedimentTest(unittest.TestCase):
    """收敛漏斗联动:on_summary 应自动落一张决策卡。"""

    def setUp(self) -> None:
        self._old_data_dir = os.environ.get("PERSONAI_DATA_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["PERSONAI_DATA_DIR"] = self._tmp.name

    def tearDown(self) -> None:
        if self._old_data_dir is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old_data_dir
        self._tmp.cleanup()

    def test_on_summary_writes_decision_card(self) -> None:
        from personai.agent.collaboration_sessions import PersistedDiscussionEvents

        events = PersistedDiscussionEvents(
            "sess-live",
            None,
            host=_StubHost(),
            topic="整理本地模型接入方案",
            participant_names=["通用帮手", "资料帮手"],
        )
        events.on_summary(_SUMMARY)

        cards = decision_cards.list_cards()
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["sessionId"], "sess-live")
        self.assertEqual(cards[0]["title"], "整理本地模型接入方案")
        self.assertEqual(cards[0]["participants"], ["通用帮手", "资料帮手"])

    def test_on_summary_survives_card_failure(self) -> None:
        from unittest.mock import patch

        from personai.agent.collaboration_sessions import PersistedDiscussionEvents

        host = _StubHost()
        events = PersistedDiscussionEvents(
            "sess-broken", None, host=host, topic="题目", participant_names=[]
        )
        with patch.object(decision_cards, "add_card_from_summary", side_effect=RuntimeError("boom")):
            events.on_summary("结论:不影响收敛。")

        self.assertIn(("settle_session", "sess-broken", "completed"), host.calls)


if __name__ == "__main__":
    unittest.main()

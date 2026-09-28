"""桌宠互聊单测：节流判定、当日配额、参与者抽取、话题生成、casual 不落决策卡。

不跑真讨论引擎：判定逻辑全是纯函数；kind 豁免直接测 PersistedDiscussionEvents。
"""
from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from personai.services import pet_chat_service as svc


class ChatDueTest(unittest.TestCase):
    _NOW = datetime(2026, 8, 4, 15, 0, 0)

    def test_first_time_due(self) -> None:
        self.assertTrue(
            svc.chat_due({}, now=self._NOW, interval_minutes=45, daily_cap=8)
        )

    def test_within_interval_not_due(self) -> None:
        state = {"lastAt": (self._NOW - timedelta(minutes=10)).isoformat()}
        self.assertFalse(
            svc.chat_due(state, now=self._NOW, interval_minutes=45, daily_cap=8)
        )

    def test_past_interval_due(self) -> None:
        state = {"lastAt": (self._NOW - timedelta(minutes=50)).isoformat()}
        self.assertTrue(
            svc.chat_due(state, now=self._NOW, interval_minutes=45, daily_cap=8)
        )

    def test_daily_cap_blocks(self) -> None:
        state = {
            "date": "2026-08-04",
            "count": 8,
            "lastAt": (self._NOW - timedelta(hours=3)).isoformat(),
        }
        self.assertFalse(
            svc.chat_due(state, now=self._NOW, interval_minutes=45, daily_cap=8)
        )

    def test_cap_resets_next_day(self) -> None:
        state = {
            "date": "2026-08-03",
            "count": 8,
            "lastAt": (self._NOW - timedelta(hours=20)).isoformat(),
        }
        self.assertTrue(
            svc.chat_due(state, now=self._NOW, interval_minutes=45, daily_cap=8)
        )

    def test_corrupt_last_at_treated_as_due(self) -> None:
        self.assertTrue(
            svc.chat_due(
                {"lastAt": "不是时间"},
                now=self._NOW,
                interval_minutes=45,
                daily_cap=8,
            )
        )


class RecordChatTest(unittest.TestCase):
    def test_increments_and_rolls_date(self) -> None:
        now = datetime(2026, 8, 4, 15, 0, 0)
        state = {"date": "2026-08-03", "count": 5}
        svc.record_chat(state, now=now)
        self.assertEqual(state["date"], "2026-08-04")
        self.assertEqual(state["count"], 1)
        svc.record_chat(state, now=now)
        self.assertEqual(state["count"], 2)
        self.assertIn("2026-08-04T15:00:00", state["lastAt"])

    def test_state_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "s.json"
            state = svc.record_chat({}, now=datetime(2026, 8, 4, 12, 0))
            svc.save_chat_state(state, path)
            self.assertEqual(svc.load_chat_state(path)["count"], 1)


class PickParticipantsTest(unittest.TestCase):
    def test_needs_two(self) -> None:
        self.assertEqual(svc.pick_participants([{"id": "a"}]), [])
        self.assertEqual(svc.pick_participants([]), [])

    def test_picks_two_distinct(self) -> None:
        members = [{"id": "a"}, {"id": "b"}, {"id": "c"}]
        picked = svc.pick_participants(members)
        self.assertEqual(len(picked), 2)
        self.assertNotEqual(picked[0]["id"], picked[1]["id"])


class BuildTopicTest(unittest.TestCase):
    def test_topic_has_casual_marker_and_instruction(self) -> None:
        with patch.object(svc.task_service, "list_tasks", return_value=[]):
            topic = svc.build_casual_topic()
        self.assertIn("[办公室闲聊]", topic)
        self.assertIn("一两句", topic)

    def test_topic_uses_done_task_seed(self) -> None:
        tasks = [{"status": "done", "title": "整理素材库"}]
        with patch.object(svc.task_service, "list_tasks", return_value=tasks), patch(
            "personai.services.pet_chat_service.random.choice",
            side_effect=lambda seq: seq[0],
        ):
            topic = svc.build_casual_topic()
        self.assertIn("整理素材库", topic)


class CasualNoDecisionCardTest(unittest.TestCase):
    """kind='casual' 的收敛不落决策卡；默认 kind 照落。"""

    def _summarize(self, kind: str) -> list:
        from personai.agent.collaboration_sessions import PersistedDiscussionEvents

        calls: list = []

        class _FakeHost:
            def append_message(self, *a, **kw):
                return None

            def finish_turn(self, *a, **kw):
                return None

            def settle_session(self, *a, **kw):
                return None

        events = PersistedDiscussionEvents(
            "sess-1",
            None,
            host=_FakeHost(),
            topic="话题",
            participant_names=["甲", "乙"],
            kind=kind,
        )
        with patch(
            "personai.agent.collaboration_sessions.decision_cards.add_card_from_summary",
            side_effect=lambda *a, **kw: calls.append(a),
        ):
            events.on_summary("聊完了")
        return calls

    def test_casual_skips_card(self) -> None:
        self.assertEqual(self._summarize("casual"), [])

    def test_discussion_still_archives(self) -> None:
        self.assertEqual(len(self._summarize("discussion")), 1)


class ConfigTest(unittest.TestCase):
    def test_defaults(self) -> None:
        with patch.object(svc, "load_app_config", return_value={}):
            cfg = svc._load_pet_chat_config()
        self.assertTrue(cfg["enabled"])
        self.assertEqual(cfg["interval_minutes"], 45)
        self.assertEqual(cfg["daily_cap"], 8)

    def test_disabled(self) -> None:
        with patch.object(
            svc, "load_app_config", return_value={"petChat": {"enabled": False}}
        ):
            self.assertFalse(svc._load_pet_chat_config()["enabled"])


if __name__ == "__main__":
    unittest.main()

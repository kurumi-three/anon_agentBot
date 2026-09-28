"""会话搜索 + 归档单测：标题优先、正文补充、归档隐去与恢复、永久删除。

用临时 DB（PERSONAI_DATA_DIR 指到临时目录），不碰真实会话库。
"""
from __future__ import annotations

import importlib
import os
import tempfile
import unittest
from pathlib import Path


class SessionSearchTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="sess_search_")
        self._old_env = os.environ.get("PERSONAI_DATA_DIR")
        os.environ["PERSONAI_DATA_DIR"] = self._tmp.name
        from personai.agent import sessions as agent_sessions

        importlib.reload(agent_sessions)
        self.store = agent_sessions

    def tearDown(self) -> None:
        if self._old_env is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old_env
        self._tmp.cleanup()
        from personai.agent import sessions as agent_sessions

        importlib.reload(agent_sessions)

    def _make(self, title: str, topic: str = "", kind: str = "discussion") -> str:
        session = self.store.create_session(kind=kind, title=title, topic=topic)
        return str(session["id"])

    def _add_message(self, session_id: str, content: str) -> None:
        self.store.append_message(
            session_id, role="assistant", kind="speaker", content=content
        )

    # ── 搜索 ──

    def test_title_match(self) -> None:
        sid = self._make("语音打断方案")
        self._make("无关会话")
        hits = self.store.search_sessions("语音打断")
        self.assertEqual([h["id"] for h in hits], [sid])
        self.assertEqual(hits[0]["matchedIn"], "title")

    def test_topic_match(self) -> None:
        sid = self._make("会话一", topic="怎么做书桌笺")
        hits = self.store.search_sessions("书桌笺")
        self.assertEqual([h["id"] for h in hits], [sid])

    def test_content_match_as_fallback(self) -> None:
        sid = self._make("标题里没有关键词")
        self._add_message(sid, "我们讨论了 trafilatura 的正文抽取")
        hits = self.store.search_sessions("trafilatura")
        self.assertEqual([h["id"] for h in hits], [sid])
        self.assertEqual(hits[0]["matchedIn"], "content")

    def test_title_hit_not_duplicated_by_content(self) -> None:
        sid = self._make("聊聊定时任务")
        self._add_message(sid, "定时任务要触发与动作解耦")
        hits = self.store.search_sessions("定时任务")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["matchedIn"], "title")

    def test_title_hits_rank_before_content(self) -> None:
        content_sid = self._make("别的标题")
        self._add_message(content_sid, "提到了日记")
        title_sid = self._make("日记功能")
        hits = self.store.search_sessions("日记")
        self.assertEqual(hits[0]["id"], title_sid)
        self.assertIn(content_sid, [h["id"] for h in hits])

    def test_empty_query_returns_nothing(self) -> None:
        self._make("任意会话")
        self.assertEqual(self.store.search_sessions("   "), [])

    def test_no_match_returns_empty(self) -> None:
        self._make("语音")
        self.assertEqual(self.store.search_sessions("完全没有的词"), [])

    def test_content_search_can_be_disabled(self) -> None:
        sid = self._make("标题无关")
        self._add_message(sid, "正文里有 关键词")
        self.assertEqual(
            self.store.search_sessions("关键词", search_content=False), []
        )

    def test_limit_respected(self) -> None:
        for i in range(5):
            self._make(f"会话 {i} 语音")
        self.assertEqual(len(self.store.search_sessions("语音", limit=2)), 2)

    # ── 归档 ──

    def test_archive_hides_from_list_and_search(self) -> None:
        sid = self._make("要归档的会话 语音")
        self.assertTrue(any(s["id"] == sid for s in self.store.list_sessions()))

        archived = self.store.set_session_archived(sid, True)
        self.assertIsNotNone(archived)
        self.assertTrue(archived["archived_at"])  # type: ignore[index]
        self.assertFalse(any(s["id"] == sid for s in self.store.list_sessions()))
        self.assertEqual(self.store.search_sessions("语音"), [])

    def test_archived_visible_when_requested(self) -> None:
        sid = self._make("归档会话 语音")
        self.store.set_session_archived(sid, True)
        self.assertTrue(
            any(s["id"] == sid for s in self.store.list_sessions(include_archived=True))
        )
        self.assertEqual(
            [h["id"] for h in self.store.search_sessions("语音", include_archived=True)],
            [sid],
        )
        self.assertEqual(
            [s["id"] for s in self.store.list_archived_sessions()], [sid]
        )

    def test_restore(self) -> None:
        sid = self._make("会话 语音")
        self.store.set_session_archived(sid, True)
        restored = self.store.set_session_archived(sid, False)
        self.assertEqual(restored["archived_at"], "")  # type: ignore[index]
        self.assertTrue(any(s["id"] == sid for s in self.store.list_sessions()))
        self.assertEqual(self.store.list_archived_sessions(), [])

    def test_archive_unknown_returns_none(self) -> None:
        self.assertIsNone(self.store.set_session_archived("nope", True))

    # ── 删除 ──

    def test_delete_removes_session_and_messages(self) -> None:
        sid = self._make("待删会话")
        self._add_message(sid, "一些正文")
        self.assertTrue(self.store.delete_session(sid))
        self.assertIsNone(self.store.get_session(sid))
        self.assertEqual(self.store.list_messages(sid), [])

    def test_delete_unknown_returns_false(self) -> None:
        self.assertFalse(self.store.delete_session("nope"))
        self.assertFalse(self.store.delete_session(""))

    def test_delete_detaches_children(self) -> None:
        parent = self._make("父会话")
        child = self.store.create_session(
            kind="discussion", title="子会话", parent_session_id=parent
        )
        child_id = str(child["id"])
        self.store.delete_session(parent)
        remaining = self.store.get_session(child_id)
        self.assertIsNotNone(remaining)
        self.assertEqual(remaining["parent_session_id"], "")  # type: ignore[index]


if __name__ == "__main__":
    unittest.main()

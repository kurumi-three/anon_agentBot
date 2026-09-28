"""记忆直写工具链单测:save_memory/recall_memory + 注入偏新修复。

场景:用户说「记住这个网站」→ 模型调 save_memory → 下轮对话注入。
此前模型没有任何写/查记忆的工具,只能靠对话后 LLM 自动抽取碰运气。
"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from personai.memory import facts as memory
from personai.tools.builtin import tool_recall_memory, tool_save_memory


class _TempMemoryTest(unittest.TestCase):
    def setUp(self) -> None:
        self._old = os.environ.get("PERSONAI_DATA_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["PERSONAI_DATA_DIR"] = self._tmp.name

    def tearDown(self) -> None:
        if self._old is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old
        self._tmp.cleanup()


class RememberFactTests(_TempMemoryTest):
    def test_roundtrip_and_user_stated_priority(self) -> None:
        self.assertTrue(
            memory.remember_fact("user_preference", "对话称呼", "叫我老板")
        )
        mem = memory.load_memory()
        entry = mem["userPreferences"]["对话称呼"]
        self.assertEqual(entry["value"], "叫我老板")
        self.assertEqual(entry["source"], "user_stated")

        # 低置信度的自动抽取不许覆盖用户亲口说的
        self.assertFalse(
            memory.remember(
                mem, "user_preference", "对话称呼", "叫我同学", confidence=0.8
            )
        )

    def test_website_goes_to_knowledge(self) -> None:
        memory.remember_fact(
            "knowledge", "常用的 Qt 文档站", "https://doc.qt.io"
        )
        kb = memory.load_memory()["knowledgeBase"]
        self.assertEqual(len(kb), 1)
        self.assertIn("doc.qt.io", kb[0]["solution"])


class SearchMemoryTests(_TempMemoryTest):
    def test_finds_saved_website_by_keyword(self) -> None:
        memory.remember_fact("knowledge", "常用的 Qt 文档站", "https://doc.qt.io")
        memory.remember_fact("user_preference", "回答风格", "尽量简短")
        hits = memory.search_memory("文档站")
        self.assertEqual(len(hits), 1)
        self.assertIn("doc.qt.io", hits[0])

    def test_empty_query_returns_nothing(self) -> None:
        self.assertEqual(memory.search_memory("  "), [])


class MemoryToolsTests(_TempMemoryTest):
    def test_save_tool_persists_and_confirms(self) -> None:
        result = tool_save_memory(
            {"kind": "knowledge", "key": "常用壁纸站", "value": "https://wall.example"}
        )
        self.assertTrue(result.ok, result.error)
        self.assertIn("已记住", result.content)
        self.assertIn("wall.example", memory.search_memory("壁纸")[0])

    def test_save_tool_date_with_note(self) -> None:
        result = tool_save_memory(
            {"kind": "date", "key": "妈妈生日", "value": "2026-09-01", "note": "提前提醒"}
        )
        self.assertTrue(result.ok, result.error)
        dates = memory.load_memory()["importantDates"]
        self.assertEqual(dates["妈妈生日"]["date"], "2026-09-01")
        self.assertEqual(dates["妈妈生日"]["note"], "提前提醒")

    def test_save_tool_rejects_bad_kind_and_empty(self) -> None:
        self.assertFalse(tool_save_memory({"kind": "magic", "key": "a", "value": "b"}).ok)
        self.assertFalse(
            tool_save_memory({"kind": "preference", "key": "", "value": "b"}).ok
        )

    def test_recall_tool_round_trip(self) -> None:
        tool_save_memory(
            {"kind": "preference", "key": "常用编辑器", "value": "VSCode"}
        )
        result = tool_recall_memory({"query": "编辑器"})
        self.assertTrue(result.ok)
        self.assertIn("VSCode", result.content)

    def test_recall_tool_reports_no_hits(self) -> None:
        result = tool_recall_memory({"query": "不存在的关键词xyz"})
        self.assertTrue(result.ok)
        self.assertIn("没有", result.content)


class InjectRecencyTests(_TempMemoryTest):
    """注入窗口只有每桶 6 条:必须最新优先,否则「记住了却像没记住」。"""

    def test_kv_lines_prefer_recent_timestamp(self) -> None:
        bucket = {
            f"旧偏好{i}": {"value": f"v{i}", "timestamp": f"2026-01-0{i + 1}T00:00:00"}
            for i in range(7)
        }
        bucket["新偏好"] = {"value": "最新", "timestamp": "2026-08-18T00:00:00"}
        lines = memory._kv_lines(bucket)
        self.assertEqual(len(lines), memory.MAX_INJECT_PER_BUCKET)
        self.assertIn("- 新偏好：最新", lines[0])

    def test_knowledge_injection_prefers_frequent_then_recent(self) -> None:
        mem = memory.load_memory()
        for i in range(8):
            mem["knowledgeBase"].append(
                {"question": f"旧条目{i}", "solution": "x", "occurrences": 1}
            )
        mem["knowledgeBase"].append(
            {"question": "高频条目", "solution": "y", "occurrences": 5}
        )
        mem["knowledgeBase"].append(
            {"question": "最新网站", "solution": "https://new.example", "occurrences": 1}
        )
        memory.save_memory(mem)
        # 排序看的是「频次优先、同频新的优先」;低频条目要带上相关问题才会注入
        section = memory.build_memory_section(query="最新网站")
        self.assertIn("高频条目", section)
        self.assertIn("最新网站", section)


if __name__ == "__main__":
    unittest.main()


class UrlCaptureTests(_TempMemoryTest):
    """规则层网址捕获:用户贴网址即入库,不需要说「记住」,不依赖 LLM。"""

    def test_new_url_saved_with_host_and_context(self) -> None:
        n = memory.capture_urls_from_message(
            "查壁纸就用这个 https://wall.acme-art.net/gallery"
        )
        self.assertEqual(n, 1)
        kb = memory.load_memory()["knowledgeBase"]
        self.assertEqual(len(kb), 1)
        self.assertIn("wall.acme-art.net", kb[0]["question"])
        self.assertIn("查壁纸就用这个", kb[0]["question"])
        self.assertEqual(kb[0]["solution"], "https://wall.acme-art.net/gallery")

    def test_repeat_mention_bumps_occurrences_not_duplicates(self) -> None:
        memory.capture_urls_from_message("https://docs.foo.dev/api")
        memory.capture_urls_from_message("再看下 https://docs.foo.dev/api")
        kb = memory.load_memory()["knowledgeBase"]
        self.assertEqual(len(kb), 1)
        self.assertEqual(kb[0]["occurrences"], 2)

    def test_trailing_punctuation_trimmed(self) -> None:
        memory.capture_urls_from_message("看这个 https://a.example.net/p。")
        kb = memory.load_memory()["knowledgeBase"]
        self.assertEqual(kb[0]["solution"], "https://a.example.net/p")

    def test_localhost_and_example_hosts_skipped(self) -> None:
        n = memory.capture_urls_from_message(
            "本地起在 http://localhost:8000 和 http://127.0.0.1:5173"
        )
        self.assertEqual(n, 0)
        self.assertEqual(memory.load_memory()["knowledgeBase"], [])

    def test_link_dump_is_skipped(self) -> None:
        msg = " ".join(f"https://site{i}.example.net/x" for i in range(5))
        self.assertEqual(memory.capture_urls_from_message(msg), 0)

    def test_plain_text_is_noop(self) -> None:
        self.assertEqual(memory.capture_urls_from_message("今天天气不错"), 0)

    def test_captured_url_reachable_by_search(self) -> None:
        memory.capture_urls_from_message("壁纸站 https://wall.acme-art.net/g")
        hits = memory.search_memory("壁纸")
        self.assertEqual(len(hits), 1)
        self.assertIn("wall.acme-art.net", hits[0])


class KnowledgeCapTests(_TempMemoryTest):
    """kb 容量闸:网址捕获只增不减的路径必须有上限。"""

    def test_eviction_drops_low_frequency_oldest_first(self) -> None:
        kb = [
            {"question": f"q{i}", "solution": "x", "occurrences": 1}
            for i in range(memory.MAX_KB_ENTRIES)
        ]
        kb[0]["occurrences"] = 9  # 最旧但高频 → 不许被淘汰
        kb.append({"question": "新条目", "solution": "y", "occurrences": 1})
        memory._evict_knowledge(kb)
        self.assertEqual(len(kb), memory.MAX_KB_ENTRIES)
        questions = {i["question"] for i in kb}
        self.assertIn("q0", questions, "高频旧条目应保留")
        self.assertIn("新条目", questions, "新条目应保留")
        self.assertNotIn("q1", questions, "低频最旧的才是淘汰对象")

    def test_remember_knowledge_respects_cap(self) -> None:
        mem = memory.load_memory()
        for i in range(memory.MAX_KB_ENTRIES + 5):
            memory.remember(mem, "knowledge", f"独立条目编号{i}", f"内容{i}")
        self.assertLessEqual(len(mem["knowledgeBase"]), memory.MAX_KB_ENTRIES)

    def test_url_capture_respects_cap(self) -> None:
        mem = memory.load_memory()
        mem["knowledgeBase"] = [
            {"question": f"q{i}", "solution": f"s{i}", "occurrences": 1}
            for i in range(memory.MAX_KB_ENTRIES)
        ]
        memory.save_memory(mem)
        memory.capture_urls_from_message("看这个 https://newsite.acme.dev/page")
        kb = memory.load_memory()["knowledgeBase"]
        self.assertLessEqual(len(kb), memory.MAX_KB_ENTRIES)
        self.assertTrue(any("newsite.acme.dev" in str(i.get("solution")) for i in kb))

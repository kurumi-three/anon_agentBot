"""Long-term memory storage, extraction parsing and prompt injection tests."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from personai.memory.facts import (
    MAX_CONCLUSION_LEN,
    _parse_extraction,
    build_memory_section,
    clear_all_memories,
    delete_entry,
    extract_from_conversation,
    is_auto_memory_enabled,
    list_entries,
    load_memory,
    memory_counts,
    remember,
    remember_conclusion,
    save_memory,
    set_auto_memory_enabled,
)

_BUCKETS = {
    "userPreferences",
    "projectContext",
    "knowledgeBase",
    "lifeHabits",
    "emotionStates",
    "importantDates",
}


class MemoryTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self._old_data_dir = os.environ.get("PERSONAI_DATA_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["PERSONAI_DATA_DIR"] = self._tmp.name
        self.data_dir = Path(self._tmp.name)
        self.memory_path = self.data_dir / "memory" / "long-term.json"

    def tearDown(self) -> None:
        if self._old_data_dir is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old_data_dir
        self._tmp.cleanup()


class LoadSaveTest(MemoryTestBase):
    def test_load_memory_returns_empty_structure_when_file_missing(self) -> None:
        mem = load_memory()
        self.assertEqual(set(mem), _BUCKETS)
        self.assertEqual(mem["userPreferences"], {})
        self.assertEqual(mem["knowledgeBase"], [])

    def test_load_memory_returns_empty_structure_when_file_corrupt(self) -> None:
        self.memory_path.parent.mkdir(parents=True)
        self.memory_path.write_text("{not json", encoding="utf-8")
        mem = load_memory()
        self.assertEqual(set(mem), _BUCKETS)
        self.assertEqual(mem["userPreferences"], {})

    def test_load_memory_normalizes_partial_and_wrong_typed_buckets(self) -> None:
        self.memory_path.parent.mkdir(parents=True)
        self.memory_path.write_text(
            json.dumps(
                {
                    "userPreferences": {"editor": {"value": "vim"}},
                    "knowledgeBase": {"wrong": "type"},  # 应为 list，丢弃
                    "unknownBucket": [1, 2],
                }
            ),
            encoding="utf-8",
        )
        mem = load_memory()
        self.assertEqual(mem["userPreferences"], {"editor": {"value": "vim"}})
        self.assertEqual(mem["knowledgeBase"], [])
        self.assertNotIn("unknownBucket", mem)

    def test_save_memory_round_trips_and_leaves_no_tmp_file(self) -> None:
        mem = load_memory()
        mem["userPreferences"]["lang"] = {"value": "中文"}
        save_memory(mem)
        self.assertEqual(load_memory()["userPreferences"]["lang"]["value"], "中文")
        self.assertFalse(self.memory_path.with_suffix(".json.tmp").exists())


class RememberTest(MemoryTestBase):
    def test_rejects_invalid_type_and_empty_key(self) -> None:
        mem = load_memory()
        self.assertFalse(remember(mem, "nonsense", "k", "v"))
        self.assertFalse(remember(mem, "user_preference", "", "v"))

    def test_writes_dict_bucket_entry_with_metadata(self) -> None:
        mem = load_memory()
        self.assertTrue(
            remember(mem, "user_preference", "editor", "vim", confidence=0.9, source="user_stated")
        )
        entry = mem["userPreferences"]["editor"]
        self.assertEqual(entry["value"], "vim")
        self.assertEqual(entry["confidence"], 0.9)
        self.assertEqual(entry["source"], "user_stated")
        self.assertIn("timestamp", entry)

    def test_lower_confidence_does_not_overwrite(self) -> None:
        mem = load_memory()
        remember(mem, "user_preference", "editor", "vim", confidence=0.9)
        self.assertFalse(remember(mem, "user_preference", "editor", "emacs", confidence=0.8))
        self.assertEqual(mem["userPreferences"]["editor"]["value"], "vim")

    def test_higher_confidence_overwrites(self) -> None:
        mem = load_memory()
        remember(mem, "user_preference", "editor", "vim", confidence=0.8)
        self.assertTrue(remember(mem, "user_preference", "editor", "emacs", confidence=0.9))
        self.assertEqual(mem["userPreferences"]["editor"]["value"], "emacs")

    def test_equal_confidence_user_stated_beats_extracted(self) -> None:
        mem = load_memory()
        remember(mem, "user_preference", "editor", "vim", confidence=0.9, source="extracted")
        self.assertTrue(
            remember(mem, "user_preference", "editor", "emacs", confidence=0.9, source="user_stated")
        )
        self.assertEqual(mem["userPreferences"]["editor"]["value"], "emacs")
        # 反向：extracted 不能顶掉同分的 user_stated
        self.assertFalse(
            remember(mem, "user_preference", "editor", "nano", confidence=0.9, source="extracted")
        )

    def test_knowledge_deduplicates_similar_questions(self) -> None:
        mem = load_memory()
        remember(mem, "knowledge", "Unity 空引用报错", {"question": "Unity 空引用报错", "solution": "检查生命周期"})
        # 中文按单字切词，只差个别字仍视为同一问题
        self.assertTrue(
            remember(mem, "knowledge", "Unity 空引用报错了", {"question": "Unity 空引用报错了", "solution": "加空判断"})
        )
        kb = mem["knowledgeBase"]
        self.assertEqual(len(kb), 1)
        self.assertEqual(kb[0]["occurrences"], 2)
        self.assertIn("检查生命周期", kb[0]["solution"])
        self.assertIn("加空判断", kb[0]["solution"])

    def test_knowledge_distinct_questions_kept_separately(self) -> None:
        mem = load_memory()
        remember(mem, "knowledge", "shader compile error", "升级驱动")
        remember(mem, "knowledge", "物理穿模抖动", "调 fixed timestep")
        self.assertEqual(len(mem["knowledgeBase"]), 2)
        # 非 dict value：key 当 question、value 当 solution
        self.assertEqual(mem["knowledgeBase"][0]["question"], "shader compile error")
        self.assertEqual(mem["knowledgeBase"][0]["solution"], "升级驱动")

    def test_emotion_state_appends_and_keeps_last_30(self) -> None:
        mem = load_memory()
        for i in range(35):
            remember(mem, "emotion_state", f"note_{i}", f"state_{i}")
        states = mem["emotionStates"]
        self.assertEqual(len(states), 30)
        self.assertEqual(states[0]["state"], "state_5")
        self.assertEqual(states[-1]["state"], "state_34")
        self.assertEqual(states[-1]["note"], "note_34")

    def test_important_date_accepts_dict_and_string_rejects_empty(self) -> None:
        mem = load_memory()
        self.assertTrue(
            remember(mem, "important_date", "deadline", {"date": "2026-08-01", "note": "交付"})
        )
        self.assertEqual(mem["importantDates"]["deadline"], {"date": "2026-08-01", "note": "交付"})
        self.assertTrue(remember(mem, "important_date", "birthday", "07-15"))
        self.assertEqual(mem["importantDates"]["birthday"]["date"], "07-15")
        self.assertFalse(remember(mem, "important_date", "empty", {"date": "  "}))


class ParseExtractionTest(unittest.TestCase):
    def test_parses_json_wrapped_in_markdown_fence(self) -> None:
        raw = (
            "```json\n"
            '{"memories": [{"type": "user_preference", "key": "editor", '
            '"value": "vim", "confidence": 0.9}]}\n'
            "```"
        )
        out = _parse_extraction(raw)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["key"], "editor")
        self.assertIsInstance(out[0]["confidence"], float)

    def test_filters_low_confidence_bad_type_and_missing_fields(self) -> None:
        bad_entries = [
            {"type": "user_preference", "key": "a", "value": "v", "confidence": 0.6},
            {"type": "not_a_type", "key": "b", "value": "v", "confidence": 0.9},
            {"type": "user_preference", "key": "", "value": "v", "confidence": 0.9},
            {"type": "user_preference", "key": "d", "confidence": 0.9},
            {"type": "user_preference", "key": "e", "value": "v", "confidence": "high"},
        ]
        good = {"type": "user_preference", "key": "ok", "value": "v", "confidence": 0.8}
        for bad in bad_entries:
            out = _parse_extraction(json.dumps({"memories": [bad, good]}))
            self.assertEqual([m["key"] for m in out], ["ok"], msg=f"bad={bad}")

    def test_invalid_entries_do_not_consume_the_cap_window(self) -> None:
        # 先校验再截断：无效条目不占名额，后面的合法条目仍能入选
        bad = {"type": "nope", "key": "x", "value": "v", "confidence": 0.9}
        good = {"type": "user_preference", "key": "ok", "value": "v", "confidence": 0.9}
        out = _parse_extraction(json.dumps({"memories": [bad, bad, bad, good]}))
        self.assertEqual([m["key"] for m in out], ["ok"])

    def test_caps_at_max_per_turn(self) -> None:
        raw = json.dumps(
            {
                "memories": [
                    {"type": "user_preference", "key": f"k{i}", "value": "v", "confidence": 0.9}
                    for i in range(6)
                ]
            }
        )
        self.assertEqual(len(_parse_extraction(raw)), 3)

    def test_garbage_input_returns_empty(self) -> None:
        self.assertEqual(_parse_extraction("不是 JSON"), [])
        self.assertEqual(_parse_extraction('["memories"]'), [])
        self.assertEqual(_parse_extraction('{"memories": "oops"}'), [])


class ExtractFromConversationTest(MemoryTestBase):
    def test_short_message_skips_llm(self) -> None:
        with patch("personai.memory.facts.complete_chat") as mock_chat:
            self.assertEqual(extract_from_conversation("短", "回复"), 0)
            mock_chat.assert_not_called()

    def test_disabled_auto_memory_skips_llm(self) -> None:
        set_auto_memory_enabled(False)
        with patch("personai.memory.facts.complete_chat") as mock_chat:
            self.assertEqual(
                extract_from_conversation("我主要用 Unity 2022.3 开发游戏", "好的"), 0
            )
            mock_chat.assert_not_called()

    def test_happy_path_persists_extracted_memories(self) -> None:
        raw = json.dumps(
            {
                "memories": [
                    {"type": "user_preference", "key": "primary_tool", "value": "Unity", "confidence": 0.9},
                    {"type": "project_context", "key": "tool_version", "value": "Unity 2022.3", "confidence": 1.0},
                ]
            }
        )
        with patch("personai.memory.facts.complete_chat", return_value=raw):
            written = extract_from_conversation("我主要用 Unity 2022.3 开发游戏", "了解")
        self.assertEqual(written, 2)
        mem = load_memory()
        self.assertEqual(mem["userPreferences"]["primary_tool"]["value"], "Unity")
        # project_context 按活跃工作区隔离；无活跃项目 → _global
        from personai.memory.facts import GLOBAL_PROJECT_SCOPE

        self.assertEqual(
            mem["projectContext"][GLOBAL_PROJECT_SCOPE]["tool_version"]["value"],
            "Unity 2022.3",
        )
        self.assertEqual(mem["userPreferences"]["primary_tool"]["source"], "extracted")

    def test_llm_failure_swallowed_returns_zero(self) -> None:
        with patch("personai.memory.facts.complete_chat", side_effect=RuntimeError("boom")):
            self.assertEqual(
                extract_from_conversation("我主要用 Unity 2022.3 开发游戏", "了解"), 0
            )


class BuildMemorySectionTest(MemoryTestBase):
    def _seed(self) -> None:
        mem = load_memory()
        remember(mem, "user_preference", "editor", "vim")
        remember(mem, "project_context", "engine", "Unity 2022.3")
        remember(mem, "knowledge", "空引用", "加判空")
        remember(mem, "life_habit", "work_time", "晚 9 点到凌晨 2 点")
        remember(mem, "emotion_state", "recent", "焦虑")
        remember(mem, "important_date", "deadline", {"date": "2026-08-01", "note": "交付"})
        save_memory(mem)

    def test_empty_memory_renders_empty_string(self) -> None:
        self.assertEqual(build_memory_section(), "")

    def test_unified_memory_section_injects_all_buckets(self) -> None:
        self._seed()
        # 技术沉淀是「问到才想起来」的桶,所以这里带上相关问题
        section = build_memory_section(query="空引用怎么办")
        self.assertIn("[关于用户的长期记忆]", section)
        self.assertIn("用户偏好", section)
        self.assertIn("项目上下文", section)
        self.assertIn("过往技术沉淀", section)
        self.assertIn("生活习惯", section)
        self.assertIn("最近情绪", section)
        self.assertIn("重要日期：\n- deadline：2026-08-01（交付）", section)

    def test_legacy_mode_argument_does_not_filter_memory(self) -> None:
        self._seed()
        expected = build_memory_section()
        self.assertEqual(build_memory_section("legacy-a"), expected)
        self.assertEqual(build_memory_section("legacy-b"), expected)


class KnowledgeRelevanceTest(MemoryTestBase):
    """低频沉淀只在问到时注入。

    真实事故:用户贴过一次 db.18183.com,之后问一款完全无关的游戏,
    桌宠仍在回答末尾交代「我在 db.18183.com 上没找到它」——因为那条
    记忆被无条件塞进了每一轮 system 提示词。
    """

    def _seed_url(self) -> None:
        mem = load_memory()
        mem["knowledgeBase"] = [
            {
                "question": "用户提到的网站：db.18183.com（你为啥拿不到阿）",
                "solution": "https://db.18183.com/sjzmm/",
                "occurrences": 1,
            }
        ]
        save_memory(mem)

    def test_unrelated_question_does_not_pull_in_one_off_link(self) -> None:
        self._seed_url()
        section = build_memory_section(query="nori 这个游戏在浏览器上怎么玩")
        self.assertNotIn("18183", section)

    def test_related_question_still_recalls_it(self) -> None:
        self._seed_url()
        section = build_memory_section(query="db.18183.com 上的密码在哪看")
        self.assertIn("18183", section)

    def test_frequent_entry_is_always_injected(self) -> None:
        mem = load_memory()
        mem["knowledgeBase"] = [
            {"question": "常用文档站", "solution": "https://docs.example", "occurrences": 5}
        ]
        save_memory(mem)

        section = build_memory_section(query="今天天气怎么样")

        self.assertIn("常用文档站", section, "高频条目不该被相关性筛掉")

    def test_no_query_keeps_only_frequent_entries(self) -> None:
        # 拿不到本轮问题时按「不确定就别塞」处理,只留已证明常用的
        mem = load_memory()
        mem["knowledgeBase"] = [
            {"question": "一次性链接", "solution": "https://one.example", "occurrences": 1},
            {"question": "常用站", "solution": "https://many.example", "occurrences": 4},
        ]
        save_memory(mem)

        section = build_memory_section()

        self.assertIn("常用站", section)
        self.assertNotIn("一次性链接", section)

    def test_generic_url_parts_do_not_count_as_relevance(self) -> None:
        # https/com 到处都是,不能让「随便一个带网址的问题」命中所有网址记忆
        self._seed_url()
        section = build_memory_section(query="https://example.com 这页讲什么")
        self.assertNotIn("18183", section)

    def test_single_shared_chinese_char_is_not_relevance(self) -> None:
        mem = load_memory()
        mem["knowledgeBase"] = [
            {"question": "这里记的是显卡驱动问题", "solution": "更新到最新版", "occurrences": 1}
        ]
        save_memory(mem)

        # 只共用「这」一个字,不该算相关(中文按二字组切就是为了挡这个)
        section = build_memory_section(query="这个游戏好玩吗")

        self.assertNotIn("显卡驱动", section)


class ProjectScopeTest(MemoryTestBase):
    def test_legacy_flat_project_context_migrates_to_global(self) -> None:
        from personai.memory.facts import GLOBAL_PROJECT_SCOPE

        self.memory_path.parent.mkdir(parents=True)
        self.memory_path.write_text(
            json.dumps(
                {
                    "projectContext": {
                        "engine": {
                            "value": "Unity",
                            "confidence": 0.9,
                            "source": "extracted",
                            "timestamp": "2026-01-01T00:00:00.000Z",
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        mem = load_memory()
        self.assertIn(GLOBAL_PROJECT_SCOPE, mem["projectContext"])
        self.assertEqual(
            mem["projectContext"][GLOBAL_PROJECT_SCOPE]["engine"]["value"], "Unity"
        )

    def test_remember_project_context_scoped_by_active_workspace(self) -> None:
        from personai.memory.facts import GLOBAL_PROJECT_SCOPE

        mem = load_memory()
        with patch(
            "personai.workspaces.get_active",
            return_value={"id": "proj-a", "name": "Alpha"},
        ):
            remember(mem, "project_context", "engine", "Unity")
        with patch(
            "personai.workspaces.get_active",
            return_value={"id": "proj-b", "name": "Beta"},
        ):
            remember(mem, "project_context", "engine", "Unreal")
        self.assertEqual(mem["projectContext"]["proj-a"]["engine"]["value"], "Unity")
        self.assertEqual(mem["projectContext"]["proj-b"]["engine"]["value"], "Unreal")
        self.assertNotIn(GLOBAL_PROJECT_SCOPE, mem["projectContext"])

    def test_inject_merges_global_and_active_project(self) -> None:
        from personai.memory.facts import GLOBAL_PROJECT_SCOPE

        mem = load_memory()
        mem["projectContext"] = {
            GLOBAL_PROJECT_SCOPE: {
                "lang": {
                    "value": "C#",
                    "confidence": 0.9,
                    "source": "extracted",
                    "timestamp": "t",
                }
            },
            "proj-a": {
                "engine": {
                    "value": "Unity",
                    "confidence": 0.9,
                    "source": "extracted",
                    "timestamp": "t",
                },
                "lang": {
                    "value": "C# 9",
                    "confidence": 0.95,
                    "source": "user_stated",
                    "timestamp": "t",
                },
            },
            "proj-b": {
                "engine": {
                    "value": "Godot",
                    "confidence": 0.9,
                    "source": "extracted",
                    "timestamp": "t",
                }
            },
        }
        save_memory(mem)
        with patch(
            "personai.workspaces.get_active",
            return_value={"id": "proj-a", "name": "Alpha"},
        ), patch(
            "personai.workspaces.list_workspaces",
            return_value=[{"id": "proj-a", "name": "Alpha"}],
        ):
            section = build_memory_section()
        self.assertIn("Unity", section)
        self.assertIn("C# 9", section)  # 项目覆盖全局
        self.assertNotIn("Godot", section)

    def test_list_and_delete_scoped_project_entry(self) -> None:
        mem = load_memory()
        with patch(
            "personai.workspaces.get_active",
            return_value={"id": "proj-a", "name": "Alpha"},
        ):
            remember(mem, "project_context", "engine", "Unity")
        save_memory(mem)
        with patch(
            "personai.workspaces.list_workspaces",
            return_value=[{"id": "proj-a", "name": "Alpha"}],
        ):
            entries = [e for e in list_entries() if e["bucket"] == "projectContext"]
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["key"], "proj-a::engine")
        self.assertIn("Alpha", entries[0]["title"])
        self.assertTrue(delete_entry("projectContext", key="proj-a::engine"))
        self.assertEqual(load_memory()["projectContext"], {})


class ManagementTest(MemoryTestBase):
    def _seed(self) -> None:
        mem = load_memory()
        remember(mem, "user_preference", "editor", "vim")
        remember(mem, "knowledge", "空引用", "加判空")
        remember(mem, "emotion_state", "recent", "焦虑")
        save_memory(mem)

    def test_list_entries_flattens_all_buckets_with_delete_handles(self) -> None:
        self._seed()
        entries = list_entries()
        self.assertEqual(len(entries), 3)
        by_bucket = {e["bucket"]: e for e in entries}
        self.assertEqual(by_bucket["userPreferences"]["key"], "editor")
        self.assertEqual(by_bucket["userPreferences"]["kind"], "dict")
        self.assertEqual(by_bucket["knowledgeBase"]["index"], 0)
        self.assertEqual(by_bucket["knowledgeBase"]["title"], "空引用")
        self.assertEqual(by_bucket["emotionStates"]["title"], "焦虑")

    def test_delete_entry_by_key_and_index(self) -> None:
        self._seed()
        self.assertTrue(delete_entry("userPreferences", key="editor"))
        self.assertFalse(delete_entry("userPreferences", key="editor"))  # 已删
        self.assertTrue(delete_entry("knowledgeBase", index=0))
        self.assertFalse(delete_entry("knowledgeBase", index=5))
        self.assertFalse(delete_entry("nonsense", key="x"))
        self.assertEqual(memory_counts()["total"], 1)  # 只剩 emotionStates

    def test_memory_counts_and_clear_all(self) -> None:
        self._seed()
        counts = memory_counts()
        self.assertEqual(counts["userPreferences"], 1)
        self.assertEqual(counts["knowledgeBase"], 1)
        self.assertEqual(counts["total"], 3)
        clear_all_memories()
        self.assertEqual(memory_counts()["total"], 0)


class RememberConclusionTest(MemoryTestBase):
    def test_rejects_blank_topic_or_conclusion(self) -> None:
        self.assertFalse(remember_conclusion("", "结论"))
        self.assertFalse(remember_conclusion("主题", "   "))

    def test_persists_conclusion_and_accumulates_repeat_topics(self) -> None:
        self.assertTrue(remember_conclusion("要不要用 ECS", "小项目不用"))
        self.assertTrue(remember_conclusion("要不要用 ECS", "中大型再上"))
        kb = load_memory()["knowledgeBase"]
        self.assertEqual(len(kb), 1)
        self.assertEqual(kb[0]["occurrences"], 2)

    def test_long_conclusion_truncated(self) -> None:
        remember_conclusion("长结论", "很长" * MAX_CONCLUSION_LEN)
        kb = load_memory()["knowledgeBase"]
        self.assertLessEqual(len(kb[0]["solution"]), MAX_CONCLUSION_LEN + 1)
        self.assertTrue(kb[0]["solution"].endswith("…"))

    def test_not_gated_by_auto_memory_switch(self) -> None:
        set_auto_memory_enabled(False)
        self.assertTrue(remember_conclusion("主题", "用户显式保存"))
        self.assertEqual(len(load_memory()["knowledgeBase"]), 1)


class AutoMemorySwitchTest(MemoryTestBase):
    def test_defaults_to_enabled(self) -> None:
        self.assertTrue(is_auto_memory_enabled())
        (self.data_dir / "app-config.json").write_text("{corrupt", encoding="utf-8")
        self.assertTrue(is_auto_memory_enabled())

    def test_set_and_read_back(self) -> None:
        set_auto_memory_enabled(False)
        self.assertFalse(is_auto_memory_enabled())
        set_auto_memory_enabled(True)
        self.assertTrue(is_auto_memory_enabled())

    def test_set_merges_without_clobbering_other_keys(self) -> None:
        (self.data_dir / "app-config.json").write_text(
            json.dumps({"selectedProviderId": "p1"}), encoding="utf-8"
        )
        set_auto_memory_enabled(False)
        data = json.loads((self.data_dir / "app-config.json").read_text(encoding="utf-8"))
        self.assertEqual(data["selectedProviderId"], "p1")
        self.assertFalse(data["autoMemoryEnabled"])


if __name__ == "__main__":
    unittest.main()

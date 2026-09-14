"""knowledge_loader: scan / score / inject tests."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from personai.knowledge_loader import (
    build_relevant_knowledge_prompt,
    load_knowledge_docs,
    select_relevant_docs,
)


class KnowledgeLoaderTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "project-notes").mkdir()
        (self.root / "project-notes" / "architecture.md").write_text(
            "# 项目架构\n\n使用 Unity 2022 与 ECS。\n模块划分见下。\n",
            encoding="utf-8",
        )
        (self.root / "project-notes" / "coding-rules.md").write_text(
            "# 代码规范\n\n优先最小修改，命名清晰。\n",
            encoding="utf-8",
        )
        (self.root / "assistant").mkdir()
        (self.root / "assistant" / "role-prompt.md").write_text(
            "# 助手人设笔记\n\n语气务实。\n",
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_load_recursive_md(self) -> None:
        docs = load_knowledge_docs(self.root)
        self.assertEqual(len(docs), 3)
        paths = {d.relative_path for d in docs}
        self.assertIn("project-notes/architecture.md", paths)
        titles = {d.title for d in docs}
        self.assertIn("项目架构", titles)

    def test_missing_dir_returns_empty(self) -> None:
        self.assertEqual(load_knowledge_docs(self.root / "nope"), [])

    def test_select_by_keyword(self) -> None:
        docs = load_knowledge_docs(self.root)
        hit = select_relevant_docs(docs, "Unity 项目架构怎么划分")
        self.assertTrue(hit)
        self.assertEqual(hit[0].title, "项目架构")

    def test_unrelated_message_selects_nothing(self) -> None:
        docs = load_knowledge_docs(self.root)
        self.assertEqual(select_relevant_docs(docs, "今天天气怎么样"), [])

    def test_build_prompt_includes_header_and_source(self) -> None:
        text = build_relevant_knowledge_prompt("代码规范 命名", self.root)
        self.assertIn("[用户本地知识库]", text)
        self.assertIn("knowledge/project-notes/coding-rules.md", text)
        self.assertIn("代码规范", text)

    def test_build_prompt_empty_when_no_hit(self) -> None:
        self.assertEqual(
            build_relevant_knowledge_prompt("完全无关的闲聊 xyzabc", self.root),
            "",
        )

    def test_headings_beyond_body_prefix_count_for_scoring(self) -> None:
        # 主题词只出现在 800 字之后的小标题里,原先打不到分
        filler = "占位。" * 400
        (self.root / "project-notes" / "long.md").write_text(
            f"# 长笔记\n\n{filler}\n\n## 洛必达法则的适用条件\n\n正文。\n",
            encoding="utf-8",
        )
        docs = load_knowledge_docs(self.root)
        hit = select_relevant_docs(docs, "洛必达法则什么时候能用")
        self.assertEqual([d.title for d in hit], ["长笔记"])

    def test_cache_hit_until_file_changes(self) -> None:
        from personai import knowledge_loader

        knowledge_loader.invalidate_cache()
        first = load_knowledge_docs(self.root)
        self.assertIs(load_knowledge_docs(self.root), first)
        (self.root / "assistant" / "new.md").write_text("# 新笔记\n\n内容\n", encoding="utf-8")
        second = load_knowledge_docs(self.root)
        self.assertIsNot(second, first)
        self.assertEqual(len(second), 4)
        knowledge_loader.invalidate_cache()


if __name__ == "__main__":
    unittest.main()

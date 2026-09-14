"""study_index：分块、分词、BM25 排序与缓存。"""
from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path

from personai import study_index
from personai.study_index import chunk_document, search, tokenize


class TokenizeTest(unittest.TestCase):
    def test_ascii_words_and_cjk_bigrams(self) -> None:
        self.assertEqual(tokenize("Python 洛必达法则"), ["python", "洛必", "必达", "达法", "法则"])

    def test_query_drops_stop_bigrams_and_dedups(self) -> None:
        toks = tokenize("什么是洛必达法则 法则", for_query=True)
        self.assertNotIn("什么", toks)
        self.assertNotIn("么是", toks)
        self.assertEqual(toks.count("法则"), 1)
        self.assertIn("洛必", toks)

    def test_single_cjk_char_and_digits_kept(self) -> None:
        self.assertIn("酶", tokenize("酶 2024"))
        self.assertIn("2024", tokenize("酶 2024"))

    def test_empty(self) -> None:
        self.assertEqual(tokenize(""), [])
        self.assertEqual(tokenize("？？", for_query=True), [])


class ChunkDocumentTest(unittest.TestCase):
    def test_extracts_title_meta_and_paragraph_line_numbers(self) -> None:
        text = "# 高等数学（1/3）\n\n> 来源：gs.pdf · 第 1-5 页\n\n第一段。\n第一段第二行。\n\n第二段。\n"
        title, meta, chunks = chunk_document(text)
        self.assertEqual(title, "高等数学（1/3）")
        self.assertEqual(meta, "来源：gs.pdf · 第 1-5 页")
        self.assertEqual(len(chunks), 1)
        start, body = chunks[0]
        self.assertEqual(start, 5)
        self.assertIn("第一段。\n第一段第二行。", body)
        self.assertIn("第二段。", body)

    def test_splits_by_target_and_keeps_paragraphs_whole(self) -> None:
        paras = [f"段{i} " + "内容" * 100 for i in range(6)]  # 每段 ~203 字
        text = "# T\n\n" + "\n\n".join(paras) + "\n"
        _, _, chunks = chunk_document(text, target=500, hard=1200)
        self.assertGreater(len(chunks), 1)
        for start, body in chunks:
            self.assertTrue(body.startswith("段"), body[:10])
            self.assertGreater(start, 1)
        # 拼回去段落齐全
        joined = "\n\n".join(b for _, b in chunks)
        for p in paras:
            self.assertIn(p, joined)

    def test_hard_limit_splits_long_paragraph_by_sentence(self) -> None:
        long_para = "。".join("句子" * 30 for _ in range(20)) + "。"
        _, _, chunks = chunk_document("# T\n\n" + long_para, target=300, hard=400)
        self.assertGreater(len(chunks), 1)
        for _, body in chunks:
            self.assertLessEqual(len(body), 400)

    def test_no_title_returns_empty_title(self) -> None:
        title, meta, chunks = chunk_document("正文而已\n")
        self.assertEqual(title, "")
        self.assertEqual(meta, "")
        self.assertEqual(chunks[0], (1, "正文而已"))

    def test_subheading_starts_new_chunk(self) -> None:
        text = "# T\n\n## 数学\n\n大题写步骤。\n\n## 英语\n\n作文先列提纲。\n"
        _, _, chunks = chunk_document(text, target=10_000)
        self.assertEqual(len(chunks), 2)
        self.assertTrue(chunks[0][1].startswith("## 数学"))
        self.assertIn("大题写步骤", chunks[0][1])
        self.assertTrue(chunks[1][1].startswith("## 英语"))
        self.assertEqual(chunks[1][0], 7)


class SearchTest(unittest.TestCase):
    def setUp(self) -> None:
        study_index.invalidate_cache()
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        math_dir = self.root / "数学"
        math_dir.mkdir()
        (math_dir / "极限-01.md").write_text(
            "# 极限（1/2）\n\n> 来源：gs.pdf · 第 1-3 页\n\n"
            "函数的极限定义。\n\n"
            "洛必达法则：当分子分母同趋于零或同趋于无穷时，可以对分子分母分别求导。"
            "使用条件是导数之比的极限存在或为无穷。\n\n"
            "函数的连续性。函数在一点连续。\n",
            encoding="utf-8",
        )
        (math_dir / "导数-01.md").write_text(
            "# 导数\n\n> 来源：gs.pdf · 第 20-25 页\n\n"
            "函数的导数定义。函数的求导法则。函数的高阶导数。函数的微分。\n",
            encoding="utf-8",
        )
        eng = self.root / "英语"
        eng.mkdir()
        (eng / "写作.md").write_text(
            "# 写作\n\n作文三段式：开头点题，中间展开，结尾总结。\n", encoding="utf-8"
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()
        study_index.invalidate_cache()

    def test_ranks_topical_chunk_first_not_high_frequency_file(self) -> None:
        # 「函数」在导数文件里出现 4 次，但问的是洛必达
        hits = search("洛必达法则 使用条件", root=self.root)
        self.assertTrue(hits)
        self.assertEqual(hits[0].chunk.relative_path, "数学/极限-01.md")
        self.assertIn("洛必达", hits[0].chunk.text)
        self.assertEqual(hits[0].chunk.meta, "来源：gs.pdf · 第 1-3 页")

    def test_subject_filter(self) -> None:
        self.assertEqual(search("函数", root=self.root, subject="英语"), [])
        hits = search("作文", root=self.root, subject="英语")
        self.assertEqual([h.chunk.relative_path for h in hits], ["英语/写作.md"])

    def test_no_hit_and_empty_query(self) -> None:
        self.assertEqual(search("量子纠缠", root=self.root), [])
        self.assertEqual(search("什么", root=self.root), [])
        self.assertEqual(search("函数", root=self.root / "nope"), [])

    def test_cache_reuses_until_files_change(self) -> None:
        first = study_index.load_chunks(self.root)
        self.assertIs(study_index.load_chunks(self.root), first)
        new = self.root / "数学" / "积分.md"
        new.write_text("# 积分\n\n定积分的定义。\n", encoding="utf-8")
        # 保证签名(mtime/size)确实不同——size 已不同,不依赖 mtime 精度
        second = study_index.load_chunks(self.root)
        self.assertIsNot(second, first)
        self.assertTrue(any(c.title == "积分" for c in second))

    def test_format_hits_has_path_line_and_meta(self) -> None:
        hits = search("洛必达", root=self.root)
        text = study_index.format_hits(hits)
        self.assertIn("study/数学/极限-01.md:", text)
        self.assertIn("《极限（1/2）》", text)
        self.assertIn("第 1-3 页", text)


class SearchStudyToolTest(unittest.TestCase):
    def setUp(self) -> None:
        study_index.invalidate_cache()
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        from personai.tools.policy import ToolsConfig

        self.cfg = ToolsConfig(
            workspace_root=self.root,
            allowed_paths=["study/"],
            denied_paths=["venv/"],
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()
        study_index.invalidate_cache()

    def test_missing_dir_is_error_with_hint(self) -> None:
        from personai.tools.builtin import tool_search_study

        result = tool_search_study({"query": "x"}, config=self.cfg)
        self.assertFalse(result.ok)
        self.assertIn("study/", result.error)

    def test_empty_dir_tells_user_to_ingest(self) -> None:
        from personai.tools.builtin import tool_search_study

        (self.root / "study").mkdir()
        result = tool_search_study({"query": "极限"}, config=self.cfg)
        self.assertTrue(result.ok)
        self.assertIn("study_ingest", result.content)

    def test_hit_includes_read_file_hint(self) -> None:
        from personai.tools.builtin import tool_search_study

        d = self.root / "study" / "数学"
        d.mkdir(parents=True)
        (d / "a.md").write_text("# 极限\n\n> 来源：a.pdf · 第 2 页\n\n极限的定义。\n", encoding="utf-8")
        result = tool_search_study({"query": "极限 定义", "subject": "数学"}, config=self.cfg)
        self.assertTrue(result.ok, result.error)
        self.assertIn("read_file", result.content)
        self.assertIn("study/数学/a.md:5", result.content)
        self.assertIn("第 2 页", result.content)

    def test_sandbox_blocks_when_not_allowed(self) -> None:
        from personai.tools.builtin import tool_search_study
        from personai.tools.policy import ToolsConfig

        (self.root / "study").mkdir()
        cfg = ToolsConfig(workspace_root=self.root, allowed_paths=["personai/"], denied_paths=[])
        result = tool_search_study({"query": "x"}, config=cfg)
        self.assertFalse(result.ok)
        self.assertIn("allowedPaths", result.error)


if __name__ == "__main__":
    unittest.main()

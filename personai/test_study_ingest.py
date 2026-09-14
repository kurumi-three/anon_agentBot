"""tools/study_ingest.py 命令行壳的切分与命名逻辑。

核心函数已迁到 personai/study_ingest.py（另有 test_study_ingest_core），
这里保留原有用例，同时验证 tools/ 下的壳仍然把它们导出——外部脚本可能
直接 import 这些名字。
"""
from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_SPEC = importlib.util.spec_from_file_location(
    "study_ingest", _ROOT / "tools" / "study_ingest.py"
)
assert _SPEC and _SPEC.loader
study_ingest = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(study_ingest)


class SafeStemTests(unittest.TestCase):
    def test_keeps_chinese_and_spaces(self) -> None:
        self.assertEqual(study_ingest._safe_stem("高等数学 第一章"), "高等数学 第一章")

    def test_strips_filesystem_unsafe_chars(self) -> None:
        self.assertEqual(study_ingest._safe_stem('a<b>c:d"e/f\\g|h?i*j'), "a_b_c_d_e_f_g_h_i_j")

    def test_strips_control_chars(self) -> None:
        self.assertEqual(study_ingest._safe_stem("bad\x00name\x1f"), "bad_name_")

    def test_empty_and_dots_fall_back(self) -> None:
        self.assertEqual(study_ingest._safe_stem(""), "untitled")
        self.assertEqual(study_ingest._safe_stem("..."), "untitled")

    def test_truncates_long_names(self) -> None:
        self.assertLessEqual(len(study_ingest._safe_stem("长" * 200)), 80)


class ChunkPagesTests(unittest.TestCase):
    def test_single_chunk_when_under_limit(self) -> None:
        pages = ["第一页内容", "第二页内容"]
        self.assertEqual(
            study_ingest._chunk_pages(pages, 10_000),
            [(1, 2, "第一页内容\n\n第二页内容")],
        )

    def test_splits_when_over_limit(self) -> None:
        pages = ["a" * 100, "b" * 100, "c" * 100]
        chunks = study_ingest._chunk_pages(pages, 150)
        self.assertEqual(len(chunks), 2)
        self.assertEqual(chunks[0][:2], (1, 2))
        self.assertEqual(chunks[1][:2], (3, 3))

    def test_never_splits_a_page_in_the_middle(self) -> None:
        """切分按页边界走,否则页码标注会说谎。"""
        pages = ["x" * 500, "y" * 500]
        chunks = study_ingest._chunk_pages(pages, 100)
        for start, end, body in chunks:
            self.assertEqual(start, end, "每片应当只含整页")
            self.assertTrue(body.startswith("x") or body.startswith("y"))

    def test_blank_pages_are_skipped(self) -> None:
        chunks = study_ingest._chunk_pages(["", "   ", "有内容"], 10_000)
        self.assertEqual(len(chunks), 1)
        self.assertEqual(chunks[0][2], "有内容")

    def test_empty_input_gives_no_chunks(self) -> None:
        self.assertEqual(study_ingest._chunk_pages([], 1000), [])
        self.assertEqual(study_ingest._chunk_pages(["", ""], 1000), [])

    def test_page_numbers_are_1_based_and_track_original_index(self) -> None:
        # 跳过空页后,页码仍要对应 PDF 里的真实页号
        pages = ["内容一", "", "内容三"]
        chunks = study_ingest._chunk_pages(pages, 10_000)
        self.assertEqual(chunks[0][0], 1)
        self.assertEqual(chunks[0][1], 3, "末页页码按原始页数,不按非空页数")


class CollectTests(unittest.TestCase):
    def test_collects_pdf_and_markdown_only(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.pdf").write_text("x", encoding="utf-8")
            (root / "b.md").write_text("x", encoding="utf-8")
            (root / "c.markdown").write_text("x", encoding="utf-8")
            (root / "d.txt").write_text("x", encoding="utf-8")
            (root / "e.docx").write_text("x", encoding="utf-8")
            got = {p.name for p in study_ingest._collect(root)}
        self.assertEqual(got, {"a.pdf", "b.md", "c.markdown"})

    def test_single_file(self) -> None:
        with __import__("tempfile").TemporaryDirectory() as tmp:
            f = Path(tmp) / "x.pdf"
            f.write_text("x", encoding="utf-8")
            self.assertEqual(study_ingest._collect(f), [f])

    def test_missing_path_gives_nothing(self) -> None:
        self.assertEqual(study_ingest._collect(Path("no/such/path")), [])


class WriteNoteTests(unittest.TestCase):
    def test_single_note_has_no_index_suffix(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            path = study_ingest._write_note(
                out, "高数", 1, 1, "正文", "src.pdf", "第 1-2 页", dry_run=False
            )
            self.assertEqual(path.name, "高数.md")
            text = path.read_text("utf-8")
        self.assertIn("# 高数", text)
        self.assertIn("src.pdf", text)
        self.assertIn("第 1-2 页", text)

    def test_multi_note_is_numbered_and_titled(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            path = study_ingest._write_note(
                out, "高数", 2, 3, "正文", "src.pdf", "", dry_run=False
            )
            self.assertEqual(path.name, "高数-02.md")
            self.assertIn("# 高数（2/3）", path.read_text("utf-8"))

    def test_dry_run_writes_nothing(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            path = study_ingest._write_note(
                out, "高数", 1, 1, "正文", "src.pdf", "", dry_run=True
            )
            self.assertFalse(path.exists())
            self.assertEqual(list(out.iterdir()), [])


if __name__ == "__main__":
    unittest.main()

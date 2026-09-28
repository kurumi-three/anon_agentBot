"""study_ingest 包内核心：切分、命名、目录安全、批量转换与报告。

真实 PDF 的抽取由 pypdf 负责，这里用 patch 替换 _pdf_pages 造页文本。
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from personai import study_ingest


class SafeDirNameTests(unittest.TestCase):
    def test_keeps_chinese(self) -> None:
        self.assertEqual(study_ingest._safe_dir_name("数学"), "数学")

    def test_blocks_traversal_and_separators(self) -> None:
        name = study_ingest._safe_dir_name("../../etc")
        self.assertNotIn("..", name)
        self.assertNotIn("/", name)
        self.assertNotIn("\\", study_ingest._safe_dir_name("a\\b"))

    def test_empty_falls_back(self) -> None:
        self.assertEqual(study_ingest._safe_dir_name(""), "未分类")
        self.assertEqual(study_ingest._safe_dir_name("..."), "未分类")


class IngestPathsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.src = self.root / "src"
        self.src.mkdir()
        self.out = self.root / "study"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_writes_under_collection_and_subject(self) -> None:
        (self.src / "笔记.md").write_text("# 笔记\n\n## 一\n正文一\n\n## 二\n正文二\n", encoding="utf-8")
        report = study_ingest.ingest_paths([self.src], subject="数学", out_root=self.out)
        self.assertTrue(report.ok)
        self.assertEqual(report.out_dir, self.out / "专升本" / "数学")
        self.assertEqual(report.converted, [("笔记.md", 3)])
        self.assertEqual(report.failed, [])
        self.assertTrue(all(p.exists() for p in report.notes))
        self.assertTrue(all(p.parent == report.out_dir for p in report.notes))

    def test_pdf_pages_become_notes_with_page_ranges(self) -> None:
        (self.src / "高数.pdf").write_bytes(b"%PDF-fake")
        pages = ["a" * 100, "b" * 100, "c" * 100]
        with patch.object(study_ingest, "_pdf_pages", return_value=(pages, "")), \
                patch.object(study_ingest, "find_mineru_command", return_value=None):
            report = study_ingest.ingest_paths(
                [self.src / "高数.pdf"], subject="数学", out_root=self.out, max_chars=150
            )
        self.assertEqual(report.converted, [("高数.pdf", 2)])
        self.assertEqual(report.engines, {"高数.pdf": "pypdf"})
        self.assertTrue(report.used_pypdf_for_pdf)
        first = report.notes[0].read_text("utf-8")
        self.assertIn("来源：高数.pdf", first)
        self.assertIn("第 1-2 页", first)
        self.assertIn("引擎：pypdf", first)

    def test_scanned_pdf_reported_not_raised(self) -> None:
        (self.src / "扫描.pdf").write_bytes(b"%PDF-fake")
        (self.src / "好的.md").write_text("# 好\n正文\n", encoding="utf-8")
        with patch.object(study_ingest, "_pdf_pages", return_value=(["", ""], "")), \
                patch.object(study_ingest, "find_mineru_command", return_value=None):
            report = study_ingest.ingest_paths([self.src], subject="英语", out_root=self.out)
        self.assertEqual([n for n, _ in report.converted], ["好的.md"])
        self.assertEqual(len(report.failed), 1)
        self.assertEqual(report.failed[0][0], "扫描.pdf")
        self.assertIn("OCR", report.failed[0][1])

    def test_no_supported_files_gives_empty_report(self) -> None:
        (self.src / "x.txt").write_text("x", encoding="utf-8")
        report = study_ingest.ingest_paths([self.src], subject="数学", out_root=self.out)
        self.assertFalse(report.ok)
        self.assertEqual(report.converted, [])
        self.assertEqual(report.failed, [])
        self.assertFalse(self.out.exists())

    def test_dry_run_writes_nothing(self) -> None:
        (self.src / "a.md").write_text("# a\n正文\n", encoding="utf-8")
        report = study_ingest.ingest_paths([self.src], subject="数学", out_root=self.out, dry_run=True)
        self.assertEqual(report.converted, [("a.md", 1)])
        self.assertFalse(self.out.exists())

    def test_subject_cannot_escape_out_root(self) -> None:
        (self.src / "a.md").write_text("# a\n正文\n", encoding="utf-8")
        report = study_ingest.ingest_paths(
            [self.src], subject="../../evil", collection="../up", out_root=self.out
        )
        self.assertTrue(report.out_dir.resolve().is_relative_to(self.out.resolve()))

    def test_invalidates_search_index_cache(self) -> None:
        from personai import study_index

        (self.src / "a.md").write_text("# a\n正文\n", encoding="utf-8")
        with patch.object(study_index, "invalidate_cache") as inv:
            study_ingest.ingest_paths([self.src], subject="数学", out_root=self.out)
        inv.assert_called_once()


class MinerUEngineTests(unittest.TestCase):
    """MinerU 引擎：content_list 重组、引擎选择、失败回退。不真的跑 mineru。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.src = self.root / "src"
        self.src.mkdir()
        (self.src / "高数.pdf").write_bytes(b"%PDF-fake")
        self.out = self.root / "study"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_content_list_groups_by_page_and_renders_types(self) -> None:
        blocks = [
            {"type": "header", "text": "把热爱做到极致", "page_idx": 0},
            {"type": "text", "text": "一、选择题", "text_level": 1, "page_idx": 0},
            {"type": "text", "text": "已知函数", "page_idx": 0},
            {"type": "equation", "text": "$$\nf(x)=x^2\n$$", "text_format": "latex", "page_idx": 0},
            {"type": "page_number", "text": "1", "page_idx": 0},
            {"type": "list", "list_items": ["A. 1", "B. 2"], "page_idx": 2},
            {"type": "table", "table_body": "<table><tr><td>x</td><td>y</td></tr></table>", "page_idx": 2},
            {"type": "image", "img_path": "images/a.jpg", "image_caption": ["图 1"], "page_idx": 2},
        ]
        pages = study_ingest.content_list_to_pages(blocks)
        self.assertEqual(len(pages), 3)
        self.assertIn("# 一、选择题", pages[0])
        self.assertIn("$$\nf(x)=x^2\n$$", pages[0])
        self.assertNotIn("把热爱做到极致", pages[0])
        self.assertNotIn("\n1\n", pages[0])
        self.assertEqual(pages[1], "")  # 中间空页保留,页码才对得上
        self.assertIn("- A. 1\n- B. 2", pages[2])
        self.assertIn("| x | y |", pages[2])
        self.assertIn("[图] 图 1", pages[2])

    def test_auto_prefers_mineru_when_installed(self) -> None:
        cfg = study_ingest.StudyConfig()
        with patch.object(study_ingest, "find_mineru_command", return_value="C:/x/mineru.exe"):
            self.assertEqual(study_ingest.resolve_engine("auto", cfg), ("mineru", "C:/x/mineru.exe"))
        with patch.object(study_ingest, "find_mineru_command", return_value=None):
            self.assertEqual(study_ingest.resolve_engine("auto", cfg), ("pypdf", None))

    def test_forced_mineru_without_install_is_error(self) -> None:
        cfg = study_ingest.StudyConfig()
        with patch.object(study_ingest, "find_mineru_command", return_value=None):
            with self.assertRaises(RuntimeError):
                study_ingest.resolve_engine("mineru", cfg)
            report = study_ingest.ingest_paths(
                [self.src], subject="数学", out_root=self.out, engine="mineru"
            )
        self.assertEqual(report.converted, [])
        self.assertEqual(report.failed[0][0], "高数.pdf")
        self.assertIn("MinerU", report.failed[0][1])

    def test_forced_pypdf_ignores_mineru(self) -> None:
        cfg = study_ingest.StudyConfig()
        with patch.object(study_ingest, "find_mineru_command", return_value="C:/x/mineru.exe"):
            self.assertEqual(study_ingest.resolve_engine("pypdf", cfg), ("pypdf", None))

    def test_config_engine_and_command_override(self) -> None:
        cfg = study_ingest.load_study_config(
            {"study": {"pdfEngine": "pypdf", "mineruCommand": "D:/tools/mineru.exe",
                       "mineruBackend": "hybrid-engine", "mineruTimeoutSeconds": 10}}
        )
        self.assertEqual(cfg.engine, "pypdf")
        self.assertEqual(cfg.mineru_command, "D:/tools/mineru.exe")
        self.assertEqual(cfg.mineru_backend, "hybrid-engine")
        self.assertEqual(cfg.mineru_timeout_seconds, 60.0)  # 下限
        self.assertEqual(study_ingest.load_study_config({"study": {"pdfEngine": "bogus"}}).engine, "auto")

    def test_mineru_success_writes_engine_tag(self) -> None:
        pages = ["# 一、选择题\n\n$$f(x)=x^2$$", "第二页"]
        with patch.object(study_ingest, "find_mineru_command", return_value="C:/x/mineru.exe"), \
                patch.object(study_ingest, "_pdf_pages_mineru", return_value=(pages, "")) as run, \
                patch.object(study_ingest, "_pdf_pages") as pypdf:
            report = study_ingest.ingest_paths([self.src], subject="数学", out_root=self.out)
        run.assert_called_once()
        pypdf.assert_not_called()
        self.assertEqual(report.engines, {"高数.pdf": "mineru"})
        self.assertFalse(report.used_pypdf_for_pdf)
        self.assertEqual(report.warnings, [])
        text = report.notes[0].read_text("utf-8")
        self.assertIn("引擎：MinerU", text)
        self.assertIn("$$f(x)=x^2$$", text)

    def test_mineru_failure_falls_back_to_pypdf_with_warning(self) -> None:
        with patch.object(study_ingest, "find_mineru_command", return_value="C:/x/mineru.exe"), \
                patch.object(study_ingest, "_pdf_pages_mineru", side_effect=RuntimeError("退出码 1")), \
                patch.object(study_ingest, "_pdf_pages", return_value=(["文字层"], "")):
            report = study_ingest.ingest_paths([self.src], subject="数学", out_root=self.out)
        self.assertEqual(report.engines, {"高数.pdf": "pypdf"})
        self.assertEqual(len(report.warnings), 1)
        self.assertIn("回退 pypdf", report.warnings[0])
        self.assertIn("引擎：pypdf", report.notes[0].read_text("utf-8"))

    def test_mineru_timeout_falls_back(self) -> None:
        import subprocess

        with patch.object(study_ingest, "find_mineru_command", return_value="C:/x/mineru.exe"), \
                patch.object(study_ingest, "_pdf_pages_mineru",
                             side_effect=subprocess.TimeoutExpired("mineru", 1)), \
                patch.object(study_ingest, "_pdf_pages", return_value=(["文字层"], "")):
            report = study_ingest.ingest_paths([self.src], subject="数学", out_root=self.out)
        self.assertEqual(report.engines, {"高数.pdf": "pypdf"})
        self.assertIn("超时", report.warnings[0])

    def test_find_command_prefers_config_then_venv(self) -> None:
        exe = self.root / "venv-mineru" / "Scripts" / "mineru.exe"
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"")
        with patch.object(study_ingest, "get_app_root", return_value=self.root), \
                patch.object(study_ingest.os, "name", "nt"):
            found = study_ingest.find_mineru_command(study_ingest.StudyConfig())
        self.assertEqual(Path(found), exe)
        custom = self.root / "custom.exe"
        custom.write_bytes(b"")
        self.assertEqual(
            study_ingest.find_mineru_command(study_ingest.StudyConfig(mineru_command=str(custom))),
            str(custom),
        )
        self.assertIsNone(
            study_ingest.find_mineru_command(study_ingest.StudyConfig(mineru_command="no-such-mineru-xyz"))
        )

    def test_run_mineru_builds_pipeline_args(self) -> None:
        cfg = study_ingest.StudyConfig(mineru_backend="pipeline", mineru_lang="ch")
        with patch.object(study_ingest.subprocess, "run") as run:
            run.return_value.returncode = 0
            run.return_value.stderr = ""
            run.return_value.stdout = ""
            study_ingest._run_mineru(Path("a.pdf"), Path("out"), "mineru", cfg)
        args = run.call_args[0][0]
        self.assertEqual(args[0], "mineru")
        self.assertIn("-b", args)
        self.assertEqual(args[args.index("-b") + 1], "pipeline")
        self.assertEqual(args[args.index("-l") + 1], "ch")
        env = run.call_args[1]["env"]
        self.assertEqual(env.get("MINERU_MODEL_SOURCE"), "modelscope")
        self.assertIn("127.0.0.1", env.get("NO_PROXY", ""))
        self.assertIn("localhost", env.get("no_proxy", ""))

    def test_mineru_env_mirrors_system_proxy_but_bypasses_loopback(self) -> None:
        # Windows 系统代理会把 127.0.0.1 也劫走(实测 502),必须放行本机
        with patch.dict(study_ingest.os.environ, {"NO_PROXY": "example.com"}, clear=False), \
                patch("urllib.request.getproxies", return_value={"http": "127.0.0.1:7897", "https": "127.0.0.1:7897"}):
            env = study_ingest._mineru_env()
        self.assertEqual(env["HTTP_PROXY"], "http://127.0.0.1:7897")
        self.assertEqual(env["HTTPS_PROXY"], "http://127.0.0.1:7897")
        self.assertEqual(env["NO_PROXY"], "example.com,127.0.0.1,localhost")

    def test_mineru_env_keeps_explicit_proxy_env(self) -> None:
        # Windows 的 os.environ 键不分大小写(存成大写),按小写比对
        with patch.dict(study_ingest.os.environ, {"http_proxy": "http://corp:1"}, clear=False), \
                patch("urllib.request.getproxies", return_value={"http": "127.0.0.1:7897"}):
            env = study_ingest._mineru_env()
        lowered = {k.lower(): v for k, v in env.items()}
        self.assertEqual(lowered["http_proxy"], "http://corp:1")
        self.assertEqual(sum(1 for k in env if k.lower() == "http_proxy"), 1)

    def test_run_mineru_error_line_with_no_output_raises(self) -> None:
        cfg = study_ingest.StudyConfig()
        with tempfile.TemporaryDirectory() as tmp, patch.object(study_ingest.subprocess, "run") as run:
            run.return_value.returncode = 0
            run.return_value.stderr = ""
            run.return_value.stdout = "Started local mineru-api\nError: Timed out waiting for local mineru-api\n"
            with self.assertRaises(RuntimeError) as ctx:
                study_ingest._run_mineru(Path("a.pdf"), Path(tmp), "mineru", cfg)
        self.assertIn("Timed out", str(ctx.exception))

    def test_run_mineru_nonzero_exit_raises_with_tail(self) -> None:
        cfg = study_ingest.StudyConfig()
        with patch.object(study_ingest.subprocess, "run") as run:
            run.return_value.returncode = 1
            run.return_value.stderr = "line1\nCUDA out of memory\n"
            run.return_value.stdout = ""
            with self.assertRaises(RuntimeError) as ctx:
                study_ingest._run_mineru(Path("a.pdf"), Path("out"), "mineru", cfg)
        self.assertIn("CUDA out of memory", str(ctx.exception))


class ImportToolTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.src = self.root / "资料"
        self.src.mkdir()
        (self.src / "a.md").write_text("# a\n正文\n", encoding="utf-8")
        self.app_root = self.root / "app"
        self.app_root.mkdir()
        self._patch = patch.object(study_ingest, "get_app_root", return_value=self.app_root)
        self._patch.start()

    def tearDown(self) -> None:
        self._patch.stop()
        self._tmp.cleanup()

    def test_requires_path_and_subject(self) -> None:
        from personai.tools.builtin import tool_import_study_material

        self.assertFalse(tool_import_study_material({"subject": "数学"}).ok)
        r = tool_import_study_material({"path": str(self.src)})
        self.assertFalse(r.ok)
        self.assertIn("subject", r.error)

    def test_missing_path_is_error(self) -> None:
        from personai.tools.builtin import tool_import_study_material

        r = tool_import_study_material({"path": str(self.root / "nope"), "subject": "数学"})
        self.assertFalse(r.ok)
        self.assertIn("找不到", r.error)

    def test_imports_into_app_study_dir(self) -> None:
        from personai.tools.builtin import tool_import_study_material

        r = tool_import_study_material({"path": f'"{self.src}"', "subject": "数学"})
        self.assertTrue(r.ok, r.error)
        self.assertIn("study/专升本/数学/", r.content)
        self.assertIn("a.md → 1 篇", r.content)
        self.assertIn("search_study", r.content)
        self.assertTrue((self.app_root / "study" / "专升本" / "数学" / "a.md").exists())

    def test_pypdf_fallback_is_flagged_in_tool_output(self) -> None:
        from personai.tools.builtin import tool_import_study_material

        (self.src / "b.pdf").write_bytes(b"%PDF-fake")
        with patch.object(study_ingest, "find_mineru_command", return_value=None), \
                patch.object(study_ingest, "_pdf_pages", return_value=(["文字"], "")):
            r = tool_import_study_material({"path": str(self.src), "subject": "数学"})
        self.assertTrue(r.ok, r.error)
        self.assertIn("b.pdf → 1 篇（引擎 pypdf）", r.content)
        self.assertIn("setup_mineru", r.content)

    def test_registered_with_confirmation(self) -> None:
        from personai.tools.builtin import register_builtin_tools
        from personai.tools.policy import ToolsConfig
        from personai.tools.registry import ToolRegistry

        reg = ToolRegistry()
        register_builtin_tools(reg, config=ToolsConfig(workspace_root=self.app_root))
        spec = reg.get("import_study_material")
        self.assertIsNotNone(spec)
        self.assertTrue(spec.requires_confirmation)
        self.assertIsNotNone(reg.get("search_study"))

    def test_confirm_question_names_file_and_subject(self) -> None:
        from personai.tools.voice_confirm import build_confirm_question

        q = build_confirm_question(
            {"action": {"name": "import_study_material",
                        "arguments": {"path": "D:/资料/高数.pdf", "subject": "数学"}}}
        )
        self.assertIn("高数.pdf", q)
        self.assertIn("数学", q)
        self.assertTrue(q.endswith("可以吗？"))


class DropHelpersTests(unittest.TestCase):
    """chat_panel 的拖拽纯函数：不实例化面板。"""

    def test_dropped_paths_filters_by_suffix_and_dir(self) -> None:
        import os

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QUrl

        from personai.desktop.chat_panel import dropped_study_paths

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "a.pdf").write_bytes(b"x")
            (d / "b.txt").write_text("x")
            (d / "sub").mkdir()
            urls = [
                QUrl.fromLocalFile(str(d / "a.pdf")),
                QUrl.fromLocalFile(str(d / "b.txt")),
                QUrl.fromLocalFile(str(d / "sub")),
                QUrl("https://example.com/x.pdf"),
            ]
            got = dropped_study_paths(urls)
        self.assertEqual([Path(p).name for p in got], ["a.pdf", "sub"])

    def test_import_prompt_marks_subject_placeholder(self) -> None:
        from personai.desktop.chat_panel import build_import_prompt

        text, start, length = build_import_prompt(["C:/x/a.pdf", "C:/x/b.pdf"])
        self.assertEqual(text[start : start + length], "？")
        self.assertIn("C:/x/a.pdf\nC:/x/b.pdf", text)
        self.assertTrue(text.startswith("把这些资料导入学习库"))


if __name__ == "__main__":
    unittest.main()

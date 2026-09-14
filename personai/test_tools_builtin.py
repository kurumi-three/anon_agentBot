from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from personai.tools.builtin import (
    tool_list_files,
    tool_read_file,
    tool_search_workspace,
)
from personai.tools.policy import ToolsConfig


class BuiltinToolsTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "personai").mkdir()
        (self.root / "personai" / "a.py").write_text(
            "def hello():\n    return 'world'\n",
            encoding="utf-8",
        )
        (self.root / "personai" / "b.py").write_text(
            "value = 42\n",
            encoding="utf-8",
        )
        self.cfg = ToolsConfig(
            enabled=True,
            workspace_root=self.root,
            allowed_paths=["personai/"],
            denied_paths=["venv/"],
            max_file_bytes=50_000,
            max_search_hits=20,
            max_list_entries=50,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_read_file_with_line_numbers(self) -> None:
        result = tool_read_file({"path": "personai/a.py", "max_lines": 10}, config=self.cfg)
        self.assertTrue(result.ok)
        self.assertIn("def hello", result.content)
        self.assertIn("1|", result.content.replace(" ", ""))

    def test_read_denied_path(self) -> None:
        result = tool_read_file({"path": "venv/x.py"}, config=self.cfg)
        self.assertFalse(result.ok)

    def test_list_files(self) -> None:
        result = tool_list_files({"path": "personai", "glob": "*.py"}, config=self.cfg)
        self.assertTrue(result.ok)
        self.assertIn("a.py", result.content)
        self.assertIn("b.py", result.content)

    def test_search_workspace(self) -> None:
        result = tool_search_workspace(
            {"query": "hello", "path": "personai"},
            config=self.cfg,
        )
        self.assertTrue(result.ok)
        self.assertIn("a.py", result.content)

    def test_search_workspace_ranks_by_matched_terms_and_caps_per_file(self) -> None:
        (self.root / "personai" / "aaa.py").write_text(
            "\n".join(f"alpha line {i}" for i in range(30)) + "\n", encoding="utf-8"
        )
        (self.root / "personai" / "zzz.py").write_text(
            "alpha and beta together\nbeta alone\n", encoding="utf-8"
        )
        result = tool_search_workspace(
            {"query": "alpha beta", "path": "personai", "max_hits": 10},
            config=self.cfg,
        )
        self.assertTrue(result.ok)
        lines = [l for l in result.content.splitlines() if ": " in l and l.split(":")[0].endswith(".py")]
        # 命中两个词的 zzz.py 排在只命中 alpha 的 aaa.py 前面
        self.assertTrue(lines[0].startswith("personai/zzz.py:1:"), lines)
        # aaa.py 有 30 行命中,默认每文件只给 3 行,不会吃光名额
        aaa_lines = [l for l in lines if l.startswith("personai/aaa.py")]
        self.assertEqual(len(aaa_lines), 3)

    def test_search_workspace_no_match(self) -> None:
        result = tool_search_workspace({"query": "nothing-here"}, config=self.cfg)
        self.assertTrue(result.ok)
        self.assertIn("no matches", result.content)


if __name__ == "__main__":
    unittest.main()


class SystemStatusToolTest(unittest.TestCase):
    """get_system_status:桌宠「今天几号/电脑什么状态」的数据源。"""

    def test_returns_today_and_weekday(self) -> None:
        from datetime import datetime

        from personai.tools.builtin import tool_get_system_status

        result = tool_get_system_status({})
        self.assertTrue(result.ok, result.error)
        self.assertIn(datetime.now().strftime("%Y-%m-%d"), result.content)
        self.assertIn("星期", result.content)
        self.assertIn("系统：", result.content)

    def test_degrades_without_psutil(self) -> None:
        import sys
        from unittest.mock import patch

        from personai.tools.builtin import tool_get_system_status

        with patch.dict(sys.modules, {"psutil": None}):
            result = tool_get_system_status({})
        self.assertTrue(result.ok)
        self.assertIn("当前时间", result.content)
        self.assertIn("psutil 未安装", result.content)

    def test_registered_in_default_registry(self) -> None:
        from personai.tools.registry import (
            get_default_registry,
            reset_default_registry_for_tests,
        )

        reset_default_registry_for_tests()
        try:
            names = {spec.name for spec in get_default_registry().list_specs()}
        finally:
            reset_default_registry_for_tests()
        self.assertIn("get_system_status", names)

    def test_no_process_list_in_output(self) -> None:
        # 隐私约束:进程列表不进 LLM 上下文
        from personai.tools.builtin import tool_get_system_status

        result = tool_get_system_status({})
        self.assertNotIn("pid", result.content.lower())
        self.assertNotIn("进程", result.content)


class CurrentTimeSectionTest(unittest.TestCase):
    """system 提示词常驻注入当前时间——「今天几号」不必调工具。"""

    def test_contains_today(self) -> None:
        from datetime import datetime

        from personai.prompt_builder import current_time_section

        text = current_time_section()
        self.assertIn("[当前时间]", text)
        self.assertIn(datetime.now().strftime("%Y-%m-%d"), text)
        self.assertIn("星期", text)

    def test_injected_into_system_prompt(self) -> None:
        import os
        from datetime import datetime

        from personai.prompt_builder import build_system_prompt

        old = os.environ.get("PERSONAI_DATA_DIR")
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["PERSONAI_DATA_DIR"] = tmp
            try:
                prompt = build_system_prompt("default", "今天几号")
            finally:
                if old is None:
                    os.environ.pop("PERSONAI_DATA_DIR", None)
                else:
                    os.environ["PERSONAI_DATA_DIR"] = old
        self.assertIn(datetime.now().strftime("%Y-%m-%d"), prompt)

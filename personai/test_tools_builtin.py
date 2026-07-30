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


if __name__ == "__main__":
    unittest.main()

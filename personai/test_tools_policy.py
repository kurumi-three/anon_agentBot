from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from personai.tools.policy import (
    PathSandboxError,
    ToolsConfig,
    load_tools_config,
    resolve_in_workspace,
)


class ToolsPolicyTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "personai").mkdir()
        (self.root / "personai" / "hello.py").write_text("print('hi')\n", encoding="utf-8")
        (self.root / "venv").mkdir()
        (self.root / "venv" / "secret.py").write_text("x=1\n", encoding="utf-8")
        (self.root / ".personai").mkdir()
        (self.root / ".personai" / "model-providers.json").write_text("[]", encoding="utf-8")
        (self.root / "knowledge").mkdir()
        (self.root / "knowledge" / "note.md").write_text("# note\nhello\n", encoding="utf-8")

        self.cfg = ToolsConfig(
            enabled=True,
            workspace_root=self.root,
            allowed_paths=["personai/", "knowledge/"],
            denied_paths=["venv/", ".personai/model-providers.json"],
            max_file_bytes=50_000,
            max_search_hits=10,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_allows_personai_file(self) -> None:
        path = resolve_in_workspace("personai/hello.py", self.cfg, must_exist=True)
        self.assertTrue(path.is_file())

    def test_blocks_path_escape(self) -> None:
        with self.assertRaises(PathSandboxError):
            resolve_in_workspace("../outside.txt", self.cfg)

    def test_blocks_denied_venv(self) -> None:
        with self.assertRaises(PathSandboxError):
            resolve_in_workspace("venv/secret.py", self.cfg)

    def test_blocks_provider_secrets(self) -> None:
        with self.assertRaises(PathSandboxError):
            resolve_in_workspace(".personai/model-providers.json", self.cfg)

    def test_blocks_outside_allowed_paths(self) -> None:
        (self.root / "other.txt").write_text("x", encoding="utf-8")
        with self.assertRaises(PathSandboxError):
            resolve_in_workspace("other.txt", self.cfg)

    def test_load_tools_config_defaults(self) -> None:
        cfg = load_tools_config({})
        self.assertTrue(cfg.enabled)
        self.assertGreaterEqual(cfg.max_rounds, 1)


if __name__ == "__main__":
    unittest.main()

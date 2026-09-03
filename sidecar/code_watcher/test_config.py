"""Code watcher config and output path tests."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from sidecar.code_watcher.config import DEFAULT_CONFIG, get_code_watcher_config, get_config_path
from sidecar.code_watcher.summary import write_snapshot
from sidecar.code_watcher.watcher import ChangeRecord


class CodeWatcherPathTest(unittest.TestCase):
    def setUp(self) -> None:
        self._old_data_dir = os.environ.get("PERSONAI_DATA_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["PERSONAI_DATA_DIR"] = self._tmp.name
        self.data_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        if self._old_data_dir is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old_data_dir
        self._tmp.cleanup()

    def test_config_path_uses_current_personai_data_dir(self) -> None:
        self.assertEqual(get_config_path(), self.data_dir / "sidecar-config.json")

    def test_load_config_uses_env_set_after_import(self) -> None:
        (self.data_dir / "sidecar-config.json").write_text(
            json.dumps({"code_watcher": {"enabled": False, "max_files": 3}}),
            encoding="utf-8",
        )

        cfg = get_code_watcher_config()

        self.assertFalse(cfg["enabled"])
        self.assertEqual(cfg["max_files"], 3)
        self.assertIn("__pycache__", cfg["ignore_patterns"])
        # IDE 自己不停写的配置目录不是代码变更,默认必须忽略,否则
        # PyCharm 的 workspace.xml 每次保存都会刷一轮快照
        self.assertIn(".idea", cfg["ignore_patterns"])
        self.assertIn("venv", cfg["ignore_patterns"])

    def test_load_config_does_not_mutate_default_config(self) -> None:
        (self.data_dir / "sidecar-config.json").write_text(
            json.dumps(
                {
                    "code_watcher": {
                        "enabled": False,
                        "ignore_patterns": ["custom-only"],
                        "max_files": 3,
                    }
                }
            ),
            encoding="utf-8",
        )

        cfg = get_code_watcher_config()
        cfg["ignore_patterns"].append("runtime-only")

        self.assertFalse(cfg["enabled"])
        self.assertEqual(cfg["ignore_patterns"], ["custom-only", "runtime-only"])
        self.assertTrue(DEFAULT_CONFIG["code_watcher"]["enabled"])
        self.assertEqual(DEFAULT_CONFIG["code_watcher"]["max_files"], 20)
        self.assertIn("__pycache__", DEFAULT_CONFIG["code_watcher"]["ignore_patterns"])
        self.assertNotIn("custom-only", DEFAULT_CONFIG["code_watcher"]["ignore_patterns"])
        self.assertNotIn("runtime-only", DEFAULT_CONFIG["code_watcher"]["ignore_patterns"])

    def test_write_snapshot_uses_env_set_after_import(self) -> None:
        change = ChangeRecord("E:/demo/app.py", "app.py", "modified", old_size=0, new_size=100)

        write_snapshot([change], {"max_files": 20}, project_name="Demo")

        output = self.data_dir / "code-context.json"
        self.assertTrue(output.exists())
        payload = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(payload["projectName"], "Demo")
        self.assertEqual(payload["changedFiles"][0]["relPath"], "app.py")


if __name__ == "__main__":
    unittest.main()

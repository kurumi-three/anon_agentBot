"""Runtime diagnostics behavior tests."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from personai.diagnostics import load_runtime_diagnostics


class RuntimeDiagnosticsTest(unittest.TestCase):
    def setUp(self) -> None:
        self._old_data_dir = os.environ.get("PERSONAI_DATA_DIR")
        self._old_cwd = os.getcwd()
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["PERSONAI_DATA_DIR"] = self._tmp.name
        os.chdir(self._tmp.name)
        self.data_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        os.chdir(self._old_cwd)
        if self._old_data_dir is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old_data_dir
        self._tmp.cleanup()

    def write_json(self, name: str, data) -> None:
        (self.data_dir / name).write_text(
            json.dumps(data, ensure_ascii=False),
            encoding="utf-8",
        )

    def test_reports_defaults_when_no_context_files_exist(self) -> None:
        diag = load_runtime_diagnostics()

        self.assertEqual(diag["data_dir"], str(self.data_dir))
        self.assertTrue(diag["code_watcher"]["enabled"])
        self.assertEqual(diag["code_watcher"]["effective_watch_dirs"], [str(self.data_dir)])
        self.assertFalse(diag["vision_watcher"]["enabled"])
        self.assertFalse(diag["code_watcher"]["context"]["exists"])
        self.assertFalse(diag["vision_watcher"]["context"]["exists"])
        self.assertFalse(diag["code_watcher"]["runtime"]["exists"])
        self.assertIsNone(diag["code_watcher"]["runtime"].get("running"))
        self.assertFalse(diag["vision_watcher"]["runtime"]["exists"])

    def test_reports_active_workspace_and_context_summaries(self) -> None:
        project_dir = self.data_dir / "project"
        project_dir.mkdir()
        self.write_json(
            "workspaces.json",
            {
                "activeId": "demo",
                "workspaces": [
                    {
                        "id": "demo",
                        "name": "Demo",
                        "path": str(project_dir),
                        "createdAt": "2026-01-01T00:00:00.000Z",
                    }
                ],
            },
        )
        self.write_json(
            "sidecar-config.json",
            {
                "code_watcher": {"enabled": True, "watch_dirs": ["E:/unused"]},
                "vision_watcher": {
                    "enabled": True,
                    "interval_seconds": 12,
                    "vision_provider_id": "p1",
                },
            },
        )
        self.write_json(
            "code-context.json",
            {
                "capturedAt": "2026-06-29T00:00:00.000Z",
                "projectName": "Demo",
                "activeFile": "app.py",
                "changedFiles": [{"relPath": "app.py"}],
            },
        )
        self.write_json(
            "vision-context.json",
            {
                "capturedAt": "2026-06-29T00:00:00Z",
                "summary": "IDE is open.",
                "confidence": 0.8,
            },
        )
        self.write_json(
            "runtime-status.json",
            {
                "code_watcher": {
                    "running": True,
                    "watchedDirs": [str(project_dir)],
                    "lastError": None,
                    "updatedAt": "2026-06-29T00:00:01Z",
                },
                "vision_watcher": {
                    "running": True,
                    "paused": False,
                    "lastError": "模型未就绪",
                    "lastErrorAt": "2026-06-29T00:00:01Z",
                    "updatedAt": "2026-06-29T00:00:02Z",
                },
            },
        )

        diag = load_runtime_diagnostics()

        self.assertEqual(diag["active_workspace"]["name"], "Demo")
        self.assertTrue(diag["active_workspace"]["exists"])
        self.assertEqual(diag["code_watcher"]["effective_watch_dirs"], [str(project_dir)])
        self.assertEqual(diag["code_watcher"]["context"]["project_name"], "Demo")
        self.assertEqual(diag["code_watcher"]["context"]["changed_files_count"], 1)
        self.assertTrue(diag["code_watcher"]["runtime"]["running"])
        self.assertEqual(diag["code_watcher"]["runtime"]["watchedDirs"], [str(project_dir)])
        self.assertTrue(diag["vision_watcher"]["enabled"])
        self.assertEqual(diag["vision_watcher"]["interval_seconds"], 12)
        self.assertEqual(diag["vision_watcher"]["vision_provider_id"], "p1")
        self.assertEqual(diag["vision_watcher"]["context"]["summary"], "IDE is open.")
        self.assertTrue(diag["vision_watcher"]["runtime"]["running"])
        self.assertFalse(diag["vision_watcher"]["runtime"]["paused"])
        self.assertEqual(diag["vision_watcher"]["runtime"]["lastError"], "模型未就绪")
        self.assertEqual(diag["vision_watcher"]["runtime"]["last_error_at"], "2026-06-29T00:00:01Z")
        self.assertIsNotNone(diag["vision_watcher"]["runtime"]["last_error_age_seconds"])

    def test_context_json_errors_are_reported(self) -> None:
        (self.data_dir / "code-context.json").write_text("{", encoding="utf-8")
        (self.data_dir / "vision-context.json").write_text("{", encoding="utf-8")

        diag = load_runtime_diagnostics()

        self.assertTrue(diag["code_watcher"]["context"]["exists"])
        self.assertIn("invalid JSON", diag["code_watcher"]["context"]["error"])
        self.assertTrue(diag["vision_watcher"]["context"]["exists"])
        self.assertIn("invalid JSON", diag["vision_watcher"]["context"]["error"])

    def test_runtime_json_errors_are_reported(self) -> None:
        (self.data_dir / "runtime-status.json").write_text("{", encoding="utf-8")

        diag = load_runtime_diagnostics()

        self.assertTrue(diag["code_watcher"]["runtime"]["exists"])
        self.assertIn("invalid JSON", diag["code_watcher"]["runtime"]["error"])
        self.assertTrue(diag["vision_watcher"]["runtime"]["exists"])
        self.assertIn("invalid JSON", diag["vision_watcher"]["runtime"]["error"])


if __name__ == "__main__":
    unittest.main()

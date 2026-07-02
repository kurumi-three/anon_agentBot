"""Runtime status helper tests."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from personai.runtime_status import load_runtime_status, update_runtime_status


class RuntimeStatusTest(unittest.TestCase):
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

    def test_update_runtime_status_merges_sections(self) -> None:
        update_runtime_status("code_watcher", {"running": True, "watchedDirs": ["E:/demo"]})
        update_runtime_status("vision_watcher", {"running": False, "paused": True})

        status = load_runtime_status()

        self.assertTrue(status["code_watcher"]["running"])
        self.assertEqual(status["code_watcher"]["watchedDirs"], ["E:/demo"])
        self.assertIn("updatedAt", status["code_watcher"])
        self.assertFalse(status["vision_watcher"]["running"])
        self.assertTrue(status["vision_watcher"]["paused"])
        self.assertIn("updatedAt", status["vision_watcher"])

    def test_update_runtime_status_preserves_existing_section_fields(self) -> None:
        update_runtime_status("code_watcher", {"running": True, "watchedDirs": ["E:/demo"]})
        update_runtime_status("code_watcher", {"lastError": "boom"})

        status = load_runtime_status()

        self.assertTrue(status["code_watcher"]["running"])
        self.assertEqual(status["code_watcher"]["watchedDirs"], ["E:/demo"])
        self.assertEqual(status["code_watcher"]["lastError"], "boom")
        self.assertIn("lastErrorAt", status["code_watcher"])

    def test_clearing_last_error_preserves_last_error_time(self) -> None:
        update_runtime_status("vision_watcher", {"lastError": "boom"})
        before = load_runtime_status()["vision_watcher"]["lastErrorAt"]

        update_runtime_status("vision_watcher", {"lastError": None})

        status = load_runtime_status()
        self.assertIsNone(status["vision_watcher"]["lastError"])
        self.assertEqual(status["vision_watcher"]["lastErrorAt"], before)


if __name__ == "__main__":
    unittest.main()

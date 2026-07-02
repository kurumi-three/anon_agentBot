"""vision_watcher config merge behavior tests."""

import json
import os
import tempfile
import unittest
from pathlib import Path

from sidecar.vision_watcher.config import load_config, save_config


class VisionConfigTest(unittest.TestCase):
    def setUp(self) -> None:
        self._old_data_dir = os.environ.get("PERSONAI_DATA_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["PERSONAI_DATA_DIR"] = self._tmp.name

    def tearDown(self) -> None:
        if self._old_data_dir is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old_data_dir
        self._tmp.cleanup()

    def test_load_config_merges_vision_defaults(self) -> None:
        path = Path(self._tmp.name) / "sidecar-config.json"
        path.write_text(
            json.dumps({"vision_watcher": {"enabled": True}}),
            encoding="utf-8",
        )

        config = load_config()

        self.assertTrue(config["vision_watcher"]["enabled"])
        self.assertEqual(config["vision_watcher"]["interval_seconds"], 30)

    def test_save_config_preserves_other_sections(self) -> None:
        path = Path(self._tmp.name) / "sidecar-config.json"
        path.write_text(
            json.dumps(
                {
                    "code_watcher": {"enabled": False, "watch_dirs": ["E:/demo"]},
                    "vision_watcher": {
                        "enabled": False,
                        "interval_seconds": 10,
                        "min_change_threshold": 0.2,
                    },
                }
            ),
            encoding="utf-8",
        )

        save_config({"vision_watcher": {"enabled": True}})
        saved = json.loads(path.read_text(encoding="utf-8"))

        self.assertEqual(saved["code_watcher"]["watch_dirs"], ["E:/demo"])
        self.assertFalse(saved["code_watcher"]["enabled"])
        self.assertTrue(saved["vision_watcher"]["enabled"])
        self.assertEqual(saved["vision_watcher"]["interval_seconds"], 10)
        self.assertEqual(saved["vision_watcher"]["min_change_threshold"], 0.2)


if __name__ == "__main__":
    unittest.main()

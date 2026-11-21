"""Unit tests for durable JSON storage and corrupt-file quarantine."""
from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from personai.common.storage import atomic_write_json, read_json, update_json
from personai.config import get_personai_dir, load_app_config, load_json_guarded


class StorageAndConfigTests(unittest.TestCase):
    def test_atomic_write_and_update_preserve_unrelated_keys(self) -> None:
        with tempfile.TemporaryDirectory(prefix="personai-ci-storage-") as tmp:
            path = Path(tmp) / "sample.json"
            atomic_write_json(path, {"alpha": 1, "nested": {"keep": "yes"}})
            self.assertEqual(read_json(path)["alpha"], 1)

            def _mutate(doc: dict) -> None:
                doc["beta"] = 2

            updated = update_json(path, _mutate)
            self.assertEqual(updated, {"alpha": 1, "beta": 2, "nested": {"keep": "yes"}})
            self.assertEqual(read_json(path), updated)

    def test_corrupt_json_is_quarantined_and_returns_fallback(self) -> None:
        with tempfile.TemporaryDirectory(prefix="personai-ci-corrupt-") as tmp:
            path = Path(tmp) / "app-config.json"
            path.write_text("{not valid json", encoding="utf-8")

            with patch.dict(os.environ, {"PERSONAI_DATA_DIR": tmp}):
                self.assertEqual(get_personai_dir(), Path(tmp))
                self.assertEqual(load_app_config(), {})
                self.assertEqual(load_json_guarded(path, {"default": True}), {"default": True})

            self.assertFalse(path.exists())
            quarantined = list(Path(tmp).glob("app-config.json.corrupt-*"))
            self.assertEqual(len(quarantined), 1)
            self.assertEqual(quarantined[0].read_text(encoding="utf-8"), "{not valid json")


if __name__ == "__main__":
    unittest.main()

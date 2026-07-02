"""Application config path behavior tests."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from personai.config import get_companion_live2d_path


class CompanionLive2DPathTest(unittest.TestCase):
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

    def write_app_config(self, data: object) -> None:
        (self.data_dir / "app-config.json").write_text(
            json.dumps(data),
            encoding="utf-8",
        )

    def test_returns_existing_model3_json_path(self) -> None:
        model_path = self.data_dir / "avatar.model3.json"
        model_path.write_text("{}", encoding="utf-8")
        self.write_app_config({"companionLive2D": str(model_path)})

        self.assertEqual(get_companion_live2d_path(), str(model_path))

    def test_missing_config_returns_none(self) -> None:
        self.assertIsNone(get_companion_live2d_path())

    def test_invalid_json_returns_none(self) -> None:
        (self.data_dir / "app-config.json").write_text("{", encoding="utf-8")

        self.assertIsNone(get_companion_live2d_path())

    def test_non_model3_json_file_returns_none(self) -> None:
        model_path = self.data_dir / "avatar.json"
        model_path.write_text("{}", encoding="utf-8")
        self.write_app_config({"companionLive2D": str(model_path)})

        self.assertIsNone(get_companion_live2d_path())

    def test_missing_model_file_returns_none(self) -> None:
        missing = self.data_dir / "missing.model3.json"
        self.write_app_config({"companionLive2D": str(missing)})

        self.assertIsNone(get_companion_live2d_path())

    def test_invalid_model_json_returns_none(self) -> None:
        model_path = self.data_dir / "avatar.model3.json"
        model_path.write_text("{", encoding="utf-8")
        self.write_app_config({"companionLive2D": str(model_path)})

        self.assertIsNone(get_companion_live2d_path())

    def test_non_object_model_json_returns_none(self) -> None:
        model_path = self.data_dir / "avatar.model3.json"
        model_path.write_text("[]", encoding="utf-8")
        self.write_app_config({"companionLive2D": str(model_path)})

        self.assertIsNone(get_companion_live2d_path())


if __name__ == "__main__":
    unittest.main()

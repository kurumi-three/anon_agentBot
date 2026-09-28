"""Manual backup preserves data and skips optional large files."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path

from personai import data_manager


class DataManagerTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self._old = os.environ.get("PERSONAI_DATA_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["PERSONAI_DATA_DIR"] = self._tmp.name
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        if self._old is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old
        self._tmp.cleanup()

    def _seed(self) -> None:
        (self.root / "app-config.json").write_text("{}", encoding="utf-8")
        (self.root / "model-providers.json").write_text("[]", encoding="utf-8")
        (self.root / "mode-state.json").write_text("{}", encoding="utf-8")
        (self.root / "sidecar-config.json").write_text("{}", encoding="utf-8")
        (self.root / "memory").mkdir()
        (self.root / "memory" / "long-term.json").write_text(
            json.dumps({"userPreferences": {}}), encoding="utf-8"
        )
        (self.root / "logs").mkdir()
        (self.root / "logs" / "personai.log").write_text("log\n", encoding="utf-8")
        (self.root / "packs").mkdir()
        (self.root / "packs" / "demo").mkdir()
        (self.root / "packs" / "demo" / "pack.json").write_text(
            '{"id":"demo","enabled":true}', encoding="utf-8"
        )
        (self.root / "speech-models").mkdir()
        (self.root / "speech-models" / "big.bin").write_text("x" * 100, encoding="utf-8")
        (self.root / "workspace-tasks.json").write_text(
            '{"tasks":[]}', encoding="utf-8"
        )
        (self.root / "code-context.json").write_text("{}", encoding="utf-8")


class ExportTest(DataManagerTestBase):
    def test_export_skips_models_and_logs_by_default(self) -> None:
        self._seed()
        dest = self.root.parent / "backup.zip"
        out = data_manager.export_backup(dest)
        self.assertTrue(out.is_file())
        with zipfile.ZipFile(out) as zf:
            names = set(zf.namelist())
        self.assertIn("memory/long-term.json", names)
        self.assertIn("app-config.json", names)
        self.assertIn("packs/demo/pack.json", names)
        self.assertTrue(all(not n.startswith("speech-models/") for n in names))
        self.assertTrue(all(not n.startswith("logs/") for n in names))

    def test_export_can_include_models(self) -> None:
        self._seed()
        dest = self.root.parent / "full.zip"
        data_manager.export_backup(dest, include_local_models=True, include_logs=True)
        with zipfile.ZipFile(dest) as zf:
            names = set(zf.namelist())
        self.assertIn("speech-models/big.bin", names)
        self.assertIn("logs/personai.log", names)


if __name__ == "__main__":
    unittest.main()

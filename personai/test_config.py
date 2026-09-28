"""Application config path behavior tests."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from personai import config
from personai.config import (
    atomic_write_json,
    get_companion_live2d_path,
    load_app_config,
    load_json_guarded,
    quarantine_corrupt_file,
)


class RuntimePathTests(unittest.TestCase):
    def test_bundle_resource_root_uses_meipass(self) -> None:
        with patch.object(config.sys, "_MEIPASS", "C:/bundle", create=True):
            self.assertEqual(config.get_app_root(), Path("C:/bundle"))

    def test_frozen_portable_build_keeps_data_beside_executable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            executable = root / "PersonAI.exe"
            (root / "portable.flag").write_text("", encoding="utf-8")
            with (
                patch.dict(os.environ, {}, clear=True),
                patch.object(config.sys, "frozen", True, create=True),
                patch.object(config.sys, "executable", str(executable)),
            ):
                self.assertEqual(
                    config.get_personai_dir(),
                    root.resolve() / ".personai",
                )

    def test_frozen_install_build_uses_local_app_data(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            local = Path(tmp)
            with (
                patch.dict(
                    os.environ,
                    {"LOCALAPPDATA": str(local)},
                    clear=True,
                ),
                patch.object(config.sys, "frozen", True, create=True),
                patch.object(config.sys, "executable", "C:/Apps/PersonAI.exe"),
            ):
                self.assertEqual(
                    config.get_personai_dir(),
                    local / "PersonAI",
                )

    def test_explicit_data_dir_wins_in_frozen_build(self) -> None:
        with (
            patch.dict(
                os.environ,
                {"PERSONAI_DATA_DIR": "D:/PersonAIData"},
                clear=True,
            ),
            patch.object(config.sys, "frozen", True, create=True),
        ):
            self.assertEqual(
                config.get_personai_dir(),
                Path("D:/PersonAIData"),
            )

    def test_default_packs_are_seeded_without_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as app_tmp, tempfile.TemporaryDirectory() as data_tmp:
            app_root = Path(app_tmp)
            source_pack = app_root / ".personai" / "packs" / "starter"
            source_pack.mkdir(parents=True)
            (source_pack / "pack.json").write_text("new", encoding="utf-8")
            data_root = Path(data_tmp)
            existing = data_root / "packs" / "existing"
            existing.mkdir(parents=True)
            (existing / "pack.json").write_text("keep", encoding="utf-8")

            with patch.object(config, "get_app_root", return_value=app_root):
                config._seed_default_packs(data_root)
                config._seed_default_packs(data_root)

            self.assertEqual(
                (data_root / "packs" / "starter" / "pack.json").read_text(
                    "utf-8"
                ),
                "new",
            )
            self.assertEqual(
                (existing / "pack.json").read_text("utf-8"),
                "keep",
            )


class AtomicWriteJsonTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_writes_json_and_leaves_no_tmp(self) -> None:
        path = self.dir / "nested" / "data.json"
        atomic_write_json(path, {"a": 1, "中文": "值"})
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"a": 1, "中文": "值"})
        self.assertFalse(path.with_suffix(path.suffix + ".tmp").exists())

    def test_trailing_newline_option(self) -> None:
        path = self.dir / "pack.json"
        atomic_write_json(path, {"id": "x"}, trailing_newline=True)
        text = path.read_text(encoding="utf-8")
        self.assertTrue(text.endswith("\n"))
        self.assertEqual(json.loads(text), {"id": "x"})

    def test_overwrites_existing(self) -> None:
        path = self.dir / "data.json"
        atomic_write_json(path, {"v": 1})
        atomic_write_json(path, {"v": 2})
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["v"], 2)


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


class CorruptQuarantineTest(unittest.TestCase):
    """坏 JSON 不许静默清零:隔离现场,给用户留救回的机会。"""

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

    def test_valid_json_loads_without_quarantine(self) -> None:
        path = self.data_dir / "x.json"
        path.write_text('{"a": 1}', encoding="utf-8")
        self.assertEqual(load_json_guarded(path, {}), {"a": 1})
        self.assertTrue(path.exists())

    def test_missing_file_returns_fallback(self) -> None:
        self.assertEqual(load_json_guarded(self.data_dir / "nope.json", 42), 42)

    def test_corrupt_file_is_quarantined_and_fallback_returned(self) -> None:
        path = self.data_dir / "broken.json"
        path.write_text('{"half": ', encoding="utf-8")
        self.assertEqual(load_json_guarded(path, {"d": True}), {"d": True})
        # 原文件被挪走,现场保留在 .corrupt-* 里
        self.assertFalse(path.exists())
        quarantined = list(self.data_dir.glob("broken.json.corrupt-*"))
        self.assertEqual(len(quarantined), 1)
        self.assertEqual(quarantined[0].read_text("utf-8"), '{"half": ')

    def test_load_app_config_quarantines_corrupt(self) -> None:
        cfg_path = self.data_dir / "app-config.json"
        cfg_path.write_text("{not json", encoding="utf-8")
        self.assertEqual(load_app_config(), {})
        self.assertFalse(cfg_path.exists())
        self.assertEqual(
            len(list(self.data_dir.glob("app-config.json.corrupt-*"))), 1
        )
        # 隔离后再读:按「文件不存在」走,不再重复隔离
        self.assertEqual(load_app_config(), {})

    def test_load_memory_quarantines_corrupt(self) -> None:
        from personai.memory.facts import load_memory

        mem_dir = self.data_dir / "memory"
        mem_dir.mkdir(parents=True)
        target = None
        for candidate in (mem_dir / "long-term.json",):
            candidate.write_text("]]]", encoding="utf-8")
            target = candidate
        mem = load_memory()
        self.assertIsInstance(mem, dict)
        self.assertIn("knowledgeBase", mem)
        self.assertFalse(target.exists())
        self.assertEqual(len(list(mem_dir.glob("long-term.json.corrupt-*"))), 1)

    def test_quarantine_returns_target_path(self) -> None:
        path = self.data_dir / "y.json"
        path.write_text("junk", encoding="utf-8")
        moved = quarantine_corrupt_file(path, reason="test")
        self.assertIsNotNone(moved)
        self.assertTrue(moved.exists())
        self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()

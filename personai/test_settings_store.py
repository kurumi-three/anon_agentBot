"""Model settings storage behavior tests."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from personai.settings_store import (
    ProviderSettings,
    load_provider_settings,
    load_vision_settings,
    normalize_base_url,
    save_provider_settings,
    save_vision_settings,
)


class SettingsStoreConfigTest(unittest.TestCase):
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

    def write_json(self, name: str, data) -> None:
        (self.data_dir / name).write_text(
            json.dumps(data, ensure_ascii=False),
            encoding="utf-8",
        )

    def read_json(self, name: str):
        return json.loads((self.data_dir / name).read_text(encoding="utf-8"))

    def test_normalize_base_url_adds_single_v1_suffix(self) -> None:
        self.assertEqual(normalize_base_url(""), "")
        self.assertEqual(normalize_base_url("  http://localhost:1234  "), "http://localhost:1234/v1")
        self.assertEqual(normalize_base_url("http://localhost:1234/"), "http://localhost:1234/v1")
        self.assertEqual(normalize_base_url("https://api.example.com/v1"), "https://api.example.com/v1")
        self.assertEqual(normalize_base_url("https://api.example.com/v1/"), "https://api.example.com/v1")

    def test_load_provider_settings_filters_entries_and_ignores_legacy_mode_state(
        self,
    ) -> None:
        self.write_json(
            "model-providers.json",
            [{"id": "p1", "name": "Valid"}, "bad", ["bad"], {"id": "p2"}],
        )
        self.write_json("app-config.json", {"selectedProviderId": "p1", "other": True})
        self.write_json(
            "mode-state.json",
            {"workProviderId": "p2", "companionProviderId": "missing"},
        )

        settings = load_provider_settings()

        self.assertEqual([p.get("id") for p in settings.providers], ["p1", "p2"])
        self.assertEqual(settings.selected_provider_id, "p1")
        self.assertTrue(settings.app_config["other"])
        self.assertFalse(hasattr(settings, "work_provider_id"))
        self.assertFalse(hasattr(settings, "companion_provider_id"))
        self.assertFalse(hasattr(settings, "mode_state"))

    def test_save_provider_settings_writes_only_unified_provider_files(self) -> None:
        settings = ProviderSettings(
            providers=[{"id": "p1", "name": "Primary"}],
            selected_provider_id="p1",
            app_config={"selectedProviderId": "old", "companionLive2D": "E:/avatar.model3.json"},
        )

        save_provider_settings(settings)

        self.assertEqual(self.read_json("model-providers.json"), [{"id": "p1", "name": "Primary"}])
        self.assertEqual(
            self.read_json("app-config.json"),
            {
                "selectedProviderId": "p1",
                "companionLive2D": "E:/avatar.model3.json",
            },
        )
        self.assertFalse((self.data_dir / "mode-state.json").exists())

    def test_save_provider_settings_leaves_legacy_mode_state_untouched(self) -> None:
        legacy_state = {
            "workProviderId": "old-work",
            "companionProviderId": "old-companion",
            "other": True,
        }
        self.write_json("mode-state.json", legacy_state)
        settings = ProviderSettings(
            providers=[{"id": "p1", "name": "Primary"}],
            selected_provider_id="missing",
            app_config={"selectedProviderId": "old", "other": True},
        )

        save_provider_settings(settings)

        self.assertEqual(self.read_json("app-config.json"), {"other": True})
        self.assertEqual(
            self.read_json("mode-state.json"),
            legacy_state,
        )

    def test_load_vision_settings_merges_defaults(self) -> None:
        self.write_json("sidecar-config.json", {"vision_watcher": {"enabled": True}})

        settings = load_vision_settings()

        self.assertTrue(settings["enabled"])
        self.assertEqual(settings["interval_seconds"], 30)
        self.assertEqual(settings["min_change_threshold"], 0.05)
        self.assertIsNone(settings["vision_provider_id"])

    def test_save_vision_settings_preserves_other_sections_and_existing_vision_fields(self) -> None:
        self.write_json(
            "sidecar-config.json",
            {
                "code_watcher": {"enabled": False, "watch_dirs": ["E:/demo"]},
                "vision_watcher": {
                    "enabled": False,
                    "interval_seconds": 10,
                    "min_change_threshold": 0.2,
                },
            },
        )

        save_vision_settings({"enabled": True, "vision_provider_id": "p1"})

        saved = self.read_json("sidecar-config.json")
        self.assertEqual(saved["code_watcher"], {"enabled": False, "watch_dirs": ["E:/demo"]})
        self.assertEqual(
            saved["vision_watcher"],
            {
                "enabled": True,
                "interval_seconds": 10,
                "min_change_threshold": 0.2,
                "vision_provider_id": "p1",
            },
        )


if __name__ == "__main__":
    unittest.main()

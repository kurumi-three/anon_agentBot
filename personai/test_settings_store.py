"""Model settings storage behavior tests."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import base64
from pathlib import Path
from unittest.mock import patch

from personai import settings_store
from personai.secret_store import ProviderSecretStore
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
        self.secret_store = ProviderSecretStore(
            self.data_dir / "provider-secrets.json",
            available=True,
            protector=lambda value: base64.b64encode(
                ("test:" + value).encode("utf-8")
            ).decode("ascii"),
            unprotector=lambda value: base64.b64decode(value)
            .decode("utf-8")
            .removeprefix("test:"),
        )
        self._secret_patch = patch.object(
            settings_store,
            "_provider_secret_store",
            return_value=self.secret_store,
        )
        self._secret_patch.start()

    def tearDown(self) -> None:
        self._secret_patch.stop()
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

    def test_plaintext_provider_key_is_migrated_to_secure_store(self) -> None:
        self.write_json(
            "model-providers.json",
            [
                {
                    "id": "p1",
                    "name": "Cloud",
                    "apiKey": "sk-legacy-secret",
                }
            ],
        )

        loaded = load_provider_settings()

        self.assertEqual(loaded.providers[0]["apiKey"], "sk-legacy-secret")
        disk_text = (
            self.data_dir / "model-providers.json"
        ).read_text("utf-8")
        self.assertNotIn("sk-legacy-secret", disk_text)
        self.assertTrue(self.read_json("model-providers.json")[0]["apiKeyStored"])
        self.assertNotIn(
            "sk-legacy-secret",
            (self.data_dir / "provider-secrets.json").read_text("utf-8"),
        )

    def test_empty_legacy_field_does_not_delete_existing_ciphertext(self) -> None:
        self.secret_store.update({"p1": "stored-secret"}, valid_ids={"p1"})
        self.write_json(
            "model-providers.json",
            [{"id": "p1", "name": "Cloud", "apiKey": ""}],
        )

        loaded = load_provider_settings()

        self.assertEqual(loaded.providers[0]["apiKey"], "stored-secret")
        self.assertEqual(self.secret_store.load_all()[0], {"p1": "stored-secret"})
        self.assertTrue(self.read_json("model-providers.json")[0]["apiKeyStored"])

    def test_saved_provider_key_round_trips_without_plaintext_json(self) -> None:
        settings = ProviderSettings(
            providers=[
                {
                    "id": "p1",
                    "name": "Cloud",
                    "apiKey": "sk-current-secret",
                }
            ],
            selected_provider_id="p1",
            app_config={},
        )

        save_provider_settings(settings)
        loaded = load_provider_settings()

        self.assertEqual(loaded.providers[0]["apiKey"], "sk-current-secret")
        self.assertNotIn(
            "apiKey",
            {
                key: value
                for key, value in self.read_json(
                    "model-providers.json"
                )[0].items()
                if key != "apiKeyStored"
            },
        )
        self.assertNotIn(
            "sk-current-secret",
            (self.data_dir / "model-providers.json").read_text("utf-8"),
        )

    def test_removing_provider_removes_encrypted_key(self) -> None:
        save_provider_settings(
            ProviderSettings(
                providers=[{"id": "p1", "apiKey": "secret"}],
                selected_provider_id="p1",
                app_config={},
            )
        )

        save_provider_settings(
            ProviderSettings(
                providers=[],
                selected_provider_id=None,
                app_config={},
            )
        )

        self.assertEqual(self.secret_store.load_all(), ({}, set()))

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
        self.assertFalse(settings["ocr_fallback_enabled"])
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

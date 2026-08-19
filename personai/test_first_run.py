from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from personai.first_run import (
    complete_first_run,
    detect_optional_capabilities,
    first_run_needed,
    has_usable_provider,
)
from personai.settings_store import load_provider_settings, load_vision_settings


class FirstRunDecisionTests(unittest.TestCase):
    def test_empty_profile_needs_wizard(self) -> None:
        self.assertTrue(first_run_needed(app_config={}, providers=[], env={}))

    def test_completed_profile_skips_wizard(self) -> None:
        self.assertFalse(
            first_run_needed(
                app_config={"firstRunCompleted": True},
                providers=[],
                env={},
            )
        )

    def test_existing_local_provider_skips_wizard_without_key(self) -> None:
        providers = [
            {
                "enabled": True,
                "baseUrl": "http://localhost:11434/v1",
                "model": "qwen",
                "apiKey": "",
            }
        ]
        self.assertTrue(has_usable_provider(providers))
        self.assertFalse(first_run_needed(app_config={}, providers=providers, env={}))

    def test_disabled_or_incomplete_provider_does_not_skip(self) -> None:
        self.assertTrue(
            first_run_needed(
                app_config={},
                providers=[{"enabled": False, "baseUrl": "http://x", "model": "m"}],
                env={},
            )
        )
        self.assertFalse(has_usable_provider([{"enabled": True, "baseUrl": "http://x"}]))

    def test_environment_endpoint_skips_without_key(self) -> None:
        self.assertFalse(
            first_run_needed(
                app_config={},
                providers=[],
                env={"AI_BASE_URL": "http://localhost/v1", "AI_MODEL": "local"},
            )
        )

    def test_capability_detection_requires_full_vision_pair(self) -> None:
        installed = {"sherpa_onnx", "edge_tts", "mss"}
        result = detect_optional_capabilities(lambda name: name in installed)
        self.assertTrue(result.speech_input)
        self.assertTrue(result.speech_output)
        self.assertFalse(result.vision)


class FirstRunPersistenceTests(unittest.TestCase):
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

    def test_completion_persists_provider_and_capabilities(self) -> None:
        provider = {
            "id": "local",
            "name": "Ollama",
            "type": "ollama",
            "baseUrl": "http://localhost:11434/v1",
            "apiKey": "",
            "model": "qwen",
            "enabled": True,
        }
        complete_first_run(
            provider=provider,
            speech_input_enabled=True,
            speech_output_enabled=False,
            vision_enabled=True,
        )

        saved = load_provider_settings()
        self.assertEqual(saved.selected_provider_id, "local")
        self.assertEqual(saved.providers[0]["model"], "qwen")
        self.assertTrue(saved.app_config["firstRunCompleted"])
        self.assertTrue(saved.app_config["speechInputEnabled"])
        self.assertFalse(saved.app_config["voiceEnabled"])
        vision = load_vision_settings()
        self.assertTrue(vision["enabled"])
        self.assertEqual(vision["vision_provider_id"], "local")

    def test_skip_still_marks_wizard_complete(self) -> None:
        complete_first_run(
            provider=None,
            speech_input_enabled=False,
            speech_output_enabled=False,
            vision_enabled=False,
        )
        app_config = json.loads((self.data_dir / "app-config.json").read_text("utf-8"))
        self.assertTrue(app_config["firstRunCompleted"])
        self.assertFalse(first_run_needed())


if __name__ == "__main__":
    unittest.main()

"""VoicePlayer preview request lifecycle tests without real audio services."""

from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication  # noqa: E402

from personai.voice import VoicePlayer  # noqa: E402


class _BlockingEngine:
    engine_id = "test"
    file_extension = ".wav"

    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.finished = threading.Event()

    def synthesize(self, _text: str, target: Path) -> Path:
        try:
            self.started.set()
            self.release.wait(timeout=2)
            target.write_bytes(b"RIFF" + b"\0" * 64)
            return target
        finally:
            self.finished.set()


class _FailingEngine:
    engine_id = "test"
    file_extension = ".wav"

    def synthesize(self, _text: str, _target: Path) -> Path:
        raise RuntimeError("model is not loaded")


class VoicePreviewLifecycleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QCoreApplication.instance() or QCoreApplication([])

    def test_force_preview_uses_temporary_config_and_can_be_cancelled(
        self,
    ) -> None:
        engine = _BlockingEngine()
        failures: list[tuple[str, str]] = []
        with tempfile.TemporaryDirectory() as temp:
            with (
                patch(
                    "personai.voice.get_personai_dir",
                    return_value=Path(temp),
                ),
                patch(
                    "personai.voice.create_tts_engine",
                    return_value=engine,
                ) as factory,
            ):
                player = VoicePlayer()
                player.request_failed.connect(
                    lambda request_id, message: failures.append(
                        (request_id, message)
                    )
                )

                started = player.speak(
                    "preview",
                    config={"voiceEnabled": False, "ttsEngine": "edge"},
                    request_id="preview-1",
                    force=True,
                )
                self.assertTrue(started)
                self.assertTrue(engine.started.wait(timeout=1))
                factory.assert_called_once_with(
                    {"voiceEnabled": False, "ttsEngine": "edge"}
                )
                self.assertFalse(player.stop_request("other-request"))
                self.assertTrue(player.stop_request("preview-1"))
                self.assertEqual(failures, [("preview-1", "试听已停止。")])
                engine.release.set()
                self.assertTrue(engine.finished.wait(timeout=1))
                player.deleteLater()

    def test_background_synthesis_error_returns_request_failure(self) -> None:
        failures: list[tuple[str, str]] = []
        with tempfile.TemporaryDirectory() as temp:
            with (
                patch(
                    "personai.voice.get_personai_dir",
                    return_value=Path(temp),
                ),
                patch(
                    "personai.voice.create_tts_engine",
                    return_value=_FailingEngine(),
                ),
            ):
                player = VoicePlayer()
                player.request_failed.connect(
                    lambda request_id, message: failures.append(
                        (request_id, message)
                    )
                )
                self.assertTrue(
                    player.speak(
                        "preview",
                        config={"ttsEngine": "edge"},
                        request_id="preview-error",
                        force=True,
                    )
                )

                deadline = time.monotonic() + 2
                while not failures and time.monotonic() < deadline:
                    self.app.processEvents()
                    time.sleep(0.01)

                self.assertEqual(
                    failures,
                    [("preview-error", "model is not loaded")],
                )
                player.deleteLater()


if __name__ == "__main__":
    unittest.main()

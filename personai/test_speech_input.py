from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

from .provider_client import Provider
from .speech_input import (
    SpeechConfig,
    extract_wake_command,
    pcm_to_mono16,
    pcm_rms,
    resolve_speech_config,
    transcribe_wav,
)


class PcmConversionTests(unittest.TestCase):
    def test_stereo_int16_is_mixed_to_mono(self) -> None:
        stereo = np.array([[1000, 3000], [-2000, 2000]], dtype="<i2").tobytes()
        result = np.frombuffer(
            pcm_to_mono16(stereo, "int16", 2, 16_000), dtype="<i2"
        )
        self.assertEqual(result.tolist(), [1999, 0])

    def test_resamples_to_16khz(self) -> None:
        source = np.arange(8000, dtype="<i2").tobytes()
        result = pcm_to_mono16(source, "int16", 1, 8_000)
        self.assertEqual(len(result) // 2, 16_000)

    def test_float32_stereo_device_format(self) -> None:
        # 当前 Windows 麦克风常见首选格式：48 kHz、双声道、Float32。
        frames = np.zeros((48_000, 2), dtype="<f4")
        frames[:, 0] = 0.25
        frames[:, 1] = 0.75
        result = np.frombuffer(
            pcm_to_mono16(frames.tobytes(), "float32", 2, 48_000),
            dtype="<i2",
        )
        self.assertEqual(len(result), 16_000)
        self.assertAlmostEqual(int(result.mean()), 16383, delta=2)

    def test_pcm_rms_distinguishes_voice_from_silence(self) -> None:
        silence = np.zeros(1600, dtype="<i2").tobytes()
        voice = np.full(1600, 8000, dtype="<i2").tobytes()
        self.assertEqual(pcm_rms(silence, "int16", 1, 16_000), 0.0)
        self.assertGreater(pcm_rms(voice, "int16", 1, 16_000), 0.2)


class SpeechProviderTests(unittest.TestCase):
    @patch("personai.speech_input.load_app_config")
    @patch("personai.speech_input.load_providers")
    def test_resolves_dedicated_provider(self, providers, app_config) -> None:
        providers.return_value = [
            Provider("chat", "chat", "https://chat/v1", "a", "chat-model", 0.7, True),
            Provider("speech", "speech", "https://speech/v1", "b", "vision", 0.7, True),
        ]
        app_config.return_value = {
            "selectedProviderId": "chat",
            "speechProviderId": "speech",
            "speechModel": "whisper-1",
        }
        cfg = resolve_speech_config()
        self.assertEqual(cfg.base_url, "https://speech/v1")
        self.assertEqual(cfg.api_key, "b")
        self.assertEqual(cfg.model, "whisper-1")

    @patch("personai.speech_input.httpx.post")
    def test_posts_openai_compatible_transcription(self, post) -> None:
        response = Mock(status_code=200)
        response.json.return_value = {"text": "你好桌宠"}
        post.return_value = response
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "speech.wav"
            path.write_bytes(b"RIFF-test")
            text = transcribe_wav(
                path,
                SpeechConfig("https://example.test/v1", "secret", "whisper-1"),
            )
        self.assertEqual(text, "你好桌宠")
        args, kwargs = post.call_args
        self.assertEqual(args[0], "https://example.test/v1/audio/transcriptions")
        self.assertEqual(kwargs["data"]["model"], "whisper-1")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer secret")


class WakeWordTests(unittest.TestCase):
    def test_extracts_command_after_wake_word(self) -> None:
        self.assertEqual(
            extract_wake_command("小喵，帮我看看现在的屏幕", ["小喵", "悠小喵"]),
            "帮我看看现在的屏幕",
        )

    def test_wake_word_only_becomes_check_in(self) -> None:
        self.assertEqual(extract_wake_command("悠小喵", ["小喵", "悠小喵"]), "你在吗？")

    def test_ignores_unaddressed_speech(self) -> None:
        self.assertIsNone(extract_wake_command("今天天气不错", ["小喵"]))

    def test_wake_word_can_be_disabled(self) -> None:
        self.assertEqual(
            extract_wake_command("帮我看看屏幕", ["小喵"], required=False),
            "帮我看看屏幕",
        )

"""TTS engine selection and GPT-SoVITS request-contract tests."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx

from personai.tts_engines import (
    DEFAULT_EDGE_RATE,
    DEFAULT_EDGE_VOICE,
    DEFAULT_GPT_SOVITS_SPEED,
    EdgeTtsEngine,
    GptSovitsEngine,
    TtsConfigurationError,
    TtsSynthesisError,
    classify_tts_failure,
    create_tts_engine,
    normalize_gpt_sovits_url,
    probe_tts_service,
    tts_engine_id,
    validate_tts_config,
)


class TtsEngineConfigTest(unittest.TestCase):
    def test_missing_and_unknown_engine_use_edge_defaults(self) -> None:
        for config in ({}, {"ttsEngine": "unknown"}):
            engine = create_tts_engine(config)
            self.assertIsInstance(engine, EdgeTtsEngine)
            self.assertEqual(engine.voice, DEFAULT_EDGE_VOICE)
            self.assertEqual(engine.rate, DEFAULT_EDGE_RATE)

    def test_engine_aliases_are_normalized(self) -> None:
        self.assertEqual(tts_engine_id({"ttsEngine": "edge-tts"}), "edge")
        self.assertEqual(
            tts_engine_id({"ttsEngine": "GPT_SOVITS"}),
            "gpt-sovits",
        )

    def test_invalid_edge_rate_is_rejected(self) -> None:
        config = {"ttsEngine": "edge", "voiceRate": "fast"}

        self.assertTrue(validate_tts_config(config))
        with self.assertRaises(TtsConfigurationError):
            create_tts_engine(config)

    def test_gpt_sovits_requires_local_reference_and_exact_text(self) -> None:
        errors = validate_tts_config(
            {
                "ttsEngine": "gpt-sovits",
                "ttsGptSovitsBaseUrl": "not-a-url",
            }
        )

        self.assertTrue(any("http/https" in item for item in errors))
        self.assertTrue(any("参考音频" in item for item in errors))
        self.assertTrue(any("逐字对应" in item for item in errors))

    def test_url_normalization_accepts_root_or_complete_tts_path(self) -> None:
        self.assertEqual(
            normalize_gpt_sovits_url("http://127.0.0.1:9880/"),
            "http://127.0.0.1:9880/tts",
        )
        self.assertEqual(
            normalize_gpt_sovits_url("http://127.0.0.1:9880/tts"),
            "http://127.0.0.1:9880/tts",
        )

    def test_factory_reads_gpt_sovits_configuration(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            reference = Path(temp) / "reference.wav"
            reference.write_bytes(b"RIFF-reference")
            engine = create_tts_engine(
                {
                    "ttsEngine": "gpt-sovits",
                    "ttsGptSovitsBaseUrl": "http://localhost:9880",
                    "ttsGptSovitsReferenceAudio": str(reference),
                    "ttsGptSovitsReferenceText": "reference text",
                    "ttsGptSovitsSpeed": "invalid",
                }
            )

        self.assertIsInstance(engine, GptSovitsEngine)
        self.assertEqual(engine.reference_audio, reference)
        self.assertEqual(engine.reference_text, "reference text")
        self.assertEqual(engine.speed, DEFAULT_GPT_SOVITS_SPEED)
        self.assertEqual(engine.endpoint, "http://localhost:9880/tts")


class TtsServiceProbeTest(unittest.TestCase):
    def test_edge_probe_needs_no_network_request(self) -> None:
        with patch("personai.tts_engines.httpx.Client") as client_class:
            status = probe_tts_service({"ttsEngine": "edge"})

        self.assertEqual(status.state, "reachable")
        client_class.assert_not_called()

    def test_gpt_probe_treats_method_not_allowed_as_reachable(self) -> None:
        response = MagicMock(status_code=405, text="")
        client = MagicMock()
        client.__enter__.return_value = client
        client.get.return_value = response

        with patch(
            "personai.tts_engines.httpx.Client",
            return_value=client,
        ) as client_class:
            status = probe_tts_service(
                {
                    "ttsEngine": "gpt-sovits",
                    "ttsGptSovitsBaseUrl": "http://127.0.0.1:9880",
                }
            )

        self.assertEqual(status.state, "reachable")
        client_class.assert_called_once_with(
            timeout=3.0,
            trust_env=False,
        )
        client.get.assert_called_once_with("http://127.0.0.1:9880/tts")

    def test_gpt_probe_reports_missing_tts_route(self) -> None:
        response = MagicMock(status_code=404, text="not found")
        client = MagicMock()
        client.__enter__.return_value = client
        client.get.return_value = response

        with patch(
            "personai.tts_engines.httpx.Client",
            return_value=client,
        ):
            status = probe_tts_service(
                {
                    "ttsEngine": "gpt-sovits",
                    "ttsGptSovitsBaseUrl": "http://127.0.0.1:9880",
                }
            )

        self.assertEqual(status.state, "route-missing")
        self.assertIn("api_v2", status.message)

    def test_gpt_probe_reports_connection_failure_as_offline(self) -> None:
        client = MagicMock()
        client.__enter__.return_value = client
        client.get.side_effect = httpx.ConnectError("refused")

        with patch(
            "personai.tts_engines.httpx.Client",
            return_value=client,
        ):
            status = probe_tts_service(
                {
                    "ttsEngine": "gpt-sovits",
                    "ttsGptSovitsBaseUrl": "http://127.0.0.1:9880",
                }
            )

        self.assertEqual(status.state, "offline")

    def test_synthesis_errors_are_classified_for_ui(self) -> None:
        cases = {
            "model is not loaded": "model-not-loaded",
            "参考音频文件不存在": "invalid-reference",
            "connection refused": "offline",
            "合成超时": "timeout",
            "HTTP 404 not found": "route-missing",
            "unknown failure": "failed",
        }
        for message, expected in cases.items():
            with self.subTest(message=message):
                self.assertEqual(classify_tts_failure(message), expected)


class GptSovitsSynthesisTest(unittest.TestCase):
    def _engine(self, reference: Path) -> GptSovitsEngine:
        return GptSovitsEngine(
            base_url="http://127.0.0.1:9880",
            reference_audio=reference,
            reference_text="这是参考文本。",
            speed=1.15,
        )

    def test_synthesize_posts_official_json_contract_and_writes_audio(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            reference = root / "reference.wav"
            reference.write_bytes(b"RIFF-reference")
            target = root / "result.wav"
            response = MagicMock(
                status_code=200,
                content=b"RIFF" + b"\0" * 64,
            )
            client = MagicMock()
            client.__enter__.return_value = client
            client.post.return_value = response

            with patch(
                "personai.tts_engines.httpx.Client",
                return_value=client,
            ) as client_class:
                result = self._engine(reference).synthesize(
                    "这是要合成的文本。",
                    target,
                )

            self.assertEqual(result, target)
            self.assertEqual(target.read_bytes(), response.content)
            client_class.assert_called_once_with(
                timeout=60.0,
                trust_env=False,
            )
            client.post.assert_called_once()
            endpoint, = client.post.call_args.args
            payload = client.post.call_args.kwargs["json"]

        self.assertEqual(endpoint, "http://127.0.0.1:9880/tts")
        self.assertEqual(payload["text"], "这是要合成的文本。")
        self.assertEqual(payload["text_lang"], "zh")
        self.assertEqual(payload["ref_audio_path"], str(reference))
        self.assertEqual(payload["prompt_text"], "这是参考文本。")
        self.assertEqual(payload["prompt_lang"], "zh")
        self.assertEqual(payload["speed_factor"], 1.15)
        self.assertFalse(payload["streaming_mode"])
        self.assertEqual(payload["media_type"], "wav")

    def test_success_status_with_json_body_is_rejected_as_non_audio(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            reference = root / "reference.wav"
            reference.write_bytes(b"RIFF-reference")
            target = root / "result.wav"
            response = MagicMock(
                status_code=200,
                content=b'{"error":"model not loaded"}',
            )
            client = MagicMock()
            client.__enter__.return_value = client
            client.post.return_value = response

            with patch(
                "personai.tts_engines.httpx.Client",
                return_value=client,
            ):
                with self.assertRaisesRegex(
                    TtsSynthesisError,
                    "不是有效音频",
                ):
                    self._engine(reference).synthesize("text", target)

            self.assertFalse(target.exists())

    def test_http_error_includes_service_detail(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            reference = root / "reference.wav"
            reference.write_bytes(b"RIFF-reference")
            response = MagicMock(
                status_code=500,
                text="model is not loaded",
                content=b"",
            )
            client = MagicMock()
            client.__enter__.return_value = client
            client.post.return_value = response

            with patch(
                "personai.tts_engines.httpx.Client",
                return_value=client,
            ):
                with self.assertRaisesRegex(
                    TtsSynthesisError,
                    "model is not loaded",
                ):
                    self._engine(reference).synthesize(
                        "text",
                        root / "result.wav",
                    )


if __name__ == "__main__":
    unittest.main()

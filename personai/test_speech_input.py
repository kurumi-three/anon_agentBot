from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from .provider_client import Provider
from .speech_input import (
    DEFAULT_SILENCE_THRESHOLD,
    VAD_ONSET_OVER_NOISE,
    SpeechConfig,
    _kws_model_files,
    _wake_word_to_kws_line,
    build_kws_keywords_file,
    extract_wake_command,
    pcm_to_mono16,
    pcm_rms,
    resolve_speech_config,
    transcribe_wav,
    vad_thresholds,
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


class VadThresholdTests(unittest.TestCase):
    """滞回门限:句尾轻声不该被当成静音,嘈杂环境又要能自动抬高。"""

    def test_release_is_below_onset_in_quiet_room(self) -> None:
        onset, release = vad_thresholds(DEFAULT_SILENCE_THRESHOLD, 0.0)
        # 安静环境沿用配置灵敏度
        self.assertAlmostEqual(onset, DEFAULT_SILENCE_THRESHOLD)
        self.assertLess(release, onset)
        self.assertGreater(release, 0.0)

    def test_noisy_room_raises_onset(self) -> None:
        # 底噪 0.02 高于默认门限 → 起说门必须抬起来,否则风扇声就能触发
        onset, release = vad_thresholds(DEFAULT_SILENCE_THRESHOLD, 0.02)
        self.assertAlmostEqual(onset, 0.02 * VAD_ONSET_OVER_NOISE)
        self.assertLess(release, onset)
        self.assertGreater(release, 0.02)

    def test_release_never_reaches_onset(self) -> None:
        # 极端底噪下 release 仍须严格低于 onset,否则滞回退化成单阈值
        for floor in (0.0, 0.001, 0.05, 0.5, 5.0):
            onset, release = vad_thresholds(DEFAULT_SILENCE_THRESHOLD, floor)
            self.assertLess(release, onset, f"floor={floor}")

    def test_tail_consonant_level_still_counts_as_voice(self) -> None:
        # 「…吧」这种句尾轻声的 RMS 会掉到起说门下面,但不该判成静音
        onset, release = vad_thresholds(DEFAULT_SILENCE_THRESHOLD, 0.0)
        tail = onset * 0.7
        self.assertLess(tail, onset)
        self.assertGreaterEqual(tail, release)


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

    # ── 拼音模糊:ASR 同音兜底,近音/句中提到名字不算 ──

    def test_fuzzy_wakes_on_homophones(self) -> None:
        # 两字词只认同音:小苗/小妙 = xiaomiao,ASR 常把「喵」写成常用字
        self.assertEqual(
            extract_wake_command("小苗帮我记一下", ["小喵"]), "帮我记一下"
        )
        # 「你好」是句首垫词,唤醒后应丢掉,不能拼进命令
        self.assertEqual(
            extract_wake_command("你好小妙今天怎么样", ["小喵"]), "今天怎么样"
        )

    def test_fuzzy_rejects_near_homophone(self) -> None:
        # 小猫(xiaomao)距小喵 1 个编辑,太常见,不能当唤醒
        self.assertIsNone(extract_wake_command("小猫，帮我看看屏幕", ["小喵", "悠小喵"]))
        self.assertIsNone(extract_wake_command("小猫", ["小喵"]))

    def test_fuzzy_wake_word_only_becomes_check_in(self) -> None:
        self.assertEqual(extract_wake_command("小苗", ["小喵"]), "你在吗？")

    def test_fuzzy_rejects_distant_words(self) -> None:
        self.assertIsNone(extract_wake_command("小明在吗", ["小喵"]))
        self.assertIsNone(extract_wake_command("今天天气真好啊", ["小喵"]))

    def test_wake_must_be_near_start(self) -> None:
        # 闲聊里提到名字不该唤醒
        self.assertIsNone(
            extract_wake_command("今天天气不错小喵你看", ["小喵", "悠小喵"])
        )

    def test_short_prefix_before_wake_still_counts(self) -> None:
        self.assertEqual(
            extract_wake_command("喂，小喵帮我看看", ["小喵"]), "帮我看看"
        )

    def test_fuzzy_matches_longer_wake_word(self) -> None:
        self.assertEqual(
            extract_wake_command("悠小猫，放首歌", ["小喵", "悠小喵"]), "放首歌"
        )


class KwsKeywordTests(unittest.TestCase):
    def test_wake_word_to_kws_line(self) -> None:
        valid = {"x", "iǎo", "m", "iāo"}
        self.assertEqual(
            _wake_word_to_kws_line("小喵", valid), "x iǎo m iāo @小喵"
        )

    def test_word_with_unknown_token_is_dropped(self) -> None:
        self.assertIsNone(_wake_word_to_kws_line("小喵", {"x", "iǎo"}))

    def test_build_keywords_file_keeps_only_encodable_words(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            model_dir = Path(tmp) / "model"
            model_dir.mkdir()
            (model_dir / "tokens.txt").write_text(
                "x 1\niǎo 2\nm 3\niāo 4\n", encoding="utf-8"
            )
            old = os.environ.get("PERSONAI_DATA_DIR")
            os.environ["PERSONAI_DATA_DIR"] = tmp
            try:
                out = build_kws_keywords_file(["小喵", "你好"], model_dir)
                self.assertIsNotNone(out)
                content = out.read_text("utf-8")
                self.assertIn("x iǎo m iāo @小喵", content)
                # 你(n ǐ)的 token 不在表里 → 该词跳过,不写坏 keywords 文件
                self.assertNotIn("@你好", content)
            finally:
                if old is None:
                    os.environ.pop("PERSONAI_DATA_DIR", None)
                else:
                    os.environ["PERSONAI_DATA_DIR"] = old

    def test_build_returns_none_when_no_word_encodable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            model_dir = Path(tmp) / "model"
            model_dir.mkdir()
            (model_dir / "tokens.txt").write_text("a 1\n", encoding="utf-8")
            old = os.environ.get("PERSONAI_DATA_DIR")
            os.environ["PERSONAI_DATA_DIR"] = tmp
            try:
                self.assertIsNone(build_kws_keywords_file(["小喵"], model_dir))
            finally:
                if old is None:
                    os.environ.pop("PERSONAI_DATA_DIR", None)
                else:
                    os.environ["PERSONAI_DATA_DIR"] = old


_REAL_KWS_DIR = (
    Path(__file__).resolve().parent.parent
    / ".personai"
    / "speech-models"
    / "sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01"
)


@unittest.skipUnless(_REAL_KWS_DIR.is_dir(), "KWS 模型未下载,跳过冒烟测试")
class KwsSmokeTests(unittest.TestCase):
    """真模型冒烟:默认唤醒词能编译出关键词文件并成功构建 KeywordSpotter。"""

    def test_spotter_builds_with_default_wake_words(self) -> None:
        import sherpa_onnx

        with tempfile.TemporaryDirectory() as tmp:
            old = os.environ.get("PERSONAI_DATA_DIR")
            os.environ["PERSONAI_DATA_DIR"] = tmp
            try:
                keywords = build_kws_keywords_file(["小喵", "悠小喵"], _REAL_KWS_DIR)
                self.assertIsNotNone(keywords)
                self.assertIn("@小喵", keywords.read_text("utf-8"))
                files = _kws_model_files(_REAL_KWS_DIR)
                self.assertIsNotNone(files)
                spotter = sherpa_onnx.KeywordSpotter(
                    tokens=str(_REAL_KWS_DIR / "tokens.txt"),
                    encoder=str(files[0]),
                    decoder=str(files[1]),
                    joiner=str(files[2]),
                    keywords_file=str(keywords),
                    num_threads=1,
                )
                stream = spotter.create_stream()
                self.assertIsNotNone(stream)
            finally:
                if old is None:
                    os.environ.pop("PERSONAI_DATA_DIR", None)
                else:
                    os.environ["PERSONAI_DATA_DIR"] = old


class _FakeSpotter:
    def create_stream(self):
        return object()


class KwsAsyncArmTests(unittest.TestCase):
    """KWS 异步装门:冷构建不冻主线程、迟到结果作废、缓存命中同步装。"""

    @classmethod
    def setUpClass(cls) -> None:
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance()
        cls._app = app if isinstance(app, QApplication) else QApplication([])

    def setUp(self) -> None:
        from personai import speech_input as si_mod

        self._mod = si_mod
        si_mod._kws_cache.clear()
        self._tmp = tempfile.TemporaryDirectory()
        self.model_dir = Path(self._tmp.name) / "model"
        self.model_dir.mkdir()
        self.keywords = Path(self._tmp.name) / "kws-keywords.txt"
        self.keywords.write_text("x iǎo m iāo @小喵\n", encoding="utf-8")

    def tearDown(self) -> None:
        self._mod._kws_cache.clear()
        self._tmp.cleanup()

    def _make_input(self):
        from personai.speech_input import SpeechInput

        si = SpeechInput()
        # 模拟 start_recording 进行到装门那一步的状态
        si._recording = True
        si._wait_forever = True
        return si

    def _spin_until(self, cond, timeout: float = 2.0) -> None:
        from PySide6.QtCore import QCoreApplication

        deadline = time.monotonic() + timeout
        while not cond() and time.monotonic() < deadline:
            QCoreApplication.processEvents()
            time.sleep(0.005)

    _CFG = {"speechWakeWordRequired": True, "speechWakeWords": ["小喵"]}

    def test_cold_build_installs_async_without_blocking(self) -> None:
        release = threading.Event()

        def slow_loader(model_dir, keywords):
            release.wait(5.0)
            return _FakeSpotter()

        si = self._make_input()
        with patch.object(
            self._mod, "resolve_kws_model_dir", return_value=self.model_dir
        ), patch.object(
            self._mod, "build_kws_keywords_file", return_value=self.keywords
        ), patch.object(self._mod, "_load_kws_spotter", side_effect=slow_loader):
            t0 = time.monotonic()
            si._arm_kws(dict(self._CFG))
            # 构建在后台:调用立即返回,门处于 pending
            self.assertLess(time.monotonic() - t0, 0.5)
            self.assertTrue(si._kws_pending)
            self.assertTrue(si.kws_armed, "pending 期间也算带门")
            self.assertIsNone(si._kws_stream)

            release.set()
            self._spin_until(lambda: si._kws_stream is not None)
        self.assertIsNotNone(si._kws_stream, "构建完成后应装门")
        self.assertFalse(si._kws_pending)

    def test_cancel_discards_late_build(self) -> None:
        release = threading.Event()

        def slow_loader(model_dir, keywords):
            release.wait(5.0)
            return _FakeSpotter()

        si = self._make_input()
        with patch.object(
            self._mod, "resolve_kws_model_dir", return_value=self.model_dir
        ), patch.object(
            self._mod, "build_kws_keywords_file", return_value=self.keywords
        ), patch.object(self._mod, "_load_kws_spotter", side_effect=slow_loader):
            si._arm_kws(dict(self._CFG))
            self.assertTrue(si._kws_pending)
            si.cancel()  # 构建期间用户停了监听
            self.assertFalse(si._kws_pending)
            release.set()
            self._spin_until(lambda: False, timeout=0.3)  # 给迟到信号机会送达
        self.assertIsNone(si._kws_stream, "cancel 后迟到的构建结果必须作废")

    def test_build_failure_falls_back_silently(self) -> None:
        si = self._make_input()
        with patch.object(
            self._mod, "resolve_kws_model_dir", return_value=self.model_dir
        ), patch.object(
            self._mod, "build_kws_keywords_file", return_value=self.keywords
        ), patch.object(
            self._mod, "_load_kws_spotter", side_effect=RuntimeError("模型损坏")
        ):
            si._arm_kws(dict(self._CFG))
            self._spin_until(lambda: not si._kws_pending)
        self.assertFalse(si._kws_pending)
        self.assertIsNone(si._kws_stream)
        self.assertFalse(si.kws_armed, "失败后回退无门(文本匹配)链路")

    def test_warm_cache_installs_synchronously(self) -> None:
        key = self._mod._kws_cache_key(self.model_dir, self.keywords)
        self._mod._kws_cache[key] = _FakeSpotter()
        si = self._make_input()
        with patch.object(
            self._mod, "resolve_kws_model_dir", return_value=self.model_dir
        ), patch.object(
            self._mod, "build_kws_keywords_file", return_value=self.keywords
        ):
            si._arm_kws(dict(self._CFG))
        self.assertIsNotNone(si._kws_stream, "缓存命中应同步装门,零 pending 窗口")
        self.assertFalse(si._kws_pending)

    def test_audio_dropped_while_pending(self) -> None:
        si = self._make_input()
        si._kws_pending = True

        class _IO:
            def readAll(self):
                return b"\x01\x02" * 100

        si._device_io = _IO()
        si._read_available()
        self.assertEqual(len(si._raw), 0, "门未就绪时音频不许积累进 ASR 缓冲")
        self.assertFalse(si._heard_voice)


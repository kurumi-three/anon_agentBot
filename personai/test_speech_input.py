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
    VAD_NOISE_FLOOR_PRIOR,
    VAD_ONSET_OVER_NOISE,
    VAD_UNGATED_MIN_ONSET,
    SpeechConfig,
    _kws_model_files,
    _wake_word_to_kws_line,
    build_kws_keywords_file,
    confirm_voice_onset,
    extract_wake_command,
    pcm_to_mono16,
    pcm_rms,
    resolve_speech_config,
    transcribe_wav,
    ungated_onset,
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


class UngatedVadTests(unittest.TestCase):
    """免唤醒续聊没有 KWS 门:起说门要抬高,并要求持续超门才算开口。"""

    def test_ungated_onset_is_above_normal_onset(self) -> None:
        onset, _ = vad_thresholds(DEFAULT_SILENCE_THRESHOLD, 0.0)
        self.assertGreater(ungated_onset(onset, 0.0), onset)

    def test_ungated_onset_has_absolute_floor(self) -> None:
        # 极安静房间也不能把门降到近讲以下,否则远处电视就能进 ASR
        self.assertGreaterEqual(ungated_onset(0.001, 0.0), VAD_UNGATED_MIN_ONSET)

    def test_ungated_onset_follows_noise_floor(self) -> None:
        loud = ungated_onset(0.02, 0.06)
        self.assertGreater(loud, ungated_onset(0.02, VAD_NOISE_FLOOR_PRIOR))

    def test_ungated_onset_floor_is_overridable(self) -> None:
        """增益偏低的麦克风要能把这道绝对下限调下来。

        默认 0.05 会把「正常音量但电平偏低」的用户一起挡在续聊窗口外面,
        表现是说完话接着说还得再叫一遍唤醒词。注意噪声底先验(0.012×4=0.048)
        曾经是个隐藏下限,会让这个配置形同虚设——这条钉的就是它。
        """
        self.assertAlmostEqual(ungated_onset(0.001, 0.0, 0.03), 0.03)
        self.assertGreaterEqual(
            ungated_onset(0.001, 0.0, 0.08), 0.08, "调高也要生效"
        )

    def test_default_ungated_onset_unchanged(self) -> None:
        # 放开可配性不能顺手改了默认行为
        self.assertAlmostEqual(
            ungated_onset(0.001, 0.0), VAD_UNGATED_MIN_ONSET
        )

    def test_measured_noise_floor_still_raises_gate(self) -> None:
        # 放宽绝对下限不等于放弃自适应:嘈杂环境仍按**实测**噪声底抬门
        self.assertAlmostEqual(ungated_onset(0.001, 0.06, 0.01), 0.24)

    def test_single_loud_spike_does_not_start_recording(self) -> None:
        # 关门/键盘是一瞬间的尖峰:第一帧只登记候选,不开口
        confirmed, started = confirm_voice_onset(0.5, 0.05, 0.0, 100.0, 0.2)
        self.assertFalse(confirmed)
        self.assertGreater(started, 0.0)
        # 紧接着掉回噪声 → 候选作废
        confirmed, started = confirm_voice_onset(0.001, 0.05, started, 100.05, 0.2)
        self.assertFalse(confirmed)
        self.assertEqual(started, 0.0)

    def test_sustained_voice_confirms_onset(self) -> None:
        confirmed, started = confirm_voice_onset(0.2, 0.05, 0.0, 100.0, 0.2)
        self.assertFalse(confirmed)
        confirmed, _ = confirm_voice_onset(0.2, 0.05, started, 100.25, 0.2)
        self.assertTrue(confirmed)

    def test_long_chunk_confirms_immediately(self) -> None:
        # Qt 有时一次吐出比 hold 还长的整块,按块时长回算,不能漏掉近讲
        confirmed, _ = confirm_voice_onset(0.2, 0.05, 0.0, 100.0, 0.2, chunk_seconds=0.4)
        self.assertTrue(confirmed)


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
                from personai import speech_input as speech
                speech._kws_cache.clear()
                self.addCleanup(speech._kws_cache.clear)
                with patch.object(sherpa_onnx, 'KeywordSpotter', wraps=sherpa_onnx.KeywordSpotter) as create:
                    spotter = speech._load_kws_spotter(_REAL_KWS_DIR, keywords)
                    self.assertIs(spotter, speech._load_kws_spotter(_REAL_KWS_DIR, keywords))
                    create.assert_called_once()
                    self.assertEqual(create.call_args.kwargs['num_threads'], 1)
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

    def test_gate_ignores_ambient_audio_without_wake(self) -> None:
        # 带门未命中:环境音只喂 KWS,一个字节都不能进 ASR 缓冲
        si = self._make_input()
        si._kws_stream = object()
        si._kws_spotter = object()
        si._kws_fired = False
        si._allow_ungated_vad = False
        fed = []

        class _IO:
            def readAll(self):
                return b"\x01\x02" * 100

        si._device_io = _IO()
        with patch.object(si, "_feed_kws", side_effect=lambda c: fed.append(c)):
            si._read_available()
        self.assertTrue(fed, "音频应喂给 KWS")
        self.assertEqual(len(si._raw), 0, "未命中唤醒词时环境音不进 ASR")
        self.assertFalse(si._heard_voice)


class FollowupGateTests(unittest.TestCase):
    """免唤醒续聊:门要照架,只是额外允许近讲能量开口。"""

    @classmethod
    def setUpClass(cls) -> None:
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance()
        cls._app = app if isinstance(app, QApplication) else QApplication([])

    def test_skip_wake_gate_still_arms_kws(self) -> None:
        from personai import speech_input as si_mod
        from personai.speech_input import SpeechInput

        si = SpeechInput()
        armed: list[dict] = []

        class _FakeSignal:
            def connect(self, *_a, **_k):
                return None

        class _FakeStream:
            readyRead = _FakeSignal()

            def readAll(self):
                return b""

        fake_stream = _FakeStream()

        class _FakeSource:
            def __init__(self, *a, **k) -> None:
                pass

            def start(self):
                return fake_stream

            def stop(self):
                pass

        class _FakeDevice:
            def isNull(self):
                return False

            def isFormatSupported(self, _fmt):
                return True

        with patch.object(si_mod.QMediaDevices, "defaultAudioInput", staticmethod(lambda: _FakeDevice())), \
            patch.object(si_mod, "QAudioSource", _FakeSource), \
            patch.object(si_mod, "load_app_config", return_value={}), \
            patch.object(SpeechInput, "_arm_kws", lambda self, cfg: armed.append(cfg)), \
            patch.object(si_mod, "_qt_sample_format_name", return_value="int16"):
            ok = si.start_recording(wait_forever=True, skip_wake_gate=True)

        self.assertTrue(ok)
        self.assertTrue(armed, "续聊窗口内仍必须架 KWS 门")
        self.assertTrue(si._allow_ungated_vad, "续聊窗口内允许近讲能量开口")
        self.assertTrue(si.ungated_vad_open, "chat_panel 据此判断是否需要重启监听")
        si.cancel()
        self.assertFalse(si.ungated_vad_open, "停止监听后近讲门必须归零")



class AudioLinkWatchdogTests(unittest.TestCase):
    """采集链路死掉必须自愈。

    睡眠唤醒后 USB 声卡重枚举、耳机被拔、驱动重置,都会让 readyRead 不再触发。
    修复前 _recording 一直是 True,chat_panel 以为还在听——桌宠看着在运行,
    其实已经聋了,而且永远不会自己恢复。
    """

    @classmethod
    def setUpClass(cls) -> None:
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance()
        cls._app = app if isinstance(app, QApplication) else QApplication([])

    def _idle_recorder(self):
        from personai.speech_input import SpeechInput

        si = SpeechInput()
        si._recording = True
        si._wait_forever = True
        si._started_at = time.monotonic()
        si._last_voice_at = si._started_at
        return si

    def test_stalled_capture_triggers_reconnect(self) -> None:
        from personai.speech_input import AUDIO_STALL_SECONDS

        si = self._idle_recorder()
        failures: list[str] = []
        si.failed.connect(failures.append)
        si._last_chunk_at = time.monotonic() - AUDIO_STALL_SECONDS - 1

        si._check_endpoint()

        self.assertTrue(failures, "链路断了必须报错,好让常驻监听被重新拉起")
        self.assertFalse(si._recording, "必须收摊,否则下次不会重启")

    def test_fresh_audio_does_not_trip_watchdog(self) -> None:
        si = self._idle_recorder()
        failures: list[str] = []
        si.failed.connect(failures.append)
        si._last_chunk_at = time.monotonic()

        si._check_endpoint()

        self.assertEqual(failures, [], "还在收音就不许判掉线")
        self.assertTrue(si._recording)

    def test_watchdog_waits_for_first_chunk(self) -> None:
        # _last_chunk_at=0 表示还没收到过音频,别在启动瞬间就误判
        si = self._idle_recorder()
        failures: list[str] = []
        si.failed.connect(failures.append)
        si._last_chunk_at = 0.0

        si._check_endpoint()

        self.assertEqual(failures, [])

    def test_manual_stop_is_not_device_loss(self) -> None:
        si = self._idle_recorder()
        failures: list[str] = []
        si.failed.connect(failures.append)
        si._stopping = True

        si._on_audio_state_changed(None)

        self.assertEqual(failures, [], "自己停的不能当成设备掉线")

    def test_one_shot_recording_is_not_watchdogged(self) -> None:
        # 非常驻录音有 NO_SPEECH_TIMEOUT 兜底,不该被看门狗抢先接管
        from personai.speech_input import AUDIO_STALL_SECONDS

        si = self._idle_recorder()
        si._wait_forever = False
        failures: list[str] = []
        si.failed.connect(failures.append)
        si._last_chunk_at = time.monotonic() - AUDIO_STALL_SECONDS - 1
        si._started_at = time.monotonic()

        si._check_endpoint()

        self.assertEqual(failures, [])

"""麦克风语音输入：Qt 录音 → WAV → OpenAI 兼容语音转写。"""
from __future__ import annotations

import threading
import time
import wave
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Optional

import httpx
import numpy as np
from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtMultimedia import QAudioFormat, QAudioSource, QMediaDevices

from .config import get_personai_dir, load_app_config
from .log import get_logger
from .provider_client import Provider, load_providers

_log = get_logger("speech_input")

DEFAULT_SPEECH_MODEL = "whisper-1"
DEFAULT_LANGUAGE = "zh"
MAX_RECORDING_MS = 30_000
MIN_RECORDING_SECONDS = 0.25
DEFAULT_LOCAL_MODEL = "sherpa-onnx-paraformer-zh-2023-09-14"
FALLBACK_LOCAL_MODEL = "sherpa-onnx-streaming-zipformer-zh-14M-2023-02-23"
DEFAULT_SILENCE_SECONDS = 1.0
DEFAULT_SILENCE_THRESHOLD = 0.018
NO_SPEECH_TIMEOUT_SECONDS = 8.0


def extract_wake_command(
    text: str, wake_words: list[str], *, required: bool = True
) -> Optional[str]:
    """从识别文本中移除唤醒词；未命中且 required 时返回 None。"""
    value = " ".join((text or "").split()).strip()
    if not value:
        return None
    if not required:
        return value
    for word in sorted((w.strip() for w in wake_words if w.strip()), key=len, reverse=True):
        if word not in value:
            continue
        command = value.replace(word, "", 1)
        command = re.sub(r"^[\s,，。.!！?？、:：]+|[\s,，。.!！?？、:：]+$", "", command)
        return command or "你在吗？"
    return None


@dataclass(frozen=True)
class SpeechConfig:
    base_url: str
    api_key: str
    model: str
    language: str = DEFAULT_LANGUAGE


def resolve_speech_config() -> SpeechConfig:
    """语音专用 Provider → 默认 Provider → 首个启用 Provider。"""
    app = load_app_config()
    providers = [p for p in load_providers() if p.enabled]
    wanted = app.get("speechProviderId") or app.get("selectedProviderId")
    provider: Optional[Provider] = None
    if wanted:
        provider = next((p for p in providers if p.id == wanted), None)
    if provider is None:
        provider = next(iter(providers), None)
    if provider is None or not provider.base_url:
        raise ValueError("没有可用于语音识别的 Provider，请先在模型设置中配置。")
    model = str(app.get("speechModel") or DEFAULT_SPEECH_MODEL).strip()
    language = str(app.get("speechLanguage") or DEFAULT_LANGUAGE).strip()
    return SpeechConfig(
        provider.base_url,
        provider.api_key,
        model or DEFAULT_SPEECH_MODEL,
        language or DEFAULT_LANGUAGE,
    )


def transcribe_wav(path: Path, config: Optional[SpeechConfig] = None) -> str:
    """调用 OpenAI 兼容 /audio/transcriptions，返回识别文本。"""
    cfg = config or resolve_speech_config()
    headers = {"Authorization": f"Bearer {cfg.api_key}"} if cfg.api_key else {}
    data = {"model": cfg.model}
    if cfg.language:
        data["language"] = cfg.language
    try:
        with path.open("rb") as audio:
            response = httpx.post(
                cfg.base_url.rstrip("/") + "/audio/transcriptions",
                headers=headers,
                data=data,
                files={"file": (path.name, audio, "audio/wav")},
                timeout=60.0,
            )
    except httpx.TimeoutException as e:
        raise RuntimeError("语音识别超时，请检查网络或转写模型。") from e
    except httpx.HTTPError as e:
        raise RuntimeError(f"语音识别连接失败：{e}") from e
    if response.status_code >= 400:
        detail = response.text.strip().replace("\n", " ")[:240]
        raise RuntimeError(f"语音识别失败（{response.status_code}）：{detail}")
    try:
        text = response.json().get("text", "")
    except (ValueError, AttributeError) as e:
        raise RuntimeError("语音识别响应不是有效 JSON。") from e
    if not isinstance(text, str) or not text.strip():
        raise RuntimeError("没有识别到有效语音。")
    return text.strip()


def resolve_local_model_dir() -> Path:
    cfg = load_app_config()
    configured = cfg.get("speechLocalModelPath")
    if isinstance(configured, str) and configured.strip():
        path = Path(configured)
    else:
        path = get_personai_dir() / "speech-models" / DEFAULT_LOCAL_MODEL
        if not path.is_dir():
            path = get_personai_dir() / "speech-models" / FALLBACK_LOCAL_MODEL
    if (path / "model.int8.onnx").is_file():
        required = ("tokens.txt", "model.int8.onnx")
    else:
        required = (
            "tokens.txt",
            "encoder-epoch-99-avg-1.int8.onnx",
            "decoder-epoch-99-avg-1.int8.onnx",
            "joiner-epoch-99-avg-1.int8.onnx",
        )
    missing = [name for name in required if not (path / name).is_file()]
    if missing:
        raise FileNotFoundError(
            f"本地语音模型不完整：{path}（缺少 {', '.join(missing)}）"
        )
    return path


@lru_cache(maxsize=2)
def _load_local_recognizer(model_dir: str):
    import sherpa_onnx

    path = Path(model_dir)
    if (path / "model.int8.onnx").is_file():
        recognizer = sherpa_onnx.OfflineRecognizer.from_paraformer(
            paraformer=str(path / "model.int8.onnx"),
            tokens=str(path / "tokens.txt"),
            num_threads=2,
        )
        return "paraformer", recognizer
    recognizer = sherpa_onnx.OnlineRecognizer.from_transducer(
        tokens=str(path / "tokens.txt"),
        encoder=str(path / "encoder-epoch-99-avg-1.int8.onnx"),
        decoder=str(path / "decoder-epoch-99-avg-1.int8.onnx"),
        joiner=str(path / "joiner-epoch-99-avg-1.int8.onnx"),
        num_threads=2,
        enable_endpoint_detection=True,
        rule1_min_trailing_silence=1.8,
        rule2_min_trailing_silence=0.8,
        rule3_min_utterance_length=15.0,
    )
    return "zipformer", recognizer


def transcribe_pcm_local(pcm: bytes) -> str:
    """用本地 sherpa-onnx 模型识别 16 kHz 单声道 Int16 PCM。"""
    if not pcm:
        raise RuntimeError("没有录到有效声音。")
    model_dir = resolve_local_model_dir()
    model_type, recognizer = _load_local_recognizer(str(model_dir))
    stream = recognizer.create_stream()
    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
    if model_type == "paraformer":
        stream.accept_waveform(16_000, samples)
        recognizer.decode_stream(stream)
        text = stream.result.text.strip()
        if not text:
            raise RuntimeError("没有识别到有效语音。")
        return text
    for offset in range(0, len(samples), 1600):
        stream.accept_waveform(16_000, samples[offset : offset + 1600])
        while recognizer.is_ready(stream):
            recognizer.decode_stream(stream)
    stream.accept_waveform(16_000, np.zeros(16_000, dtype=np.float32))
    while recognizer.is_ready(stream):
        recognizer.decode_stream(stream)
    text = recognizer.get_result(stream).strip()
    if not text:
        raise RuntimeError("没有识别到有效语音。")
    return text


def pcm_to_mono16(
    raw: bytes,
    sample_format: str,
    channels: int,
    sample_rate: int,
    target_rate: int = 16_000,
) -> bytes:
    """把 Qt 设备 PCM 转成 16 kHz 单声道 Int16；纯函数，便于测试。"""
    if not raw or channels <= 0 or sample_rate <= 0:
        return b""
    formats = {
        "uint8": (np.dtype("u1"), lambda x: (x.astype(np.float32) - 128.0) / 128.0),
        "int16": (np.dtype("<i2"), lambda x: x.astype(np.float32) / 32768.0),
        "int32": (np.dtype("<i4"), lambda x: x.astype(np.float32) / 2147483648.0),
        "float32": (np.dtype("<f4"), lambda x: x.astype(np.float32)),
    }
    if sample_format not in formats:
        raise ValueError(f"不支持的录音采样格式：{sample_format}")
    dtype, normalize = formats[sample_format]
    usable = len(raw) - (len(raw) % dtype.itemsize)
    samples = np.frombuffer(raw[:usable], dtype=dtype)
    frame_count = len(samples) // channels
    if frame_count <= 0:
        return b""
    samples = samples[: frame_count * channels].reshape(frame_count, channels)
    mono = np.clip(normalize(samples).mean(axis=1), -1.0, 1.0)

    if sample_rate != target_rate and len(mono) > 1:
        target_count = max(1, round(len(mono) * target_rate / sample_rate))
        positions = np.linspace(0, len(mono) - 1, target_count)
        mono = np.interp(positions, np.arange(len(mono)), mono)
    return (np.clip(mono, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()


def pcm_rms(
    raw: bytes, sample_format: str, channels: int, sample_rate: int
) -> float:
    """返回 0~1 音量 RMS，供静音端点检测使用。"""
    pcm = pcm_to_mono16(
        raw, sample_format, channels, sample_rate, target_rate=sample_rate
    )
    if not pcm:
        return 0.0
    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
    return float(np.sqrt(np.mean(samples * samples)))


def _qt_sample_format_name(fmt: QAudioFormat) -> str:
    mapping = {
        QAudioFormat.SampleFormat.UInt8: "uint8",
        QAudioFormat.SampleFormat.Int16: "int16",
        QAudioFormat.SampleFormat.Int32: "int32",
        QAudioFormat.SampleFormat.Float: "float32",
    }
    name = mapping.get(fmt.sampleFormat())
    if not name:
        raise ValueError("系统麦克风返回了不支持的采样格式。")
    return name


class SpeechInput(QObject):
    """点击开始/结束录音；结束后在线程中转写并通过信号返回文本。"""

    recording_changed = Signal(bool)
    recognizing_changed = Signal(bool)
    voice_detected = Signal()
    transcribed = Signal(str)
    failed = Signal(str)
    _worker_done = Signal(str, int)
    _worker_failed = Signal(str, int)

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._source: Optional[QAudioSource] = None
        self._device_io = None
        self._format: Optional[QAudioFormat] = None
        self._raw = bytearray()
        self._started_at = 0.0
        self._seq = 0
        self._recording = False
        self._recognizing = False
        self._wait_forever = False
        self._heard_voice = False
        self._last_voice_at = 0.0
        self._voice_started_at = 0.0
        self._silence_seconds = DEFAULT_SILENCE_SECONDS
        self._silence_threshold = DEFAULT_SILENCE_THRESHOLD
        self._max_timer = QTimer(self)
        self._max_timer.setSingleShot(True)
        self._max_timer.timeout.connect(self.stop_and_transcribe)
        self._endpoint_timer = QTimer(self)
        self._endpoint_timer.setInterval(100)
        self._endpoint_timer.timeout.connect(self._check_endpoint)
        self._worker_done.connect(self._on_worker_done)
        self._worker_failed.connect(self._on_worker_failed)

    @property
    def is_recording(self) -> bool:
        return self._recording

    @property
    def is_recognizing(self) -> bool:
        return self._recognizing

    def start_recording(self, *, wait_forever: bool = False) -> bool:
        if self._recording or self._recognizing:
            return False
        device = QMediaDevices.defaultAudioInput()
        if device.isNull():
            self.failed.emit("没有检测到可用麦克风。")
            return False

        requested = QAudioFormat()
        requested.setSampleRate(16_000)
        requested.setChannelCount(1)
        requested.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        fmt = requested if device.isFormatSupported(requested) else device.preferredFormat()
        try:
            _qt_sample_format_name(fmt)
            source = QAudioSource(device, fmt, self)
            stream = source.start()
            if stream is None:
                raise RuntimeError("无法打开麦克风设备。")
        except Exception as e:  # noqa: BLE001
            self.failed.emit(str(e))
            return False

        self._source = source
        self._device_io = stream
        self._format = fmt
        self._raw.clear()
        self._started_at = time.monotonic()
        self._wait_forever = bool(wait_forever)
        self._heard_voice = False
        self._last_voice_at = self._started_at
        self._voice_started_at = 0.0
        cfg = load_app_config()
        self._silence_seconds = max(
            0.4, float(cfg.get("speechSilenceSeconds", DEFAULT_SILENCE_SECONDS))
        )
        self._silence_threshold = max(
            0.001,
            float(cfg.get("speechSilenceThreshold", DEFAULT_SILENCE_THRESHOLD)),
        )
        self._recording = True
        stream.readyRead.connect(self._read_available)
        if not self._wait_forever:
            self._max_timer.start(MAX_RECORDING_MS)
        self._endpoint_timer.start()
        _log.info("麦克风监听已启动（常驻=%s）", self._wait_forever)
        self.recording_changed.emit(True)
        return True

    def _read_available(self) -> None:
        if self._device_io is None:
            return
        chunk = bytes(self._device_io.readAll())
        if not chunk:
            return
        level = 0.0
        if self._format is not None:
            try:
                level = pcm_rms(
                    chunk,
                    _qt_sample_format_name(self._format),
                    self._format.channelCount(),
                    self._format.sampleRate(),
                )
            except Exception:  # noqa: BLE001
                pass

        now = time.monotonic()
        if not self._heard_voice:
            if level >= self._silence_threshold:
                self._heard_voice = True
                self._voice_started_at = now
                self._last_voice_at = now
                self._raw.extend(chunk)
                # 常驻等待期间不设时限；真正听到声音后才限制单句话最长 30 秒。
                if self._wait_forever:
                    self._max_timer.start(MAX_RECORDING_MS)
                _log.info("检测到用户开始说话")
                self.voice_detected.emit()
            elif not self._wait_forever:
                self._raw.extend(chunk)
            return

        self._raw.extend(chunk)
        if level >= self._silence_threshold:
            self._last_voice_at = now

    def _check_endpoint(self) -> None:
        if not self._recording:
            return
        now = time.monotonic()
        elapsed = now - self._started_at
        if not self._heard_voice:
            if self._wait_forever:
                return
            if elapsed >= NO_SPEECH_TIMEOUT_SECONDS:
                self.cancel()
                self.failed.emit("没有听到说话，请靠近麦克风再试。")
            return
        if elapsed >= 0.6 and now - self._last_voice_at >= self._silence_seconds:
            self.stop_and_transcribe()

    def stop_and_transcribe(self) -> None:
        if not self._recording:
            return
        self._read_available()
        self._max_timer.stop()
        self._endpoint_timer.stop()
        if self._source is not None:
            self._source.stop()
        duration = time.monotonic() - (
            self._voice_started_at or self._started_at
        )
        self._recording = False
        self._wait_forever = False
        self.recording_changed.emit(False)

        raw = bytes(self._raw)
        fmt = self._format
        self._source = None
        self._device_io = None
        self._format = None
        self._raw.clear()
        if duration < MIN_RECORDING_SECONDS or not raw or fmt is None:
            self.failed.emit("录音太短，请重新说一次。")
            return

        try:
            pcm = pcm_to_mono16(
                raw,
                _qt_sample_format_name(fmt),
                fmt.channelCount(),
                fmt.sampleRate(),
            )
        except Exception as e:  # noqa: BLE001
            self.failed.emit(f"录音转换失败：{e}")
            return
        if not pcm:
            self.failed.emit("没有录到有效声音。")
            return
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
        _log.info(
            "录音片段结束：%.2fs，RMS=%.4f，峰值=%.4f",
            duration,
            float(np.sqrt(np.mean(samples * samples))),
            float(np.max(np.abs(samples))),
        )

        self._seq += 1
        seq = self._seq
        self._recognizing = True
        self.recognizing_changed.emit(True)
        backend = str(load_app_config().get("speechBackend") or "sherpa-onnx")
        if backend == "sherpa-onnx":
            threading.Thread(
                target=self._transcribe_local_worker, args=(pcm, seq), daemon=True
            ).start()
        else:
            out_dir = get_personai_dir() / "speech-cache"
            out_dir.mkdir(parents=True, exist_ok=True)
            path = out_dir / f"input_{seq % 3}.wav"
            with wave.open(str(path), "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(16_000)
                wav.writeframes(pcm)
            threading.Thread(
                target=self._transcribe_worker, args=(path, seq), daemon=True
            ).start()

    def _transcribe_local_worker(self, pcm: bytes, seq: int) -> None:
        try:
            text = transcribe_pcm_local(pcm)
        except Exception as e:  # noqa: BLE001
            _log.warning(f"本地语音识别失败: {e}")
            self._worker_failed.emit(str(e), seq)
            return
        _log.info("本地语音识别成功（%d 字）", len(text))
        self._worker_done.emit(text, seq)

    def _transcribe_worker(self, path: Path, seq: int) -> None:
        try:
            text = transcribe_wav(path)
        except Exception as e:  # noqa: BLE001
            _log.warning(f"语音识别失败: {e}")
            self._worker_failed.emit(str(e), seq)
            return
        self._worker_done.emit(text, seq)

    def _on_worker_done(self, text: str, seq: int) -> None:
        if seq != self._seq:
            return
        self._recognizing = False
        self.recognizing_changed.emit(False)
        self.transcribed.emit(text)

    def _on_worker_failed(self, error: str, seq: int) -> None:
        if seq != self._seq:
            return
        self._recognizing = False
        self.recognizing_changed.emit(False)
        self.failed.emit(error)

    def cancel(self) -> None:
        self._seq += 1
        self._max_timer.stop()
        self._endpoint_timer.stop()
        if self._source is not None:
            self._source.stop()
        was_recording = self._recording
        was_recognizing = self._recognizing
        self._source = None
        self._device_io = None
        self._format = None
        self._raw.clear()
        self._recording = False
        self._recognizing = False
        self._wait_forever = False
        if was_recording:
            self.recording_changed.emit(False)
        if was_recognizing:
            self.recognizing_changed.emit(False)

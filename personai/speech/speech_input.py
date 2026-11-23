"""麦克风语音输入：Qt 录音 → WAV → OpenAI 兼容语音转写。"""
from __future__ import annotations

import threading
import queue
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

from personai.config import get_personai_dir, load_app_config
from personai.common.log import get_logger
from personai.providers.model_config import Provider, load_providers
from personai.speech.model_download import LocalModelMissing, ensure_asr_model

_log = get_logger("speech_input")

try:
    from pypinyin import lazy_pinyin

    _HAS_PINYIN = True
except ImportError:  # pypinyin 缺失时退化为精确匹配,不拦启动
    _HAS_PINYIN = False

DEFAULT_SPEECH_MODEL = "whisper-1"
DEFAULT_LANGUAGE = "zh"
MAX_RECORDING_MS = 30_000
MIN_RECORDING_SECONDS = 0.25
DEFAULT_LOCAL_MODEL = "sherpa-onnx-paraformer-zh-2023-09-14"
FALLBACK_LOCAL_MODEL = "sherpa-onnx-streaming-zipformer-zh-14M-2023-02-23"
DEFAULT_SILENCE_SECONDS = 1.6
DEFAULT_SILENCE_THRESHOLD = 0.018
NO_SPEECH_TIMEOUT_SECONDS = 8.0

# ── 端点检测灵敏度 ──
# 说话时的句间停顿(想词、换气、「嗯…」)常有 1s 以上,静音窗口太短会把一句话
# 切成好几段送去识别。默认给 1.6s,并对刚开口的短句再加宽限。
MIN_VOICED_SECONDS = 0.6  # 开口不足这么久不允许判定结束
SHORT_UTTERANCE_SECONDS = 1.5  # 短于此视为「话还没说开」
SHORT_UTTERANCE_GRACE = 0.5  # 短句额外多等这么久
# 滞回:起说要越过 onset(高门),判定停说要掉到 release(低门)以下。
# 单阈值会让句尾轻声/清辅音(「…的」「…吧」「s/sh」)掉到门下被当成静音。
VAD_RELEASE_RATIO = 0.55  # release = onset 基准 × 此比例
VAD_ONSET_OVER_NOISE = 2.5  # onset 至少为噪声底的这么多倍
VAD_RELEASE_OVER_NOISE = 1.25  # release 至少为噪声底的这么多倍(须 < onset 倍数)
VAD_NOISE_EMA_ALPHA = 0.05  # 噪声底 EMA 系数,只在非语音帧更新
# 未学到房间底噪前,按这个先验算起说门,避免开麦第一帧就把风扇当成人声。
VAD_NOISE_FLOOR_PRIOR = 0.012
# 能量必须连续超过起说门这么久才开口:键盘/关门是尖峰,人声会撑住。
VAD_ONSET_HOLD_SECONDS = 0.16
# 免唤醒续聊没有 KWS 门,电视/旁人说话更容易混进来 → 更高门 + 更长确认。
VAD_UNGATED_ONSET_OVER_NOISE = 4.0
VAD_UNGATED_MIN_ONSET = 0.05
VAD_UNGATED_HOLD_SECONDS = 0.28

# 常驻监听时超过这么久一个音频块都没收到 = 采集链路已死。
# 麦克风即使在安静房间也会持续吐数据(静音也是数据),所以「完全收不到」
# 只可能是设备没了:睡眠唤醒后 USB 声卡重枚举、耳机被拔、驱动重置。
# 不设这道看门狗时表现是「桌宠看着在运行,其实已经聋了」,且永远不会自愈。
AUDIO_STALL_SECONDS = 10.0
KWS_PREROLL_SECONDS = 2.0

_WAKE_EDGE_PUNCT = r"^[\s,，。.!！?？、:：]+|[\s,，。.!！?？、:：]+$"

class _KwsDecodeWorker:
    """在后台线程消费 PCM，避免 sherpa KWS 解码饿死 Qt 重绘。"""

    def __init__(self, spotter, stream, generation: int, on_wake, on_error) -> None:
        self._spotter = spotter
        self._stream = stream
        self._generation = generation
        self._on_wake = on_wake
        self._on_error = on_error
        self._queue: queue.Queue = queue.Queue(maxsize=6)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="kws-decoder", daemon=True)
        self._thread.start()

    def put(self, samples: np.ndarray) -> None:
        self._enqueue(samples)

    def put_pcm(self, chunk: bytes, sample_format: str, channels: int, rate: int) -> None:
        """Only plain bytes/metadata cross threads; never access Qt audio objects here."""
        self._enqueue((chunk, sample_format, channels, rate))

    def _enqueue(self, samples) -> None:
        if self._stop.is_set():
            return
        try:
            self._queue.put_nowait(samples)
        except queue.Full:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._queue.put_nowait(samples)
            except queue.Full:
                pass

    def stop(self) -> None:
        self._stop.set()
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        if self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout=0.25)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                samples = self._queue.get(timeout=0.2)
            except queue.Empty:
                continue
            if samples is None:
                return
            try:
                if isinstance(samples, tuple):
                    pcm = pcm_to_mono16(*samples)
                    if not pcm or self._stop.is_set():
                        continue
                    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
                self._stream.accept_waveform(16_000, samples)
                while not self._stop.is_set() and self._spotter.is_ready(self._stream):
                    self._spotter.decode_stream(self._stream)
                    result = self._spotter.get_result(self._stream)
                    if result:
                        self._spotter.reset_stream(self._stream)
                        self._on_wake(str(result), self._generation)
                        break
            except Exception as exc:
                self._on_error(str(exc), self._generation)
                return


def _toneless_pinyin(text: str) -> str:
    """中文→无声调拼音串(非中文字符原样保留,小写)。"""
    return "".join(lazy_pinyin(text)).lower()


def _edit_distance_capped(a: str, b: str, cap: int) -> int:
    """编辑距离,超过 cap 时提前返回 cap+1。唤醒词拼音很短,DP 开销可忽略。"""
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        best = i
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            v = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            cur.append(v)
            if v < best:
                best = v
        if best > cap:
            return cap + 1
        prev = cur
    return prev[-1]


def _strip_wake(value: str, start: int, length: int) -> str:
    # 唤醒词前的垫词(喂/那个/你好)丢掉,只留后面的命令。
    command = value[start + length :]
    command = re.sub(_WAKE_EDGE_PUNCT, "", command)
    return command or "你在吗？"


# 唤醒词只认句首附近,避免闲聊里提到名字被当成呼叫。
# 「喂/那个/你好」这类垫词最多占 4 个字。
WAKE_MAX_PREFIX_CHARS = 4


def _find_fuzzy_wake(value: str, word: str) -> Optional[tuple[int, int]]:
    """按无声调拼音在句首附近找唤醒词,返回 (起点, 字数)。

    两字词只认同音(编辑距离 0):「小猫」太常见,距离 1 会把闲聊当唤醒。
    同音的「小苗/小妙」仍能兜 ASR 把「喵」写成常用字。三字及以上允许 1 个编辑。
    """
    wp = _toneless_pinyin(word)
    if not wp:
        return None
    cap = 0 if len(word) <= 2 else 1
    n = len(word)
    if n > len(value):
        return None
    max_start = min(WAKE_MAX_PREFIX_CHARS, len(value) - n)
    for i in range(0, max_start + 1):
        window = value[i : i + n]
        if _edit_distance_capped(_toneless_pinyin(window), wp, cap) <= cap:
            return i, n
    return None


def extract_wake_command(
    text: str, wake_words: list[str], *, required: bool = True
) -> Optional[str]:
    """从识别文本中移除唤醒词；未命中且 required 时返回 None。

    先精确子串,再拼音模糊(同音/近音字兜底);都不中才算未唤醒。
    """
    value = " ".join((text or "").split()).strip()
    if not value:
        return None
    if not required:
        return value
    words = sorted((w.strip() for w in wake_words if w.strip()), key=len, reverse=True)
    for word in words:
        idx = value.find(word)
        if 0 <= idx <= WAKE_MAX_PREFIX_CHARS:
            return _strip_wake(value, idx, len(word))
    if _HAS_PINYIN:
        for word in words:
            hit = _find_fuzzy_wake(value, word)
            if hit is not None:
                return _strip_wake(value, hit[0], hit[1])
    return None


# ── KWS 声学唤醒(sherpa-onnx KeywordSpotter) ──
# 常驻监听的结构升级:环境音持续喂给 3.3M 的中文 KWS 模型,命中唤醒词才开始
# 录命令句、才跑完整 ASR。唤醒词以拼音在运行时指定,改词不用重训模型。
# 模型缺失/编译关键词失败时静默回退旧链路(全量 ASR + 文本匹配)。

DEFAULT_KWS_MODEL = "sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01"

_kws_cache: dict[tuple[str, str, float], object] = {}


def _kws_model_files(path: Path) -> Optional[tuple[Path, Path, Path]]:
    """按文件名前缀找 encoder/decoder/joiner(优先 int8 量化版)。"""

    def pick(prefix: str) -> Optional[Path]:
        int8 = sorted(path.glob(f"{prefix}*.int8.onnx"))
        full = [
            p
            for p in sorted(path.glob(f"{prefix}*.onnx"))
            if not p.name.endswith(".int8.onnx")
        ]
        candidates = int8 or full
        return candidates[0] if candidates else None

    encoder, decoder, joiner = pick("encoder"), pick("decoder"), pick("joiner")
    if encoder and decoder and joiner:
        return encoder, decoder, joiner
    return None


def resolve_kws_model_dir() -> Optional[Path]:
    """KWS 模型目录;未启用/缺文件时返回 None(回退全量 ASR + 文本匹配)。"""
    cfg = load_app_config()
    if not bool(cfg.get("speechKwsEnabled", True)):
        return None
    configured = cfg.get("speechKwsModelPath")
    if isinstance(configured, str) and configured.strip():
        path = Path(configured)
    else:
        path = get_personai_dir() / "speech-models" / DEFAULT_KWS_MODEL
    if not (path / "tokens.txt").is_file():
        return None
    if _kws_model_files(path) is None:
        return None
    return path


def _wake_word_to_kws_line(word: str, valid_tokens: set[str]) -> Optional[str]:
    """「小喵」→ "x iǎo m iāo @小喵";含模型不认识的音节则放弃该词。"""
    if not _HAS_PINYIN:
        return None
    from pypinyin import Style, pinyin

    initials = pinyin(word, style=Style.INITIALS, strict=False)
    finals = pinyin(word, style=Style.FINALS_TONE, strict=False)
    parts: list[str] = []
    for ini, fin in zip(initials, finals):
        for token in (ini[0], fin[0]):
            token = (token or "").strip()
            if token:
                parts.append(token)
    if not parts or any(t not in valid_tokens for t in parts):
        return None
    return " ".join(parts) + f" @{word}"


def build_kws_keywords_file(wake_words: list[str], model_dir: Path) -> Optional[Path]:
    """把唤醒词编译成 sherpa-onnx keywords 文件;一个都编不出来则返回 None。"""
    try:
        tokens = {
            line.split()[0]
            for line in (model_dir / "tokens.txt").read_text("utf-8").splitlines()
            if line.strip()
        }
    except OSError:
        return None
    lines: list[str] = []
    for word in wake_words:
        word = str(word or "").strip()
        if not word:
            continue
        line = _wake_word_to_kws_line(word, tokens)
        if line:
            lines.append(line)
        else:
            _log.warning("唤醒词「%s」无法编成 KWS 关键词,已跳过", word)
    if not lines:
        return None
    out = get_personai_dir() / "speech-cache" / "kws-keywords.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


def _kws_threshold() -> float:
    try:
        value = float(load_app_config().get("speechKwsThreshold", 0.55) or 0.55)
    except (TypeError, ValueError):
        value = 0.55
    return max(0.05, min(value, 0.9))


def _kws_cache_key(model_dir: Path, keywords_file: Path) -> tuple[str, str, float]:
    return (str(model_dir), keywords_file.read_text("utf-8"), round(_kws_threshold(), 3))


def _load_kws_spotter(model_dir: Path, keywords_file: Path):
    """构建/复用 KeywordSpotter。同配置复用;配置变了重建并丢旧的。"""
    import sherpa_onnx

    key = _kws_cache_key(model_dir, keywords_file)
    spotter = _kws_cache.get(key)
    if spotter is None:
        files = _kws_model_files(model_dir)
        if files is None:
            raise FileNotFoundError(f"KWS 模型文件不完整: {model_dir}")
        spotter = sherpa_onnx.KeywordSpotter(
            tokens=str(model_dir / "tokens.txt"),
            encoder=str(files[0]),
            decoder=str(files[1]),
            joiner=str(files[2]),
            keywords_file=str(keywords_file),
            # Encoder/decoder/joiner each create an ORT pool. With 2 threads,
            # their idle spin waits keep multiple cores busy between 200 ms
            # audio batches. This small model runs faster than real time on
            # the existing kws-decoder thread; avoid nested worker pools.
            num_threads=1,
            keywords_threshold=key[2],
        )
        _kws_cache.clear()
        _kws_cache[key] = spotter
    return spotter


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
    custom = isinstance(configured, str) and configured.strip()
    if custom:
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
        if custom:
            raise FileNotFoundError(
                f"本地语音模型不完整：{path}（缺少 {', '.join(missing)}）"
            )
        # 默认路径缺模型：走首次启用自动下载，而不是裸报错。
        raise LocalModelMissing(
            "paraformer",
            "本地语音模型尚未下载，首次使用本地语音输入需下载约 234 MB。",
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


def vad_thresholds(base: float, noise_floor: float) -> tuple[float, float]:
    """按配置阈值与实测噪声底算 (起说门, 停说门)。纯函数,便于测试。

    起说门取「配置值」与「噪声底×倍数」的较大者:安静房间沿用配置的灵敏度,
    嘈杂环境自动抬高避免风扇/键盘误触发。停说门明显低于起说门(滞回),
    这样句尾轻声不会被误判成静音,但仍要求高于噪声底,否则环境噪声会让
    端点永远不触发。
    """
    base = max(0.001, float(base))
    floor = max(0.0, float(noise_floor))
    onset = max(base, floor * VAD_ONSET_OVER_NOISE)
    release = max(base * VAD_RELEASE_RATIO, floor * VAD_RELEASE_OVER_NOISE)
    # 数值上兜底:release 必须严格低于 onset,否则滞回退化成单阈值
    return onset, min(release, onset * 0.95)


def ungated_onset(
    base_onset: float,
    noise_floor: float,
    min_onset: float = VAD_UNGATED_MIN_ONSET,
) -> float:
    """免唤醒续聊的起说门:远场电视/旁人通常过不了,近讲人声可以。

    min_onset 是绝对下限,可由 app-config 的 speechNearTalkThreshold 覆盖:
    麦克风增益偏低的机器上,默认 0.05 会把用户正常音量一起挡在外面
    (表现为「说完话接着说,还得再叫一遍唤醒词」)。

    噪声底先验只用于「还没学到房间底噪」时兜底,不能把门顶到用户设定值之上:
    否则 0.012×4=0.048 这个隐藏下限会让 speechNearTalkThreshold 形同虚设。
    **实测到的**噪声底仍然照常抬门——嘈杂环境的防护一点没少。
    """
    prior = min(VAD_NOISE_FLOOR_PRIOR, float(min_onset) / VAD_UNGATED_ONSET_OVER_NOISE)
    floor = max(float(noise_floor), prior)
    return max(float(base_onset), floor * VAD_UNGATED_ONSET_OVER_NOISE, float(min_onset))


def confirm_voice_onset(
    level: float,
    onset: float,
    candidate_started: float,
    now: float,
    hold: float,
    chunk_seconds: float = 0.0,
) -> tuple[bool, float]:
    """能量起说确认:要连续超过 onset 达 hold 秒才算开口。

    返回 (confirmed, new_candidate_started)。candidate_started=0 表示当前没有候选。
    Qt 有时一次吐出超过 hold 的整块,按块时长回算,避免漏检近讲。
    """
    if level < onset:
        return False, 0.0
    started = candidate_started if candidate_started > 0 else now - max(0.0, float(chunk_seconds))
    if now - started >= hold:
        return True, started
    return False, started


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
    model_downloading = Signal(int, int)  # downloaded, total（首次使用本地识别时自动下载模型）
    _worker_done = Signal(str, int)
    _worker_failed = Signal(str, int)
    # KWS 异步装门:构建线程 → 主线程安装(spotter, 代数)
    _kws_built = Signal(object, int)
    _kws_build_failed = Signal(str, int)
    _kws_wake = Signal(str, int)
    _kws_error = Signal(str, int)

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
        self._acoustic_wake_required = False
        self._heard_voice = False
        self._last_voice_at = 0.0
        self._voice_started_at = 0.0
        self._silence_seconds = DEFAULT_SILENCE_SECONDS
        self._silence_threshold = DEFAULT_SILENCE_THRESHOLD
        self._adaptive_vad = True
        # 跨轮保留:开麦第一帧不能从 0 起算,否则风扇/电视立刻越过起说门。
        self._noise_floor = VAD_NOISE_FLOOR_PRIOR
        self._allow_ungated_vad = False
        # 近讲门绝对下限,start_recording 时从 app-config 读(见 ungated_onset)
        self._near_talk_min_onset = VAD_UNGATED_MIN_ONSET
        # 采集链路看门狗:最后一次收到音频块的时刻;0 = 还没开始
        self._last_chunk_at = 0.0
        # 主动 stop 期间忽略设备状态变化,免得把自己的停止当成设备掉线
        self._stopping = False
        self._onset_candidate_at = 0.0
        self._onset_buf = bytearray()
        # 本轮是否只听到唤醒词、命令是合成的「你在吗？」(chat_panel 据此决定
        # 后续片段是拼接还是替换)
        self.last_cycle_checkin = False
        self._kws_spotter = None
        self._kws_stream = None
        self._kws_fired = False
        # KWS 门正在后台构建(首次/配置变更时约 0.5s):期间丢弃音频保持门语义
        self._kws_pending = False
        self._kws_worker = None
        # 音频设备的 readyRead 频率因驱动而异。不要每个小块都在 Qt
        # 主线程跑 KWS 解码，否则聊天打开后可能饿死 Live2D 定时器。
        self._kws_audio_buf = bytearray()
        self._kws_preroll = bytearray()
        self._last_kws_feed_at = 0.0
        # 装门代数:cancel/stop 后迟到的构建结果按代数丢弃
        self._arm_gen = 0
        # 上一轮常驻循环是否由 KWS 声学确认唤醒(chat_panel 读它决定跳过文本门槛)
        self.last_cycle_wake_confirmed = False
        self._max_timer = QTimer(self)
        self._max_timer.setSingleShot(True)
        self._max_timer.timeout.connect(self.stop_and_transcribe)
        self._endpoint_timer = QTimer(self)
        self._endpoint_timer.setInterval(100)
        self._endpoint_timer.timeout.connect(self._check_endpoint)
        self._worker_done.connect(self._on_worker_done)
        self._worker_failed.connect(self._on_worker_failed)
        self._kws_built.connect(self._install_kws)
        self._kws_build_failed.connect(self._on_kws_build_failed)
        self._kws_wake.connect(self._on_kws_wake)
        self._kws_error.connect(self._on_kws_error)

    @property
    def is_recording(self) -> bool:
        return self._recording

    @property
    def is_recognizing(self) -> bool:
        return self._recognizing

    @property
    def kws_armed(self) -> bool:
        """当前循环是否带 KWS 声学门（音频在命中唤醒词前不进 ASR）。

        门正在后台构建时也算带门:期间音频同样不进 ASR。
        """
        return self._kws_stream is not None or self._kws_pending

    def set_acoustic_wake_required(self, required: bool) -> None:
        """Require acoustic wake for background capture while audio is playing."""
        self._acoustic_wake_required = required

    @property
    def is_capturing(self) -> bool:
        """已经听到有效人声、正在积累命令音频（打断它会丢掉用户这句话）。"""
        return self._recording and self._heard_voice

    @property
    def ungated_vad_open(self) -> bool:
        """本轮是否已开近讲能量门(续聊/续说:不喊唤醒词也能开口)。"""
        return self._recording and self._allow_ungated_vad

    def start_recording(
        self, *, wait_forever: bool = False, skip_wake_gate: bool = False
    ) -> bool:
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
            cfg = load_app_config()
            silence_seconds = max(0.4, float(cfg.get("speechSilenceSeconds", DEFAULT_SILENCE_SECONDS)))
            silence_threshold = max(0.001, float(cfg.get("speechSilenceThreshold", DEFAULT_SILENCE_THRESHOLD)))
            _qt_sample_format_name(fmt)
            source = QAudioSource(device, fmt, self)
            self._source = source
            stream = source.start()
            if stream is None:
                raise RuntimeError("无法打开麦克风设备。")
        except Exception as exc:  # noqa: BLE001
            self._release_capture()
            self.failed.emit(str(exc))
            return False

        self._device_io = stream
        self._format = fmt
        self._stopping = False
        self._last_chunk_at = time.monotonic()
        # 不接 stateChanged 信号:PySide6 无法把 QAudio::State 转成 Python 参数,
        # 连上了每次触发都是
        #   TypeError: Cannot call meta function ... QAudio::State cannot be converted
        # 等于白连。改成在 _check_endpoint 里轮询 source.error(),同样能发现掉线。
        self._raw.clear()
        self._started_at = time.monotonic()
        self._wait_forever = bool(wait_forever)
        self._heard_voice = False
        self._last_voice_at = self._started_at
        self._voice_started_at = 0.0
        self._silence_seconds = silence_seconds
        self._silence_threshold = silence_threshold
        self._adaptive_vad = bool(cfg.get("speechAdaptiveVad", True))
        try:
            near_talk = float(
                cfg.get("speechNearTalkThreshold", VAD_UNGATED_MIN_ONSET)
                or VAD_UNGATED_MIN_ONSET
            )
        except (TypeError, ValueError):
            near_talk = VAD_UNGATED_MIN_ONSET
        self._near_talk_min_onset = max(0.005, min(near_talk, 0.3))
        if self._noise_floor <= 0:
            self._noise_floor = VAD_NOISE_FLOOR_PRIOR
        self._allow_ungated_vad = bool(skip_wake_gate)
        self._onset_candidate_at = 0.0
        self._onset_buf.clear()
        self._stop_kws_worker()
        self._kws_spotter = None
        self._kws_stream = None
        self._kws_fired = False
        self._kws_pending = False
        self._kws_audio_buf.clear()
        self._last_kws_feed_at = 0.0
        self._kws_preroll.clear()
        self._arm_gen += 1  # 使上一轮迟到的异步装门结果作废
        self.last_cycle_wake_confirmed = False
        self.last_cycle_checkin = False
        # 常驻监听始终架 KWS:环境音/电视/旁人不能只靠能量进 ASR。
        # skip_wake_gate 只额外打开「近讲能量门」(续聊/续说),不再摘掉唤醒门。
        try:
            if self._wait_forever:
                self._arm_kws(cfg)
                if self._acoustic_wake_required and not self.kws_armed:
                    self.cancel()
                    return False
            stream.readyRead.connect(lambda: self._read_available(source))
        except Exception as exc:  # noqa: BLE001
            self.cancel()
            self.failed.emit(str(exc))
            return False
        self._recording = True
        if not self._wait_forever:
            self._max_timer.start(MAX_RECORDING_MS)
        self._endpoint_timer.start()
        _log.info("麦克风监听已启动（常驻=%s）", self._wait_forever)
        self.recording_changed.emit(True)
        return True

    def _arm_kws(self, cfg: dict) -> None:
        """常驻监听时优先用 KWS 声学唤醒;任何一步不满足都静默回退文本匹配。

        spotter 已热(同配置构建过)时同步装门;冷启动/配置变更时构建要
        ~0.5s,放到后台线程,期间 _kws_pending 丢弃音频保持门语义——
        原先内联构建会把 Qt 主线程冻住半秒。
        """
        if not bool(cfg.get("speechWakeWordRequired", True)):
            return  # 不要求唤醒词 → 沿用「听到声音就识别」
        model_dir = resolve_kws_model_dir()
        if model_dir is None:
            return
        words = cfg.get("speechWakeWords") or ["小喵", "悠小喵"]
        if isinstance(words, str):
            words = [x.strip() for x in words.replace("，", ",").split(",")]
        keywords = build_kws_keywords_file([str(x) for x in words], model_dir)
        if keywords is None:
            return
        try:
            cache_key = _kws_cache_key(model_dir, keywords)
        except OSError:
            return
        if cache_key in _kws_cache:
            # 已热:构建是字典取值,同步装门零等待
            try:
                self._kws_spotter = _load_kws_spotter(model_dir, keywords)
                self._kws_stream = self._kws_spotter.create_stream()
                self._start_kws_worker()
                _log.info("KWS 声学唤醒已启用(%s)", model_dir.name)
            except Exception as exc:  # noqa: BLE001
                self._handle_kws_failure("初始化", str(exc))
            return

        # 冷:后台构建。期间门处于「未就绪」而非「没有」——音频丢弃。
        self._kws_pending = True
        gen = self._arm_gen
        threading.Thread(
            target=self._build_kws_worker,
            args=(model_dir, keywords, gen),
            name="kws-builder",
            daemon=True,
        ).start()

    def _build_kws_worker(self, model_dir: Path, keywords: Path, gen: int) -> None:
        try:
            spotter = _load_kws_spotter(model_dir, keywords)
        except Exception as e:  # noqa: BLE001
            self._kws_build_failed.emit(str(e), gen)
            return
        self._kws_built.emit(spotter, gen)

    def _install_kws(self, spotter: object, gen: int) -> None:
        """主线程:后台构建完成,若本轮监听仍有效则装门。"""
        if gen != self._arm_gen or not self._kws_pending:
            return  # 期间被 cancel/stop/重启过,这个 spotter 留在缓存里下次用
        self._kws_pending = False
        if not (self._recording and self._wait_forever):
            return
        try:
            self._kws_spotter = spotter
            self._kws_stream = spotter.create_stream()
            self._start_kws_worker()
            _log.info("KWS 声学唤醒已启用(后台构建完成)")
        except Exception as exc:  # noqa: BLE001
            self._handle_kws_failure("装门", str(exc))

    def _on_kws_build_failed(self, error: str, gen: int) -> None:
        if gen == self._arm_gen:
            self._handle_kws_failure("初始化", error)

    def _start_kws_worker(self) -> None:
        self._stop_kws_worker()
        if self._kws_spotter is None or self._kws_stream is None:
            return
        self._kws_worker = _KwsDecodeWorker(
            self._kws_spotter,
            self._kws_stream,
            self._arm_gen,
            self._kws_wake.emit,
            self._kws_error.emit,
        )

    def _stop_kws_worker(self) -> None:
        worker = self._kws_worker
        self._kws_worker = None
        if worker is not None:
            worker.stop()

    def _on_kws_wake(self, fired: str, gen: int) -> None:
        if gen != self._arm_gen or not self._recording or self._kws_fired:
            return
        # Once the acoustic gate fires, ASR owns the microphone. Stop the
        # decoder immediately so it cannot consume command audio in parallel.
        self._stop_kws_worker()
        now = time.monotonic()
        self._kws_fired = True
        self.last_cycle_wake_confirmed = True
        self._raw.extend(self._kws_preroll)
        self._kws_preroll.clear()
        self._heard_voice = True
        self._voice_started_at = now
        self._last_voice_at = now
        self._max_timer.start(MAX_RECORDING_MS)
        _log.info("KWS 命中唤醒词:%s", fired.strip())
        self.voice_detected.emit()

    def _on_kws_error(self, error: str, gen: int) -> None:
        if gen == self._arm_gen and not self._kws_fired:
            self._handle_kws_failure("解码", error)

    def _handle_kws_failure(self, stage: str, error: str) -> None:
        self._kws_pending = False
        self._stop_kws_worker()
        self._kws_audio_buf.clear()
        self._kws_spotter = None
        self._kws_stream = None
        if self._acoustic_wake_required and self._wait_forever:
            _log.warning("KWS %s失败，播放期间暂停监听：%s", stage, error)
            if self._recording:
                self.cancel()
        else:
            _log.warning("KWS %s失败，回退文本匹配：%s", stage, error)

    def _feed_kws(self, chunk: bytes) -> None:
        """合批后投递原始音频；格式转换和 KWS 推理均在后台执行。"""
        if self._format is None or self._kws_worker is None:
            return
        self._kws_audio_buf.extend(chunk)
        now = time.monotonic()
        # 合批降低投递次数；不丢弃正常音频，也不减少总推理量。
        if now - self._last_kws_feed_at < 0.20:
            return
        chunk = bytes(self._kws_audio_buf)
        self._kws_audio_buf.clear()
        self._last_kws_feed_at = now
        try:
            self._kws_worker.put_pcm(
                chunk,
                _qt_sample_format_name(self._format),
                self._format.channelCount(),
                self._format.sampleRate(),
            )
        except Exception as exc:
            self._on_kws_error(str(exc), self._arm_gen)
    def _append_kws_preroll(self, chunk: bytes) -> None:
        if not chunk or self._format is None:
            return
        self._kws_preroll.extend(chunk)
        width = {"uint8": 1, "int16": 2, "int32": 4, "float32": 4}.get(
            _qt_sample_format_name(self._format), 2
        )
        max_bytes = int(
            self._format.sampleRate() * KWS_PREROLL_SECONDS
            * max(1, width * self._format.channelCount())
        )
        if len(self._kws_preroll) > max_bytes:
            del self._kws_preroll[:-max_bytes]

    def _read_available(self, source: QAudioSource | None = None) -> None:
        if self._device_io is None or (source is not None and source is not self._source):
            return
        chunk = bytes(self._device_io.readAll())
        if not chunk:
            return
        self._last_chunk_at = time.monotonic()
        # KWS 门后台构建中 → 门未就绪不等于没门:音频照丢,保持唤醒语义
        if self._kws_pending:
            self._append_kws_preroll(chunk)
            return
        # KWS armed 且未命中 → 先喂唤醒检测。未开近讲门时环境音到此为止。
        if self._kws_stream is not None and not self._kws_fired:
            self._append_kws_preroll(chunk)
            self._feed_kws(chunk)
            if self._kws_fired:
                return
            if not self._allow_ungated_vad:
                self._track_noise_from_chunk(chunk)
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

        onset, release = self._current_thresholds()
        ungated = self._allow_ungated_vad and not self._kws_fired
        if ungated:
            onset = ungated_onset(onset, self._noise_floor, self._near_talk_min_onset)
            hold = VAD_UNGATED_HOLD_SECONDS
        else:
            hold = VAD_ONSET_HOLD_SECONDS

        now = time.monotonic()
        if not self._heard_voice:
            confirmed, self._onset_candidate_at = confirm_voice_onset(
                level,
                onset,
                self._onset_candidate_at,
                now,
                hold,
                self._chunk_seconds(chunk),
            )
            if confirmed:
                if self._wait_forever:
                    self._raw.extend(self._onset_buf)
                self._onset_buf.clear()
                self._heard_voice = True
                self._voice_started_at = now
                self._last_voice_at = now
                self._raw.extend(chunk)
                # 常驻等待期间不设时限；真正听到声音后才限制单句话最长 30 秒。
                if self._wait_forever:
                    self._max_timer.start(MAX_RECORDING_MS)
                _log.info("检测到用户开始说话（门限 %.4f）", onset)
                self.voice_detected.emit()
            else:
                if self._onset_candidate_at > 0:
                    self._onset_buf.extend(chunk)
                else:
                    self._onset_buf.clear()
                    self._update_noise_floor(level)
                if not self._wait_forever:
                    self._raw.extend(chunk)
            return

        self._raw.extend(chunk)
        # 滞回:已经在说话时用更低的 release 门,句尾轻声不算静音
        if level >= release:
            self._last_voice_at = now

    def _current_thresholds(self) -> tuple[float, float]:
        if not self._adaptive_vad:
            return self._silence_threshold, self._silence_threshold
        return vad_thresholds(self._silence_threshold, self._noise_floor)

    def _chunk_seconds(self, chunk: bytes) -> float:
        if self._format is None or not chunk:
            return 0.0
        try:
            name = _qt_sample_format_name(self._format)
        except ValueError:
            return 0.0
        width = {"uint8": 1, "int16": 2, "int32": 4, "float32": 4}[name]
        channels = max(1, int(self._format.channelCount()))
        rate = max(1, int(self._format.sampleRate()))
        frames = len(chunk) / (width * channels)
        return frames / rate

    def _track_noise_from_chunk(self, chunk: bytes) -> None:
        if self._format is None:
            return
        try:
            level = pcm_rms(
                chunk,
                _qt_sample_format_name(self._format),
                self._format.channelCount(),
                self._format.sampleRate(),
            )
        except Exception:  # noqa: BLE001
            return
        self._update_noise_floor(level)

    def _update_noise_floor(self, level: float) -> None:
        """静音帧用 EMA 跟踪环境噪声底(开口后不再更新,免得被人声抬高)。"""
        if not self._adaptive_vad:
            return
        a = VAD_NOISE_EMA_ALPHA
        self._noise_floor = (1.0 - a) * self._noise_floor + a * max(0.0, level)

    def _required_silence(self) -> float:
        """判定说完所需的静音时长;刚开口的短句多给一点宽限。

        用户常见节奏是「先说三五个字 → 顿一下想词 → 接着说」,短句后立刻切断
        最容易切在半句上,所以短句额外多等 SHORT_UTTERANCE_GRACE。
        """
        voiced = self._last_voice_at - (self._voice_started_at or self._last_voice_at)
        if voiced < SHORT_UTTERANCE_SECONDS:
            return self._silence_seconds + SHORT_UTTERANCE_GRACE
        return self._silence_seconds

    def _on_audio_state_changed(self, _state=None) -> None:
        """设备报错就主动重连。**当前没有调用方,保留待日后接入。**

        踩过的坑,两次:
        1. 接 Qt 的 stateChanged 信号 —— PySide6 转不了 QAudio::State 参数,
           每次触发都抛 TypeError,等于没接。
        2. 改成在 _check_endpoint(100ms)里轮询 source.error() —— 刚 start()
           的 QAudioSource 就会报非 NoError,于是判定掉线→重连→重建 KWS→
           又判定掉线,**每秒一轮死循环**(实测 107 次)。GUI 线程被这个风暴
           打满,33ms 渲染定时器直接饿死,表现是"立绘不动了"。

        结论:设备是否真的掉线,只认「持续收不到音频数据」这一个判据,
        由 AUDIO_STALL_SECONDS 停摆看门狗负责。错误码不可靠,不再据此判定。
        """
        if self._stopping or not self._recording or self._source is None:
            return
        try:
            from PySide6.QtMultimedia import QAudio

            if self._source.error() == QAudio.Error.NoError:
                return
        except Exception:  # noqa: BLE001 — 拿不到错误码就别乱判掉线
            return
        self._handle_link_lost("麦克风连接中断，正在重连…")

    def _handle_link_lost(self, message: str) -> None:
        """采集链路断了:收摊并报错,由 chat_panel 的失败分支重新拉起常驻监听。"""
        _log.warning("音频采集链路中断：%s", message)
        self.cancel()
        self.failed.emit(message)

    def _check_endpoint(self) -> None:
        if not self._recording:
            return
        now = time.monotonic()
        # 看门狗:常驻监听时长时间收不到任何音频块 = 设备没了(睡眠唤醒最常见)。
        # 放在最前面,因为下面的 _wait_forever 分支会直接 return,永远轮不到检查。
        if (
            self._wait_forever
            and self._last_chunk_at > 0
            and now - self._last_chunk_at >= AUDIO_STALL_SECONDS
        ):
            self._handle_link_lost("麦克风长时间没有数据，正在重连…")
            return
        if not self._heard_voice:
            if self._wait_forever:
                return
            if now - self._started_at >= NO_SPEECH_TIMEOUT_SECONDS:
                self.cancel()
                self.failed.emit("没有听到说话，请靠近麦克风再试。")
            return
        # 从「开口」而不是「开麦」起算:常驻监听可能已空转了几分钟,
        # 用开麦时间会让这道最短保护形同虚设
        voiced_elapsed = now - (self._voice_started_at or self._started_at)
        if voiced_elapsed < MIN_VOICED_SECONDS:
            return
        if now - self._last_voice_at >= self._required_silence():
            self.stop_and_transcribe()

    def _release_capture(self) -> None:
        source, self._source = self._source, None
        self._device_io = None
        self._format = None
        if source is not None:
            try:
                source.stop()
            finally:
                source.deleteLater()

    def stop_and_transcribe(self) -> None:
        if not self._recording:
            return
        self.last_cycle_checkin = False
        source = self._source
        self._read_available()
        if not self._recording or self._source is not source:
            return
        self._max_timer.stop()
        self._endpoint_timer.stop()
        self._stopping = True  # 自己停的,别让 stateChanged 误判成设备掉线
        self._last_chunk_at = 0.0
        duration = time.monotonic() - (
            self._voice_started_at or self._started_at
        )
        self._recording = False
        self._wait_forever = False

        raw = bytes(self._raw)
        fmt = self._format
        self._release_capture()
        self._raw.clear()
        self._stop_kws_worker()
        self._kws_stream = None
        self._kws_spotter = None
        self._kws_audio_buf.clear()
        self._last_kws_feed_at = 0.0
        self._kws_pending = False
        self._arm_gen += 1
        generation = self._arm_gen
        self.recording_changed.emit(False)
        if self._arm_gen != generation:
            return
        if duration < MIN_RECORDING_SECONDS or not raw or fmt is None:
            self._fail_or_checkin("录音太短，请重新说一次。")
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
            self._fail_or_checkin("没有录到有效声音。")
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
        except LocalModelMissing as exc:
            _log.info("本地语音模型缺失，自动下载：%s", exc.key)
            try:
                ensure_asr_model(progress=self.model_downloading.emit)
                text = transcribe_pcm_local(pcm)
            except Exception as e:  # noqa: BLE001
                _log.warning("本地语音模型下载或识别失败：%s", e)
                self._worker_failed.emit(str(e), seq)
                return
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

    def _fail_or_checkin(self, message: str) -> None:
        """KWS 已确认唤醒但没听到有效命令 → 视作打招呼,不当失败。"""
        if self.last_cycle_wake_confirmed:
            self.last_cycle_checkin = True
            self.transcribed.emit("你在吗？")
            return
        self.failed.emit(message)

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
        if self.last_cycle_wake_confirmed and "没有识别到" in error:
            # 只说了唤醒词、后面是安静 → 打招呼;真实错误(模型缺失等)照常上报
            self.last_cycle_checkin = True
            self.transcribed.emit("你在吗？")
            return
        self.failed.emit(error)

    def cancel(self) -> None:
        self._seq += 1
        self._max_timer.stop()
        self._endpoint_timer.stop()
        self._stopping = True  # 自己停的,别让 stateChanged 误判成设备掉线
        self._last_chunk_at = 0.0
        was_recording = self._recording
        was_recognizing = self._recognizing
        self._release_capture()
        self._raw.clear()
        self._stop_kws_worker()
        self._kws_spotter = None
        self._kws_stream = None
        self._kws_audio_buf.clear()
        self._last_kws_feed_at = 0.0
        self._kws_fired = False
        self._kws_pending = False
        self._arm_gen += 1
        self.last_cycle_wake_confirmed = False
        self.last_cycle_checkin = False
        self._onset_candidate_at = 0.0
        self._onset_buf.clear()
        self._recording = False
        self._recognizing = False
        self._wait_forever = False
        if was_recording:
            self.recording_changed.emit(False)
        if was_recognizing:
            self.recognizing_changed.emit(False)

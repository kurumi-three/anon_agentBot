"""桌宠语音(edge-tts)+ 口型同步。

回复完成后整段文本 → edge-tts 合成 MP3(后台线程,免费微软接口)→ QMediaPlayer 播放;
同时用 QAudioDecoder 解码出 PCM 音量包络,播放进度对应的音量实时写进
Live2D 的 ParamMouthOpenY —— 嘴跟着话动(pymouth 同款思路,无需本地模型)。

失败链路全部静默降级:网络挂/解码挂 → 只是不出声/嘴不动,绝不影响聊天。

配置(app-config.json):
  voiceEnabled  bool  默认 true
  voiceName     str   默认 zh-CN-XiaoyiNeural(活泼女声)
  voiceRate     str   默认 "+8%"(语速微快,更像聊天)
"""
from __future__ import annotations

import asyncio
import re
import threading
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtMultimedia import QAudioDecoder, QAudioFormat, QAudioOutput, QMediaPlayer

from .config import get_personai_dir, load_app_config
from .log import get_logger

_log = get_logger("voice")

DEFAULT_VOICE = "zh-CN-XiaoyiNeural"
DEFAULT_RATE = "+8%"

# 口型包络的时间粒度(毫秒)。50ms ≈ 每秒 20 帧嘴型,足够自然。
_ENVELOPE_MS = 50

# 送 TTS 前清掉不适合读出来的东西:代码块、行内代码、URL、markdown 记号
_CODE_BLOCK_RE = re.compile(r"```.*?```", re.S)
_INLINE_CODE_RE = re.compile(r"`[^`]*`")
_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")  # [文字](url) → 文字
_URL_RE = re.compile(r"https?://\S+")
_MD_MARKS_RE = re.compile(r"[*#>|_~\-]{2,}|^[-*+]\s+", re.M)


def tts_text(text: str, limit: int = 400) -> str:
    """把聊天回复整理成适合朗读的纯文本;超长截断(听觉上没人想听 3 分钟)。"""
    t = _CODE_BLOCK_RE.sub("(代码略)", text)
    t = _INLINE_CODE_RE.sub("", t)
    t = _MD_LINK_RE.sub(r"\1", t)
    t = _URL_RE.sub("", t)
    t = _MD_MARKS_RE.sub("", t)
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) > limit:
        cut = t[:limit]
        # 尽量停在句号
        for sep in "。!?!?;;":
            idx = cut.rfind(sep)
            if idx > limit // 2:
                cut = cut[: idx + 1]
                break
        t = cut
    return t


class VoicePlayer(QObject):
    """一次一条:新语音打断旧语音。mouth_level 信号 0.0~1.0 驱动口型。"""

    mouth_level = Signal(float)
    started = Signal()
    finished = Signal()
    _synth_done = Signal(str, int)  # (mp3 路径, seq) 后台线程→主线程

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._player = QMediaPlayer(self)
        self._audio_out = QAudioOutput(self)
        self._player.setAudioOutput(self._audio_out)
        self._player.mediaStatusChanged.connect(self._on_media_status)

        self._decoder: Optional[QAudioDecoder] = None
        self._envelope: list[float] = []  # 每 _ENVELOPE_MS 一个 0~1 音量值
        self._env_ready = False

        self._mouth_timer = QTimer(self)
        self._mouth_timer.setInterval(33)  # 与渲染同步 ~30fps
        self._mouth_timer.timeout.connect(self._tick_mouth)

        self._tmp_dir = get_personai_dir() / "tts-cache"
        self._tmp_dir.mkdir(parents=True, exist_ok=True)
        self._seq = 0
        self._speaking = False
        self._synth_done.connect(self._on_synth_done)

    # —— 对外 ——

    @property
    def speaking(self) -> bool:
        return self._speaking

    def speak(self, text: str) -> None:
        """合成并播放;上一条未播完会被打断。空文本/关掉开关时 no-op。"""
        cfg = load_app_config()
        if not cfg.get("voiceEnabled", True):
            return
        cleaned = tts_text(text)
        if not cleaned:
            return
        self.stop()
        voice = str(cfg.get("voiceName") or DEFAULT_VOICE)
        rate = str(cfg.get("voiceRate") or DEFAULT_RATE)
        self._seq += 1
        out = self._tmp_dir / f"say_{self._seq % 4}.mp3"  # 环形复用,不积文件
        _log.info("TTS 开始合成（%d 字，seq=%d）", len(cleaned), self._seq)
        threading.Thread(
            target=self._synth_worker, args=(cleaned, voice, rate, out, self._seq), daemon=True
        ).start()

    def stop(self) -> None:
        # 同时让仍在后台合成、尚未开始播放的旧请求失效。
        self._seq += 1
        self._player.stop()
        self._mouth_timer.stop()
        if self._speaking:
            self._speaking = False
            self.mouth_level.emit(0.0)
            self.finished.emit()

    # —— 合成(后台线程)——

    def _synth_worker(self, text: str, voice: str, rate: str, out: Path, seq: int) -> None:
        try:
            import edge_tts

            async def run() -> None:
                tts = edge_tts.Communicate(text, voice, rate=rate)
                await tts.save(str(out))

            asyncio.run(run())
        except Exception as e:  # noqa: BLE001
            _log.warning(f"TTS 合成失败(静默跳过): {e}")
            return
        if seq != self._seq:
            return  # 已被更新的一条打断
        _log.info("TTS 合成完成（seq=%d）", seq)
        self._synth_done.emit(str(out), seq)  # 信号跨线程排队回主线程

    def _on_synth_done(self, path: str, seq: int) -> None:
        self._play(Path(path), seq)

    # —— 播放 + 包络解码(主线程)——

    def _play(self, path: Path, seq: int) -> None:
        if seq != self._seq or not path.is_file():
            return
        self._envelope = []
        self._env_ready = False
        self._start_decode(path)
        self._player.setSource(QUrl.fromLocalFile(str(path)))
        self._audio_out.setVolume(1.0)
        self._player.play()
        self._speaking = True
        _log.info("TTS 开始播放（seq=%d）", seq)
        self.started.emit()
        self._mouth_timer.start()

    def _start_decode(self, path: Path) -> None:
        """解码 MP3 → PCM,按 _ENVELOPE_MS 归一化出音量包络。失败则嘴不动。"""
        try:
            fmt = QAudioFormat()
            fmt.setSampleRate(16000)
            fmt.setChannelCount(1)
            fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
            dec = QAudioDecoder(self)
            dec.setAudioFormat(fmt)
            dec.setSource(QUrl.fromLocalFile(str(path)))
            samples_per_bucket = int(16000 * _ENVELOPE_MS / 1000)
            state = {"acc": 0.0, "n": 0}

            def on_ready() -> None:
                buf = dec.read()
                if not buf.isValid():
                    return
                data = bytes(buf.constData())
                import struct

                count = len(data) // 2
                vals = struct.unpack(f"<{count}h", data[: count * 2])
                for v in vals:
                    state["acc"] += abs(v) / 32768.0
                    state["n"] += 1
                    if state["n"] >= samples_per_bucket:
                        self._envelope.append(state["acc"] / state["n"])
                        state["acc"] = 0.0
                        state["n"] = 0

            def on_finished() -> None:
                if state["n"]:
                    self._envelope.append(state["acc"] / state["n"])
                # 归一化到 0~1(响的部分张大嘴)
                peak = max(self._envelope, default=0.0)
                if peak > 0:
                    self._envelope = [min(1.0, v / peak * 1.4) for v in self._envelope]
                self._env_ready = True
                dec.deleteLater()

            dec.bufferReady.connect(on_ready)
            dec.finished.connect(on_finished)
            dec.error.connect(lambda _e: dec.deleteLater())
            dec.start()
            self._decoder = dec
        except Exception as e:  # noqa: BLE001
            _log.warning(f"口型包络解码不可用: {e}")

    def _tick_mouth(self) -> None:
        if not self._env_ready or not self._envelope:
            return
        idx = int(self._player.position() / _ENVELOPE_MS)
        level = self._envelope[idx] if 0 <= idx < len(self._envelope) else 0.0
        self.mouth_level.emit(level)

    def _on_media_status(self, status) -> None:
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            self._mouth_timer.stop()
            self._speaking = False
            self.mouth_level.emit(0.0)
            _log.info("TTS 播放完成")
            self.finished.emit()

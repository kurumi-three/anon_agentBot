"""桌宠语音（可切换 TTS 引擎）+ 口型同步。

回复完成后整段文本 → 已选引擎合成音频（后台线程）→ QMediaPlayer 播放；
同时用 QAudioDecoder 解码出 PCM 音量包络,播放进度对应的音量实时写进
Live2D 的 ParamMouthOpenY —— 嘴跟着话动(pymouth 同款思路,无需本地模型)。

失败链路全部静默降级:网络挂/解码挂 → 只是不出声/嘴不动,绝不影响聊天。

配置(app-config.json):
  voiceEnabled  bool  默认 true
  ttsEngine     str   edge / gpt-sovits
  voiceName     str   默认 zh-CN-XiaoyiNeural(活泼女声)
  voiceRate     str   默认 "+8%"(语速微快,更像聊天)
  ttsGptSovitsBaseUrl / ReferenceAudio / ReferenceText / Speed
"""
from __future__ import annotations

import re
import threading
import time
from pathlib import Path
from typing import Any, Optional
from uuid import uuid4

from PySide6.QtCore import QCoreApplication, QEvent, QObject, QTimer, QUrl, Signal
from PySide6.QtMultimedia import QAudioDecoder, QAudioFormat, QAudioOutput, QMediaPlayer

from personai.config import get_personai_dir, load_app_config
from personai.common.log import get_logger
from personai.speech.tts_engines import (
    DEFAULT_EDGE_RATE, DEFAULT_EDGE_VOICE, TtsEngine, TtsSynthesisCancelled, create_tts_engine,
)

_log = get_logger("voice")

# 旧导入兼容。
DEFAULT_VOICE = DEFAULT_EDGE_VOICE
DEFAULT_RATE = DEFAULT_EDGE_RATE

# 口型包络的时间粒度(毫秒)。50ms ≈ 每秒 20 帧嘴型,足够自然。
_ENVELOPE_MS = 50
_SYNTHESIS_SHUTDOWN_SECONDS = 1.0
_AUDIO_CLEANUP_SECONDS = 2.0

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


def _unlink_audio(path: Path) -> bool:
    try:
        path.unlink(missing_ok=True)
    except PermissionError:
        return False
    except OSError as exc:
        _log.debug("语音临时文件清理失败：%s", exc)
    return True


class VoicePlayer(QObject):
    """一次一条:新语音打断旧语音。mouth_level 信号 0.0~1.0 驱动口型。"""

    mouth_level = Signal(float)
    started = Signal()
    finished = Signal()
    request_started = Signal(str)
    request_finished = Signal(str)
    request_failed = Signal(str, str)
    _synth_done = Signal(str, int, str)  # (音频路径, seq, request_id)
    _synth_failed = Signal(str, int, str)  # (request_id, seq, error)

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._player = QMediaPlayer(self)
        self._audio_out = QAudioOutput(self)
        self._player.setAudioOutput(self._audio_out)
        self._player.mediaStatusChanged.connect(self._on_media_status)
        self._player.errorOccurred.connect(self._on_player_error)

        self._decoder: Optional[QAudioDecoder] = None
        self._envelope: list[float] = []  # 每 _ENVELOPE_MS 一个 0~1 音量值
        self._env_ready = False

        self._mouth_timer = QTimer(self)
        self._mouth_timer.setInterval(33)  # 与渲染同步 ~30fps
        self._mouth_timer.timeout.connect(self._tick_mouth)
        self._cleanup_timer = QTimer(self)
        self._cleanup_timer.setInterval(50)
        self._cleanup_timer.timeout.connect(self._retry_audio_cleanup)
        self._pending_cleanup: dict[Path, float] = {}

        self._tmp_dir = get_personai_dir() / "tts-cache"
        self._tmp_dir.mkdir(parents=True, exist_ok=True)
        self._seq = 0
        self._closed = False
        self._synth_stop: threading.Event | None = None
        self._workers: list[threading.Thread] = []
        self._audio_path: Path | None = None
        self._speaking = False
        self._active_request_id = ""
        self._playing_request_id = ""
        self._playing_seq = 0
        self._synth_done.connect(self._on_synth_done)
        self._synth_failed.connect(self._on_synth_failed)

    # —— 对外 ——

    @property
    def speaking(self) -> bool:
        return self._speaking

    def speak(
        self,
        text: str,
        *,
        config: Optional[dict[str, Any]] = None,
        request_id: str = "",
        force: bool = False,
    ) -> bool:
        """合成并播放；config 允许设置页试听尚未保存的临时配置。"""
        if self._closed:
            if request_id:
                self.request_failed.emit(request_id, "语音播放器已停止。")
            return False
        cfg = dict(config) if config is not None else load_app_config()
        if not force and not cfg.get("voiceEnabled", True):
            if request_id:
                self.request_failed.emit(request_id, "语音朗读已关闭。")
            return False
        cleaned = tts_text(text)
        if not cleaned:
            if request_id:
                self.request_failed.emit(request_id, "试听文本不能为空。")
            return False
        self.stop()
        try:
            engine = create_tts_engine(cfg)
        except Exception as e:  # noqa: BLE001
            _log.warning(f"TTS 配置不可用(静默跳过): {e}")
            if request_id:
                self.request_failed.emit(request_id, str(e))
            return False
        self._seq += 1
        seq = self._seq
        self._active_request_id = request_id
        # A cancelled worker can still be closing its output when another starts.
        out = self._tmp_dir / f"say_{uuid4().hex}{engine.file_extension}"
        stopped = threading.Event()
        self._synth_stop = stopped
        self._audio_path = out
        _log.info(
            "TTS 开始合成（engine=%s，%d 字，seq=%d）",
            engine.engine_id,
            len(cleaned),
            seq,
        )
        worker = threading.Thread(
            target=self._synth_worker,
            args=(cleaned, engine, out, seq, request_id, stopped),
            name="personai-tts",
            daemon=True,
        )
        self._workers = [previous for previous in self._workers if previous.is_alive()]
        try:
            worker.start()
        except RuntimeError as exc:
            self._on_synth_failed(request_id, seq, str(exc))
            return False
        self._workers.append(worker)
        return True

    def stop(self) -> None:
        if self._player is None:
            return
        request_id = self._active_request_id
        self._seq += 1
        if self._synth_stop is not None:
            self._synth_stop.set()
        self._release_audio()
        if request_id:
            self.request_failed.emit(request_id, "试听已停止。")

    def shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.stop()
        # aboutToQuit is the last chance to destroy the media backend explicitly.
        player, self._player = self._player, None
        player.deleteLater()
        QCoreApplication.sendPostedEvents(player, QEvent.Type.DeferredDelete)
        deadline = time.monotonic() + _SYNTHESIS_SHUTDOWN_SECONDS
        for worker in self._workers:
            worker.join(max(0.0, deadline - time.monotonic()))
        self._workers = [worker for worker in self._workers if worker.is_alive()]
        if self._workers:
            _log.warning("语音退出时仍有 %d 个合成请求正在收尾", len(self._workers))
        self._cleanup_timer.stop()
        while self._pending_cleanup:
            self._retry_audio_cleanup()
            remaining = deadline - time.monotonic()
            if not self._pending_cleanup or remaining <= 0:
                break
            time.sleep(min(0.02, remaining))
        if self._pending_cleanup:
            _log.debug("语音退出时仍有 %d 个临时文件被占用", len(self._pending_cleanup))
            self._pending_cleanup.clear()

    def _retry_audio_cleanup(self) -> None:
        now = time.monotonic()
        for path, expires in list(self._pending_cleanup.items()):
            if _unlink_audio(path):
                del self._pending_cleanup[path]
            elif now >= expires:
                _log.debug("语音临时文件仍被占用：%s", path.name)
                del self._pending_cleanup[path]
        if not self._pending_cleanup:
            self._cleanup_timer.stop()

    def _release_audio(self) -> None:
        was_speaking = self._speaking
        self._speaking = False
        self._active_request_id = ""
        self._playing_request_id = ""
        self._playing_seq = 0
        self._synth_stop = None
        path, self._audio_path = self._audio_path, None
        self._mouth_timer.stop()
        self._stop_decoder()
        self._envelope.clear()
        self._env_ready = False
        self._player.stop()
        if not self._player.source().isEmpty():
            self._player.setSource(QUrl())
        if path is not None and not _unlink_audio(path):
            # On Windows the media backend can release its file handle after stop returns.
            self._pending_cleanup[path] = time.monotonic() + _AUDIO_CLEANUP_SECONDS
            if not self._closed and not self._cleanup_timer.isActive():
                self._cleanup_timer.start()
        if was_speaking:
            self.mouth_level.emit(0.0)
            self.finished.emit()

    def stop_request(self, request_id: str) -> bool:
        """只停止匹配的试听，避免旧设置窗口误伤后续聊天朗读。"""
        if not request_id or request_id != self._active_request_id:
            return False
        self.stop()
        return True

    # —— 合成(后台线程)——

    def _synth_worker(
        self,
        text: str,
        engine: TtsEngine,
        out: Path,
        seq: int,
        request_id: str,
        stopped: threading.Event,
    ) -> None:
        handed_off = False
        try:
            audio_path = engine.synthesize(text, out, should_stop=stopped.is_set)
            if not stopped.is_set():
                _log.info("TTS 合成完成（engine=%s，seq=%d）", engine.engine_id, seq)
                self._synth_done.emit(str(audio_path), seq, request_id)
                handed_off = True
        except TtsSynthesisCancelled:
            pass
        except Exception as exc:  # noqa: BLE001
            if not stopped.is_set():
                _log.warning("TTS 合成失败（engine=%s）: %s", engine.engine_id, exc)
                self._synth_failed.emit(request_id, seq, str(exc))
        finally:
            if not handed_off or stopped.is_set():
                _unlink_audio(out)

    def _on_synth_done(self, path: str, seq: int, request_id: str) -> None:
        self._play(Path(path), seq, request_id)

    def _on_synth_failed(
        self,
        request_id: str,
        seq: int,
        error: str,
    ) -> None:
        if seq != self._seq:
            return
        self._release_audio()
        if request_id:
            self.request_failed.emit(request_id, error)

    # —— 播放 + 包络解码(主线程)——

    def _play(self, path: Path, seq: int, request_id: str = "") -> None:
        if seq != self._seq:
            return
        self._synth_stop = None
        if not path.is_file():
            self._on_synth_failed(request_id, seq, "TTS 没有生成音频文件。")
            return
        self._envelope = []
        self._env_ready = False
        self._playing_request_id = request_id
        self._playing_seq = seq
        self._start_decode(path)
        self._speaking = True
        self._player.setSource(QUrl.fromLocalFile(str(path)))
        self._audio_out.setVolume(1.0)
        self._player.play()
        if seq != self._seq or not self._speaking:
            return
        _log.info("TTS 开始播放（seq=%d）", seq)
        self.started.emit()
        if seq == self._playing_seq and request_id:
            self.request_started.emit(request_id)
        if seq == self._playing_seq:
            self._mouth_timer.start()

    def _stop_decoder(self) -> None:
        decoder, self._decoder = self._decoder, None
        if decoder is not None:
            decoder.stop()
            decoder.deleteLater()

    def _start_decode(self, path: Path) -> None:
        """解码音频 → PCM，按 _ENVELOPE_MS 归一化出音量包络。失败则嘴不动。"""
        try:
            fmt = QAudioFormat()
            fmt.setSampleRate(16000)
            fmt.setChannelCount(1)
            fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
            dec = QAudioDecoder(self)
            self._decoder = dec
            dec.setAudioFormat(fmt)
            dec.setSource(QUrl.fromLocalFile(str(path)))
            samples_per_bucket = int(16000 * _ENVELOPE_MS / 1000)
            state = {"acc": 0.0, "n": 0}

            def on_ready() -> None:
                if self._decoder is not dec:
                    return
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
                if self._decoder is not dec:
                    return
                if state["n"]:
                    self._envelope.append(state["acc"] / state["n"])
                # 归一化到 0~1(响的部分张大嘴)
                peak = max(self._envelope, default=0.0)
                if peak > 0:
                    self._envelope = [min(1.0, v / peak * 1.4) for v in self._envelope]
                self._env_ready = True
                self._decoder = None
                dec.deleteLater()

            def on_error(_error) -> None:
                if self._decoder is dec:
                    self._stop_decoder()

            dec.bufferReady.connect(on_ready)
            dec.finished.connect(on_finished)
            dec.error.connect(on_error)
            dec.start()
        except Exception as e:  # noqa: BLE001
            self._stop_decoder()
            _log.warning(f"口型包络解码不可用: {e}")

    def _tick_mouth(self) -> None:
        if not self._env_ready or not self._envelope:
            return
        idx = int(self._player.position() / _ENVELOPE_MS)
        level = self._envelope[idx] if 0 <= idx < len(self._envelope) else 0.0
        self.mouth_level.emit(level)

    def _on_media_status(self, status) -> None:
        if status != QMediaPlayer.MediaStatus.EndOfMedia or not self._speaking:
            return
        request_id = self._playing_request_id
        self._release_audio()
        _log.info("TTS 播放完成")
        if request_id:
            self.request_finished.emit(request_id)

    def _on_player_error(self, _error, error_string: str) -> None:
        if not self._speaking or self._playing_seq != self._seq:
            return
        request_id = self._playing_request_id
        message = error_string.strip() or "音频播放器无法播放合成结果。"
        self._release_audio()
        _log.warning("TTS 播放失败: %s", message)
        if request_id:
            self.request_failed.emit(request_id, message)

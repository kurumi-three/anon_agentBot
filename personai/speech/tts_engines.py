"""可切换的桌宠 TTS 合成引擎。

这里只负责把文本合成为本地音频文件；播放、打断和口型仍由 VoicePlayer
统一处理。未配置时使用 Edge TTS。用户明确选择 GPT-SoVITS 后，失败不会
自动转发到在线引擎，避免破坏本地模式的隐私预期。
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Coroutine, Protocol, TypeVar
from urllib.parse import urlsplit

import httpx


DEFAULT_TTS_ENGINE = "edge"
DEFAULT_EDGE_VOICE = "zh-CN-XiaoyiNeural"
DEFAULT_EDGE_RATE = "+8%"
DEFAULT_GPT_SOVITS_URL = "http://127.0.0.1:9880"
DEFAULT_GPT_SOVITS_SPEED = 1.0
DEFAULT_GPT_SOVITS_TIMEOUT_SECONDS = 60.0

_EDGE_RATE_RE = re.compile(r"^[+-]\d{1,3}%$")
_ENGINE_ALIASES = {
    "edge": "edge",
    "edge-tts": "edge",
    "gpt-sovits": "gpt-sovits",
    "gptsovits": "gpt-sovits",
    "gpt_sovits": "gpt-sovits",
}


class TtsConfigurationError(ValueError):
    """TTS 配置不完整或无效。"""


class TtsSynthesisError(RuntimeError):
    """TTS 服务调用或音频写入失败。"""


class TtsSynthesisCancelled(TtsSynthesisError):
    """The caller stopped this synthesis request."""


_T = TypeVar("_T")


def _run_synthesis(
    operation: Callable[[], Coroutine[Any, Any, _T]],
    should_stop: Callable[[], bool] | None,
) -> _T:
    if should_stop is None:
        return asyncio.run(operation())

    async def run() -> _T:
        if should_stop():
            raise TtsSynthesisCancelled()
        task = asyncio.create_task(operation())
        try:
            while not should_stop():
                done, _ = await asyncio.wait((task,), timeout=0.05)
                if done and not should_stop():
                    return task.result()
            raise TtsSynthesisCancelled()
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    return asyncio.run(run())


@dataclass(frozen=True)
class TtsServiceStatus:
    state: str
    message: str


class TtsEngine(Protocol):
    engine_id: str
    file_extension: str

    def synthesize(
        self, text: str, target: Path, *, should_stop: Callable[[], bool] | None = None,
    ) -> Path:
        """同步合成到 target。调用者负责后台执行和清理临时文件。"""


def tts_engine_id(config: dict[str, Any]) -> str:
    raw = str(config.get("ttsEngine") or DEFAULT_TTS_ENGINE).strip().lower()
    return _ENGINE_ALIASES.get(raw, DEFAULT_TTS_ENGINE)


def normalize_gpt_sovits_url(base_url: str) -> str:
    value = str(base_url or "").strip().rstrip("/")
    if not value:
        return ""
    if value.lower().endswith("/tts"):
        return value
    return value + "/tts"


def _number(
    value: Any,
    default: float,
    *,
    minimum: float,
    maximum: float,
) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if parsed < minimum or parsed > maximum:
        return default
    return parsed


def validate_tts_config(config: dict[str, Any]) -> list[str]:
    engine_id = tts_engine_id(config)
    if engine_id == "edge":
        voice = str(config.get("voiceName") or DEFAULT_EDGE_VOICE).strip()
        rate = str(config.get("voiceRate") or DEFAULT_EDGE_RATE).strip()
        errors = []
        if not voice:
            errors.append("Edge TTS 音色名称不能为空")
        if not _EDGE_RATE_RE.fullmatch(rate):
            errors.append("Edge TTS 语速应为 +8% 或 -10% 这类格式")
        return errors

    base_url = str(
        config.get("ttsGptSovitsBaseUrl") or DEFAULT_GPT_SOVITS_URL
    ).strip()
    ref_audio = str(config.get("ttsGptSovitsReferenceAudio") or "").strip()
    ref_text = str(config.get("ttsGptSovitsReferenceText") or "").strip()
    errors = []
    parsed = urlsplit(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        errors.append("GPT-SoVITS 服务地址必须是有效的 http/https URL")
    if not ref_audio:
        errors.append("请选择 GPT-SoVITS 参考音频")
    elif not Path(ref_audio).expanduser().is_file():
        errors.append("GPT-SoVITS 参考音频文件不存在")
    if not ref_text:
        errors.append("请填写参考音频中逐字对应的文本")
    return errors


def classify_tts_failure(message: str) -> str:
    """把不同 GPT-SoVITS 版本的自由文本错误收敛成稳定状态。"""
    value = str(message or "").strip().lower()
    if any(
        token in value
        for token in (
            "参考音频",
            "ref_audio",
            "reference audio",
            "prompt_text",
            "prompt text",
        )
    ):
        return "invalid-reference"
    if any(
        token in value
        for token in (
            "model is not loaded",
            "model not loaded",
            "模型未加载",
            "未加载模型",
            "weight",
            "checkpoint",
            "sovits_path",
            "gpt_path",
        )
    ):
        return "model-not-loaded"
    if "超时" in value or "timeout" in value or "timed out" in value:
        return "timeout"
    if any(
        token in value
        for token in (
            "无法连接",
            "connection refused",
            "connection error",
            "connecterror",
            "refused",
        )
    ):
        return "offline"
    if "路由不存在" in value or "not found" in value or "404" in value:
        return "route-missing"
    return "failed"


def probe_tts_service(
    config: dict[str, Any],
    *,
    timeout_seconds: float = 3.0,
) -> TtsServiceStatus:
    """轻量检查引擎端点是否可达，不触发实际语音合成。"""
    if tts_engine_id(config) == "edge":
        return TtsServiceStatus(
            "reachable",
            "Edge TTS 配置可用；实际网络与音色会在试听时验证。",
        )

    base_url = str(
        config.get("ttsGptSovitsBaseUrl") or DEFAULT_GPT_SOVITS_URL
    ).strip()
    parsed = urlsplit(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return TtsServiceStatus(
            "unconfigured",
            "GPT-SoVITS 服务地址不是有效的 http/https URL。",
        )
    endpoint = normalize_gpt_sovits_url(base_url)
    try:
        with httpx.Client(
            timeout=max(0.5, float(timeout_seconds)),
            trust_env=False,
        ) as client:
            response = client.get(endpoint)
    except httpx.TimeoutException:
        return TtsServiceStatus(
            "timeout",
            "GPT-SoVITS 服务连接超时。",
        )
    except httpx.RequestError as exc:
        return TtsServiceStatus(
            "offline",
            f"无法连接 GPT-SoVITS 服务: {exc}",
        )

    if response.status_code == 404:
        return TtsServiceStatus(
            "route-missing",
            "服务可以连接，但没有找到 /tts 路由；请确认启动的是 api_v2。",
        )
    if response.status_code >= 500:
        detail = response.text.strip().replace("\n", " ")[:200]
        message = (
            f"GPT-SoVITS 服务返回 HTTP {response.status_code}"
            + (f": {detail}" if detail else "。")
        )
        return TtsServiceStatus(classify_tts_failure(message), message)
    return TtsServiceStatus(
        "reachable",
        "GPT-SoVITS /tts 已可访问；请用试听确认音色模型和参考音频。",
    )


@dataclass(frozen=True)
class EdgeTtsEngine:
    voice: str = DEFAULT_EDGE_VOICE
    rate: str = DEFAULT_EDGE_RATE
    engine_id: str = "edge"
    file_extension: str = ".mp3"

    def synthesize(
        self, text: str, target: Path, *, should_stop: Callable[[], bool] | None = None,
    ) -> Path:
        if not text.strip():
            raise TtsSynthesisError("Edge TTS 合成文本不能为空")
        try:
            import edge_tts

            async def run() -> None:
                communicate = edge_tts.Communicate(text, self.voice, rate=self.rate)
                await communicate.save(str(target))

            _run_synthesis(run, should_stop)
        except TtsSynthesisCancelled:
            raise
        except Exception as exc:  # noqa: BLE001
            raise TtsSynthesisError(f"Edge TTS 合成失败: {exc}") from exc
        if not target.is_file() or target.stat().st_size == 0:
            raise TtsSynthesisError("Edge TTS 没有生成有效音频")
        return target


@dataclass(frozen=True)
class GptSovitsEngine:
    base_url: str
    reference_audio: Path
    reference_text: str
    speed: float = DEFAULT_GPT_SOVITS_SPEED
    text_language: str = "zh"
    prompt_language: str = "zh"
    timeout_seconds: float = DEFAULT_GPT_SOVITS_TIMEOUT_SECONDS
    engine_id: str = "gpt-sovits"
    file_extension: str = ".wav"

    @property
    def endpoint(self) -> str:
        return normalize_gpt_sovits_url(self.base_url)

    def synthesize(
        self, text: str, target: Path, *, should_stop: Callable[[], bool] | None = None,
    ) -> Path:
        if not text.strip():
            raise TtsSynthesisError("GPT-SoVITS 合成文本不能为空")
        if not self.reference_audio.is_file():
            raise TtsSynthesisError("GPT-SoVITS 参考音频文件不存在")
        payload = {
            "text": text,
            "text_lang": self.text_language,
            "ref_audio_path": str(self.reference_audio),
            "prompt_text": self.reference_text,
            "prompt_lang": self.prompt_language,
            "speed_factor": self.speed,
            "streaming_mode": False,
            "media_type": "wav",
        }

        async def request() -> httpx.Response:
            async with httpx.AsyncClient(timeout=self.timeout_seconds, trust_env=False) as client:
                return await client.post(self.endpoint, json=payload)

        try:
            response = _run_synthesis(request, should_stop)
        except httpx.TimeoutException as exc:
            raise TtsSynthesisError(
                f"GPT-SoVITS 合成超时（{self.timeout_seconds:g} 秒）"
            ) from exc
        except httpx.RequestError as exc:
            raise TtsSynthesisError(f"无法连接 GPT-SoVITS 服务: {exc}") from exc

        if response.status_code < 200 or response.status_code >= 300:
            detail = response.text.strip().replace("\n", " ")[:240]
            suffix = f": {detail}" if detail else ""
            raise TtsSynthesisError(
                f"GPT-SoVITS 合成失败（HTTP {response.status_code}）{suffix}"
            )

        audio = response.content
        if not _looks_like_audio(audio):
            preview = audio[:160].decode("utf-8", errors="replace").strip()
            suffix = f": {preview}" if preview else ""
            raise TtsSynthesisError(f"GPT-SoVITS 返回的不是有效音频{suffix}")
        if should_stop is not None and should_stop():
            raise TtsSynthesisCancelled()
        try:
            target.write_bytes(audio)
        except OSError as exc:
            raise TtsSynthesisError(f"GPT-SoVITS 音频保存失败: {exc}") from exc
        return target


def _looks_like_audio(content: bytes) -> bool:
    if len(content) < 4:
        return False
    return (
        content.startswith(b"RIFF")
        or content.startswith(b"OggS")
        or content.startswith(b"fLaC")
        or content.startswith(b"ID3")
        or content[0] == 0xFF
    )


def create_tts_engine(config: dict[str, Any]) -> TtsEngine:
    errors = validate_tts_config(config)
    if errors:
        raise TtsConfigurationError("；".join(errors))

    engine_id = tts_engine_id(config)
    if engine_id == "edge":
        return EdgeTtsEngine(
            voice=str(config.get("voiceName") or DEFAULT_EDGE_VOICE).strip(),
            rate=str(config.get("voiceRate") or DEFAULT_EDGE_RATE).strip(),
        )

    return GptSovitsEngine(
        base_url=str(
            config.get("ttsGptSovitsBaseUrl") or DEFAULT_GPT_SOVITS_URL
        ).strip(),
        reference_audio=Path(
            str(config.get("ttsGptSovitsReferenceAudio") or "")
        ).expanduser(),
        reference_text=str(
            config.get("ttsGptSovitsReferenceText") or ""
        ).strip(),
        speed=_number(
            config.get("ttsGptSovitsSpeed"),
            DEFAULT_GPT_SOVITS_SPEED,
            minimum=0.5,
            maximum=2.0,
        ),
        text_language=str(
            config.get("ttsGptSovitsTextLanguage") or "zh"
        ).strip(),
        prompt_language=str(
            config.get("ttsGptSovitsPromptLanguage") or "zh"
        ).strip(),
        timeout_seconds=_number(
            config.get("ttsGptSovitsTimeoutSeconds"),
            DEFAULT_GPT_SOVITS_TIMEOUT_SECONDS,
            minimum=5.0,
            maximum=300.0,
        ),
    )

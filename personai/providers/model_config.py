"""Saved model configurations and selection; importing does not start providers."""
from __future__ import annotations
import json
import os
from dataclasses import dataclass
from typing import Iterable, Optional
from personai.config import get_personai_dir
from personai.common.log import get_logger
from .provider_protocols import validate_protocol

_log = get_logger('providers.model_config')
Mode = str

_LOCAL_BGE_API_MODEL = "bge-small-zh-v1.5-chunked-v1"
_EMBEDDING_OR_RERANK_SUBSTRINGS = (
    "embedding",
    "embed-",
    "-embed",
    "_embed",
    "bge-",
    "rerank",
    "multilingual-e5",
)
_EMBEDDING_MODEL_PREFIXES = ("e5-", "gte-")
_AUDIO_NON_CHAT_SUBSTRINGS = (
    "whisper",
    "paraformer",
    "sensevoice",
    "funasr",
    "tts-1",
    "cosyvoice",
    "fish-speech",
)


def is_embedding_or_rerank_model(model: str, name: str = "") -> bool:
    """Return True for passive vector embedding or reranker models."""
    raw_model = str(model or "").strip().lower()
    raw_name = str(name or "").strip().lower()
    if "仅记忆" in raw_name:
        return True
    if not raw_model:
        return False
    if raw_model == _LOCAL_BGE_API_MODEL:
        return True
    if any(token in raw_model for token in _EMBEDDING_OR_RERANK_SUBSTRINGS):
        return True
    tail = raw_model.rsplit("/", 1)[-1]
    return any(tail.startswith(prefix) for prefix in _EMBEDDING_MODEL_PREFIXES)


def is_non_chat_model(model: str, name: str = "") -> bool:
    """Return True for passive/non-chat models (embeddings, rerankers, ASR/TTS)."""
    if is_embedding_or_rerank_model(model, name):
        return True
    raw_model = str(model or "").strip().lower()
    if not raw_model:
        return False
    if raw_model.endswith("-tts"):
        return True
    return any(token in raw_model for token in _AUDIO_NON_CHAT_SUBSTRINGS)


def _redact(secret: str) -> str:
    """把密钥脱敏成可安全写日志的占位:只保留「是否已设置」,不泄漏内容。

    personai.common.log 是打包后用户报 bug 会附带的文件;这两个 dataclass 一旦被日志
    或未捕获异常的 traceback 带上,默认 repr 会打印 api_key 明文。自定义 repr
    堵住这条路(dataclass 不覆盖类内显式定义的 __repr__,__eq__ 等不受影响)。
    """
    return "<set>" if secret else "<empty>"


@dataclass
class ModelConfig:
    base_url: str
    api_key: str
    model: str
    temperature: float
    # 仅用于用量统计归属（按 provider 查单价）；环境变量兜底配置没有 id
    provider_id: str = ""
    provider_name: str = ""
    protocol: str = "openai"
    thinking_mode: str = "default"
    supports_tools: bool = True
    supports_images: bool = False
    # Context-compression review, step 1: the model's context window in tokens.
    # None means unknown, and the budget then reports no verdict.
    context_window: Optional[int] = None
    max_tokens: Optional[int] = None
    reasoning_effort: str = 'default'

    def __post_init__(self):
        validate_protocol(self.protocol)
        from .reasoning import validate_effort
        validate_effort(self.reasoning_effort)
        if self.thinking_mode not in ('default', 'disabled', 'enabled'):
            raise ValueError('Unsupported thinking mode')

    def __repr__(self) -> str:
        return (
            f"ModelConfig(base_url={self.base_url!r}, api_key={_redact(self.api_key)}, "
            f"model={self.model!r}, temperature={self.temperature!r}, "
            f"provider_id={self.provider_id!r})"
        )


@dataclass
class Provider:
    id: str
    name: str
    base_url: str
    api_key: str
    model: str
    temperature: float
    enabled: bool
    protocol: str = "openai"
    thinking_mode: str = "default"
    supports_tools: bool = True
    supports_images: bool = False
    # Effective window: manual entry, provider catalog, or unknown.
    context_window: Optional[int] = None
    max_tokens: Optional[int] = None
    reasoning_effort: str = 'default'

    def __repr__(self) -> str:
        return (
            f"Provider(id={self.id!r}, name={self.name!r}, base_url={self.base_url!r}, "
            f"api_key={_redact(self.api_key)}, model={self.model!r}, "
            f"temperature={self.temperature!r}, enabled={self.enabled!r})"
        )


# ---------- 配置文件读取 ----------

def _read_json(name: str, default):
    path = get_personai_dir() / name
    try:
        return json.loads(path.read_text("utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def load_providers() -> list[Provider]:
    """读 .personai/model-providers.json；文件缺失返回空（调用方回退 env）。"""
    from personai.common.settings_store import load_provider_settings

    data = load_provider_settings().providers
    out: list[Provider] = []
    for p in data:
        if not isinstance(p, dict):
            continue
        out.append(
            Provider(
                id=p.get("id", ""),
                name=p.get("name", p.get("id", "")),
                base_url=p.get("baseUrl", ""),
                api_key=p.get("apiKey", ""),
                model=p.get("model", ""),
                temperature=float(p.get("temperature", 0.7)),
                enabled=bool(p.get("enabled", True)),
                protocol=p.get("protocol", "openai"),
                thinking_mode=p.get("thinkingMode", "default"),
                reasoning_effort=p.get("reasoningEffort", "default"),
                supports_tools=p.get("supportsTools") is not False,
                supports_images=p.get("supportsImages") is True,
                context_window=context_window_value(p.get("contextWindow")) or detected_context_window(p),
                max_tokens=max_tokens_value(p.get("maxTokens")),
            )
        )
    return out


# A window outside this range is a typing mistake, not a model.
MIN_CONTEXT_WINDOW = 1_000
MAX_CONTEXT_WINDOW = 10_000_000
MIN_MAX_TOKENS = 256
MAX_MAX_TOKENS = 1_000_000


def context_window_value(raw) -> Optional[int]:
    """The stored window as a positive integer, or None when unset or invalid.

    Only a plain integer in range is accepted; anything else counts as unknown,
    so a damaged value can never make the budget look trustworthy.
    """
    if type(raw) is not int or not MIN_CONTEXT_WINDOW <= raw <= MAX_CONTEXT_WINDOW:
        return None
    return raw


def max_tokens_value(raw) -> Optional[int]:
    """The stored max output token cap, or None when unset or invalid."""
    if type(raw) is not int or not MIN_MAX_TOKENS <= raw <= MAX_MAX_TOKENS:
        return None
    return raw


def context_window_scope(provider: dict) -> dict:
    """Bind discovery to the actual configured endpoint and requested model."""
    return {
        "baseUrl": provider.get("baseUrl", ""),
        "protocol": provider.get("protocol", "openai"),
        "model": provider.get("model", ""),
    }


def detected_context_window(provider: dict) -> int | None:
    observed = provider.get("detectedContextWindow")
    if not isinstance(observed, dict):
        return None
    if any(observed.get(field) != value for field, value in context_window_scope(provider).items()):
        return None
    return context_window_value(observed.get("tokens"))


def _get_active_provider(
    providers: Iterable[Provider], selected_id: Optional[str]
) -> Optional[Provider]:
    """selectedId 命中且 enabled（且非被动向量/非对话模型）→ 它；否则第一个可用对话模型；否则 None。"""
    pros = [p for p in providers if not is_non_chat_model(p.model, p.name)]
    if not pros:
        return None
    if selected_id:
        for p in pros:
            if p.id == selected_id and p.enabled:
                return p
    for p in pros:
        if p.enabled:
            return p
    return None


def _resolve_id_from_files(mode: Mode) -> Optional[str]:
    """读取统一默认 providerId。mode 参数保留用于旧调用兼容。"""
    _ = mode
    app = _read_json("app-config.json", {})
    if isinstance(app, dict):
        return app.get("selectedProviderId")
    return None


# ---------- 解析入口 ----------

def _from_env(mode: Mode) -> ModelConfig:
    """从统一环境变量解析；mode 参数保留用于旧调用兼容。"""
    _ = mode
    keys = {
        "baseUrl": ("AI_BASE_URL",),
        "apiKey": ("AI_API_KEY",),
        "model": ("AI_MODEL",),
        "temperature": ("AI_TEMPERATURE",),
    }

    def first(env_keys, default=None):
        for k in env_keys:
            v = os.environ.get(k)
            if v:
                return v
        return default

    base_url = first(keys["baseUrl"])
    api_key = first(keys["apiKey"], "")
    model = first(keys["model"])
    temp_raw = first(keys["temperature"])
    temperature = float(temp_raw or "0.7")

    if not base_url:
        # 走到环境变量兜底还缺 baseUrl = 用户根本没配过模型。
        # 这是全新用户最先撞到的错误,必须说人话并指路,不能甩英文变量名。
        raise ValueError(
            "还没有配置 AI 模型。请打开 设置 → 模型,添加一个 Provider"
            "(服务地址 + API Key + 模型名)后再对话。"
        )
    if not model:
        raise ValueError(
            "模型名未配置。请在 设置 → 模型 里为当前 Provider 填写模型名"
            "(如 kimi-k2、gpt-4o-mini)。"
        )
    return ModelConfig(base_url, api_key, model, temperature, protocol=os.environ.get("AI_PROTOCOL", "openai"))


def resolve_model_config(mode: Mode = "default") -> ModelConfig:
    """解析统一默认配置；mode 仅为旧调用兼容，不参与选择。"""
    try:
        providers = load_providers()
        if providers:
            selected_id = _resolve_id_from_files(mode)
            active = _get_active_provider(providers, selected_id)
            if active and active.base_url and active.model:
                return ModelConfig(
                    active.base_url, active.api_key, active.model, active.temperature,
                    provider_id=active.id, provider_name=active.name, protocol=active.protocol, thinking_mode=active.thinking_mode,
                    reasoning_effort=active.reasoning_effort, supports_tools=active.supports_tools, supports_images=active.supports_images, context_window=active.context_window, max_tokens=active.max_tokens,
                )
    except Exception as e:  # 读取失败静默回退 env，不阻塞
        _log.warning(f"读配置失败，回退 env: {e}")
    return _from_env(mode)


def resolve_model_config_by_id(provider_id: Optional[str]) -> Optional[ModelConfig]:
    """按指定 providerId 解析配置；找不到/缺字段返回 None（调用方决定回退）。

    多帮手协作里每个帮手可挂不同模型，靠这个按 id 取各自的 provider。
    provider_id 为空表示「用默认配置」，由调用方处理。
    """
    if not provider_id:
        return None
    try:
        for p in load_providers():
            if p.id == provider_id and p.base_url and p.model and not is_non_chat_model(p.model, p.name):
                return ModelConfig(
                    p.base_url, p.api_key, p.model, p.temperature,
                    provider_id=p.id, provider_name=p.name, protocol=p.protocol, thinking_mode=p.thinking_mode,
                    reasoning_effort=p.reasoning_effort, supports_tools=p.supports_tools, supports_images=p.supports_images, context_window=p.context_window, max_tokens=p.max_tokens,
                )
    except Exception as e:  # noqa: BLE001
        _log.warning(f"按 id 解析配置失败: {e}")
    return None


def _auto_vision_config() -> Optional[ModelConfig]:
    """用户没指定视觉模型时，按名字挑出唯一的视觉模型作兜底。

    命中就写日志说明用了哪一条，否则用户后面看到「模型看不到图片」会不知道
    到底有没有配过；没命中就返回 None，让调用方明确降级。
    """
    try:
        from personai.providers.vision_pick import pick_vision_candidate

        picked = pick_vision_candidate(load_providers())
    except Exception as exc:  # noqa: BLE001
        _log.warning(f"探测视觉模型失败: {exc}")
        return None
    if picked is None:
        return None
    _log.info(f"未配置 visionProviderId，自动选用视觉模型 {picked.model}（{picked.id}）")
    return resolve_model_config_by_id(picked.id)


def resolve_vision_model_config() -> Optional[ModelConfig]:
    """解析「视觉模型」——与对话主模型分开配置（借鉴 HanaAgent 的模型分工）。

    需要发图片（image_url）的调用走这里：主模型往往不支持多模态，
    混用会直接 400。优先级：
      1. app-config 的 visionProviderId（显式指定给全 app 用）
      2. 屏幕感知（sidecar vision_watcher）里已选的 vision_provider_id
         —— 用户在设置里配过屏幕感知模型时直接复用，不必配两遍
      3. 配置里恰好只有一个模型名带 vision/-vl 的 provider（探测式兜底，写日志）
    都没配返回 None，调用方应降级为纯文本而不是硬发图。
    """
    try:
        from personai.config import load_app_config

        pid = load_app_config().get("visionProviderId")
        cfg = resolve_model_config_by_id(pid if isinstance(pid, str) else None)
        if cfg is not None:
            return cfg
    except Exception as e:  # noqa: BLE001
        _log.warning(f"读 visionProviderId 失败: {e}")
    try:
        from personai.common.settings_store import load_vision_settings

        pid = load_vision_settings().get("vision_provider_id")
        cfg = resolve_model_config_by_id(pid if isinstance(pid, str) else None)
        if cfg is not None:
            return cfg
    except Exception as e:  # noqa: BLE001
        _log.warning(f"读屏幕感知视觉模型失败: {e}")
    return _auto_vision_config()

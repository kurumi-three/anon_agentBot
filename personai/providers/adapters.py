"""Stateless builtin wire adapters; ownership is supplied by the plugin host."""
from __future__ import annotations
from dataclasses import dataclass
from typing import Protocol
from .model_config import ModelConfig
from . import provider_protocols as wire


class ResponseDecoder(Protocol):
    usage: dict | None
    done: bool
    def feed(self, value: dict) -> str: ...


class ProviderAdapter(Protocol):
    protocol: str
    supports_stream_usage: bool
    accepts_sse_completion: bool
    requires_stream_completion: bool
    def build_request(self, config: ModelConfig, messages: list[dict], **options) -> tuple: ...
    def headers(self, config: ModelConfig) -> dict[str, str]: ...
    def normalize_response(self, data: dict) -> dict: ...
    def response_usage(self, data: dict) -> dict | None: ...
    def decoder(self) -> ResponseDecoder: ...


def _chunk_usage(obj: dict):
    """从一帧 SSE 里取 usage：顶层（OpenAI/DeepSeek/OpenRouter）或旧版 Kimi 的 choices[].usage。"""
    usage = obj.get("usage")
    if isinstance(usage, dict) and usage:
        return usage
    for choice in obj.get("choices") or []:
        if isinstance(choice, dict) and isinstance(choice.get("usage"), dict):
            return choice["usage"]
    return None


def _chunk_delta(obj: dict) -> str:
    # include_usage 的末帧 choices 为空列表，不能直接 [0]
    choices = obj.get("choices") or [{}]
    first = choices[0] if isinstance(choices[0], dict) else {}
    delta = first.get("delta")
    content = delta.get("content") if isinstance(delta, dict) else ""
    return content if isinstance(content, str) else ""



class ChatCompletionsDecoder:
    def __init__(self) -> None:
        self.usage = None
        self.done = False
        self.served = ''

    def feed(self, value: dict) -> str:
        self.usage = _chunk_usage(value) or self.usage
        self.served = wire.served_model('openai', value) or self.served
        return _chunk_delta(value)


@dataclass(frozen=True)
class BuiltinProtocolAdapter:
    protocol: str

    def __post_init__(self) -> None:
        wire.validate_protocol(self.protocol)

    @property
    def supports_stream_usage(self) -> bool:
        return self.protocol == 'openai'

    @property
    def accepts_sse_completion(self) -> bool:
        return self.protocol == 'openai'

    @property
    def requires_stream_completion(self) -> bool:
        return self.protocol != 'openai'

    def build_request(self, config: ModelConfig, messages: list[dict], **options) -> tuple:
        if config.protocol != self.protocol:
            raise ValueError('模型配置与协议适配器不匹配')
        return wire.build_request(config, messages, **options)

    def headers(self, config: ModelConfig) -> dict[str, str]:
        if config.protocol != self.protocol:
            raise ValueError('模型配置与协议适配器不匹配')
        return wire.request_headers(config)

    def normalize_response(self, data: dict) -> dict:
        return wire.normalize_response(self.protocol, data)

    def response_usage(self, data: dict) -> dict | None:
        return wire.response_usage(self.protocol, data)

    def served_model(self, data: dict) -> str:
        return wire.served_model(self.protocol, data)

    def decoder(self) -> ResponseDecoder:
        return ChatCompletionsDecoder() if self.protocol == 'openai' else wire.StreamDecoder(self.protocol)

"""Stateless builtin wire adapters; ownership is supplied by the plugin host."""
from __future__ import annotations
from dataclasses import dataclass, field
import json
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


def _chunk_reasoning(obj: dict) -> str:
    choices = obj.get("choices") or [{}]
    first = choices[0] if isinstance(choices[0], dict) else {}
    delta = first.get("delta")
    if not isinstance(delta, dict):
        return ""
    reasoning = delta.get("reasoning_content")
    if not isinstance(reasoning, str) and isinstance(delta.get("reasoning"), str):
        reasoning = delta.get("reasoning")
    return reasoning if isinstance(reasoning, str) else ""



class ChatCompletionsDecoder:
    def __init__(self) -> None:
        self.usage = None
        self.done = False
        self.served = ''
        self.reasoning_delta = ''
        self._reasoning: list[str] = []

    @property
    def reasoning_text(self) -> str:
        return ''.join(self._reasoning)

    def feed(self, value: dict) -> str:
        self.usage = _chunk_usage(value) or self.usage
        self.served = wire.served_model('openai', value) or self.served
        self.reasoning_delta = _chunk_reasoning(value)
        if self.reasoning_delta:
            self._reasoning.append(self.reasoning_delta)
        return _chunk_delta(value)


@dataclass
class _FunctionDelta:
    call_id: str = ''
    name: list[str] = field(default_factory=list)
    arguments: list[str] = field(default_factory=list)

    def append(self, item: dict) -> None:
        call_id = item.get('id')
        function = item.get('function') or {}
        if (item.get('type') not in (None, 'function') or not isinstance(function, dict)
                or call_id is not None and not isinstance(call_id, str)):
            raise wire.ProviderResponseError('invalid_tool_stream')
        if call_id:
            if self.call_id and self.call_id != call_id:
                raise wire.ProviderResponseError('invalid_tool_stream')
            self.call_id = call_id
        for key, fragments in (('name', self.name), ('arguments', self.arguments)):
            part = function.get(key)
            if part is not None:
                if not isinstance(part, str):
                    raise wire.ProviderResponseError('invalid_tool_stream')
                fragments.append(part)

    def complete(self) -> dict:
        name = ''.join(self.name)
        arguments = ''.join(self.arguments)
        try:
            valid = isinstance(json.loads(arguments), dict)
        except ValueError:
            valid = False
        if not self.call_id.strip() or not name.strip() or not valid:
            raise wire.ProviderResponseError('incomplete_tool_calls')
        return {'id': self.call_id, 'type': 'function',
                'function': {'name': name, 'arguments': arguments}}


class ChatCompletionsToolDecoder(ChatCompletionsDecoder):
    """Accumulate one choice's structured tool calls until the model settles it."""

    def __init__(self) -> None:
        super().__init__()
        self._calls: dict[int, _FunctionDelta] = {}
        self.finish_reason = ''

    def feed(self, value: dict) -> str:
        if value.get('error'):
            raise wire.ProviderResponseError('upstream_error')
        choices = value.get('choices') or []
        if choices:
            choice = choices[0]
            delta = choice.get('delta') if isinstance(choice, dict) else None
            if delta is not None and (not isinstance(delta, dict) or self.finish_reason and delta):
                raise wire.ProviderResponseError('invalid_tool_stream')
        text = super().feed(value)
        if not choices:
            return ''
        choice = choices[0]
        delta = choice.get('delta') or {}
        if not isinstance(delta, dict) or self.finish_reason and delta:
            raise wire.ProviderResponseError('invalid_tool_stream')
        calls = delta.get('tool_calls')
        if calls is not None:
            if not isinstance(calls, list):
                raise wire.ProviderResponseError('invalid_tool_stream')
            for item in calls:
                index = item.get('index') if isinstance(item, dict) else None
                if type(index) is not int or index < 0:
                    raise wire.ProviderResponseError('invalid_tool_stream')
                self._calls.setdefault(index, _FunctionDelta()).append(item)
        self.finish_reason = choice.get('finish_reason') or self.finish_reason
        return text

    def complete(self, content: str) -> dict:
        if not self.finish_reason:
            raise wire.ProviderResponseError('incomplete_tool_stream')
        message = {'role': 'assistant', 'content': content}
        if self._calls or self.finish_reason == 'tool_calls':
            if not self._calls or self.finish_reason != 'tool_calls':
                raise wire.ProviderResponseError('incomplete_tool_calls')
            calls = [self._calls[index].complete() for index in sorted(self._calls)]
            if len({call['id'] for call in calls}) != len(calls):
                raise wire.ProviderResponseError('invalid_tool_stream')
            message['tool_calls'] = calls
        if self._reasoning:
            message['reasoning_content'] = ''.join(self._reasoning)
        return message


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

    def tool_decoder(self) -> ChatCompletionsToolDecoder | None:
        return ChatCompletionsToolDecoder() if self.protocol == 'openai' else None

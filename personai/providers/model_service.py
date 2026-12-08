"""Host-owned model calls: isolated request snapshots and protocol lifetimes."""
from __future__ import annotations
from copy import deepcopy
from dataclasses import replace
import threading
from typing import Callable, Optional
import httpx
from . import model_config, requests
from .adapters import ProviderAdapter
from .model_config import ModelConfig, Mode
from .registry import ProviderRegistry


class ModelService:
    def __init__(self, *, registry: ProviderRegistry | None = None) -> None:
        self._providers = registry if registry is not None else ProviderRegistry()

    def register_adapter(self, adapter: ProviderAdapter) -> Callable[[], bool]:
        return self._providers.register(adapter)

    def activate(self, stop: threading.Event) -> None:
        self._providers.activate(stop)

    def stop(self) -> bool:
        return self._providers.stop()

    def status(self) -> dict:
        return self._providers.status()

    @staticmethod
    def _snapshot(config: ModelConfig | None, mode: Mode) -> ModelConfig:
        # New defaults are resolved per call. Caller-owned objects cannot change
        # an in-flight retry's model, credentials, protocol or usage attribution.
        return replace(config if config is not None else model_config.resolve_model_config(mode))

    def complete_chat_result(self, messages: list[dict], mode: Mode = 'default', *,
                             config: ModelConfig | None = None, max_tokens: int | None = None,
                             timeout: float = 30.0, retries: int = 2, should_stop=None,
                             tools: list | None = None, tool_choice: str | dict | None = None):
        cfg = self._snapshot(config, mode)
        if not bool(getattr(cfg, 'supports_tools', True)):
            tools, tool_choice = None, None
        messages, tools, tool_choice = deepcopy((messages, tools, tool_choice))
        with self._providers.request(cfg.protocol, should_stop) as request:
            result = requests.complete_chat_result(messages, config=cfg, adapter=request.adapter,
                max_tokens=max_tokens, timeout=timeout, retries=retries, should_stop=request.should_stop,
                tools=tools, tool_choice=tool_choice)
            request.check_provider()
            return result

    def stream_chat(self, messages: list[dict], mode: Mode = 'default', *,
                    config: ModelConfig | None = None, on_delta=None, on_reasoning=None, should_stop=None,
                    max_tokens: int | None = None, timeout: float = 30.0, retries: int = 2) -> str:
        cfg = self._snapshot(config, mode)
        messages = deepcopy(messages)
        with self._providers.request(cfg.protocol, should_stop) as request:
            text = requests.stream_chat(messages, config=cfg, adapter=request.adapter,
                on_delta=on_delta, on_reasoning=on_reasoning, should_stop=request.should_stop, max_tokens=max_tokens,
                timeout=timeout, retries=retries)
            request.check_provider()
            return text

    def stream_chat_result(self, messages: list[dict], mode: Mode = 'default', *,
                           config: ModelConfig | None = None, on_delta=None, on_reasoning=None, should_stop=None,
                           max_tokens: int | None = None, timeout: float = 30.0, retries: int = 2,
                           tools: list | None = None, tool_choice: str | dict | None = None):
        """Stream a tool-capable reply when the active adapter supports it."""
        cfg = self._snapshot(config, mode)
        if not bool(getattr(cfg, 'supports_tools', True)):
            tools, tool_choice = None, None
        messages, tools, tool_choice = deepcopy((messages, tools, tool_choice))
        with self._providers.request(cfg.protocol, should_stop) as request:
            factory = getattr(request.adapter, 'tool_decoder', None)
            decoder = factory() if callable(factory) else None
            options = dict(config=cfg, adapter=request.adapter, should_stop=request.should_stop,
                           max_tokens=max_tokens, timeout=timeout, retries=retries,
                           tools=tools, tool_choice=tool_choice)
            if decoder is None:
                result = requests.complete_chat_result(messages, **options)
            else:
                result = requests.stream_chat_result(messages, **options, on_delta=on_delta,
                                                     on_reasoning=on_reasoning, tool_decoder=decoder)
            request.check_provider()
            return result

    def list_models(self, config: ModelConfig, *, timeout: float = 10.0, should_stop=None) -> list[str]:
        return list(self.list_model_catalog(config, timeout=timeout, should_stop=should_stop))

    def list_model_catalog(self, config: ModelConfig, *, timeout: float = 10.0,
                           should_stop=None) -> dict[str, int | None]:
        cfg = self._snapshot(config, 'default')
        with self._providers.request(cfg.protocol, should_stop) as request:
            result = requests.list_model_catalog(cfg, request.adapter, timeout=timeout, should_stop=request.should_stop)
            request.check_provider()
            return result

    def complete_chat(
        self,
        messages: list[dict],
        mode: Mode = "default",
        *,
        config: Optional[ModelConfig] = None,
        max_tokens: Optional[int] = None,
        timeout: float = 30.0,
        retries: int = 2,
        should_stop=None,
        tools: Optional[list] = None,
        tool_choice: Optional[str | dict] = None,
    ) -> str:
        """非流式聊天补全。返回助手回复文本。

        config 显式给定时用它（多帮手协作里每个帮手挂各自模型）；否则用统一默认配置。
        retries：仅对连接阶段失败重试(见 _RETRIABLE_ERRORS)；0 表示只试一次。
        should_stop：给定时,请求或退避期间取消会关闭连接并抛出 RequestCancelled。
        tools：可选 function calling schemas；若模型返回 tool_calls 且无文本，
        返回空串（调用方应改用 complete_chat_result）。
        """
        result = self.complete_chat_result(
            messages,
            mode,
            config=config,
            max_tokens=max_tokens,
            timeout=timeout,
            retries=retries,
            should_stop=should_stop,
            tools=tools,
            tool_choice=tool_choice,
        )
        if result.tool_calls and not (result.content or "").strip():
            # 兼容旧调用方：有 tool 无文本时不抛，返回空串
            return result.content or ""
        content = result.content or ""
        if not content.strip() and not result.tool_calls:
            raise RuntimeError("Provider response did not include assistant content.")
        return content

    def test_connection(self, config: ModelConfig, *, timeout: float = 15.0) -> tuple[bool, str]:
        """用给定配置发一个最小请求，验证能否连上。返回 (是否成功, 提示信息)。

        给「模型设置」的测试连接按钮用：填完表单不必先保存、也不必去聊天，
        就能知道 base_url / api_key / model 这套配置是否真能打通。
        缺字段、网络错误、鉴权失败、模型不存在都会被归类成可读提示。
        """
        if not config.base_url:
            return False, "缺少 Base URL"
        if not config.model:
            return False, "缺少模型名"
        try:
            # retries=0:测试连接是即时探测,用户在等结论,不做退避重试拖慢反馈
            reply = self.complete_chat(
                [{"role": "user", "content": "ping"}],
                config=config,
                timeout=timeout,
                retries=0,
            )
        except httpx.TimeoutException:
            return False, f"连接超时（>{timeout:.0f}s），检查 Base URL 或网络"
        except httpx.ConnectError:
            return False, "无法连接到 Base URL，检查地址/端口是否正确、服务是否启动"
        except RuntimeError as e:
            msg = str(e)
            if "401" in msg or "403" in msg:
                return False, "鉴权失败（401/403），检查 API Key"
            if "404" in msg:
                return False, "端点或模型不存在（404），检查 Base URL 与模型名"
            return False, msg
        except Exception as e:  # noqa: BLE001
            return False, f"出错：{e}"
        snippet = (reply or "").strip().replace("\n", " ")[:40]
        return True, f"连接成功，模型已回复：{snippet}"

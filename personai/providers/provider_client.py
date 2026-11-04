"""模型 provider 解析与聊天补全。

配置解析优先级（与 Electron 版同构，复用同一份 .personai/ 配置文件）：
  1) .personai/model-providers.json 里按以下顺序选 providerId：
     a) 全局默认（app-config.json 的 selectedProviderId）；
     b) 第一个 enabled 的 provider。
  2) 全部失败回退到环境变量（AI_BASE_URL / AI_API_KEY / AI_MODEL 等）。

用可取消的 httpx 异步传输提供同步接口（PyQt 主循环之外用线程调用），非流式 + SSE 流式都支持。
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from itertools import chain
from typing import Iterable, Optional

import httpx
from personai.providers.provider_protocols import build_request, normalize_response, response_usage, StreamDecoder, validate_protocol, ProviderResponseError
from personai.providers.provider_transport import post as _post, stream as _stream, RequestCancelled, RequestDeadlineExceeded

from personai.config import get_personai_dir

from personai.common.log import get_logger

_log = get_logger("provider_client")

# 旧 API 的参数类型别名；调用值不再参与 Provider 选择。
Mode = str

# 重试策略:只对「请求确定没送达服务器」的错误重试——连接建立、连接池等待阶段
# 失败时补全绝不会产生。ReadTimeout/ReadError/RemoteProtocolError 等发生时请求
# 可能已抵达并被处理,而 /chat/completions 是非幂等 POST(盲目重试会重复补全甚至
# 重复计费),故一律不重试。测试连接按钮传 retries=0,保持探测即时。
_RETRIABLE_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
_DEFAULT_RETRIES = 2            # 首次尝试之外最多再重试 2 次(共 3 次)
_RETRY_BACKOFF_SECONDS = 0.5    # 线性退避:第 n 次重试前等 0.5 * n 秒
_RETRY_SLEEP_SLICE = 0.1        # 退避睡眠切片:每 0.1s 醒来查一次 should_stop


def _interruptible_sleep(seconds: float, should_stop, deadline=None) -> bool:
    """分片睡眠,期间可被 should_stop 打断。返回是否已被取消。

    退避不能用整段 time.sleep:用户在退避期间点了取消,不该等满再重试。
    每个切片前查一次,睡满后再查一次(否则最后一个切片内的取消会漏掉)。
    """
    slept = 0.0
    while slept < seconds:
        if should_stop and should_stop():
            return True
        delay = min(_RETRY_SLEEP_SLICE, seconds - slept)
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RequestDeadlineExceeded('模型请求超过总等待时限')
            delay = min(delay, remaining)
        time.sleep(delay)
        slept += delay
    if deadline is not None and time.monotonic() >= deadline:
        raise RequestDeadlineExceeded('模型请求超过总等待时限')
    return bool(should_stop and should_stop())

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
    supports_images: bool = False

    def __post_init__(self):
        validate_protocol(self.protocol)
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
    supports_images: bool = False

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
                supports_images=p.get("supportsImages") is True,
            )
        )
    return out


def _get_active_provider(
    providers: Iterable[Provider], selected_id: Optional[str]
) -> Optional[Provider]:
    """selectedId 命中且 enabled → 它；否则第一个 enabled；否则 None。"""
    pros = list(providers)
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
                    supports_images=active.supports_images,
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
            if p.id == provider_id and p.base_url and p.model:
                return ModelConfig(
                    p.base_url, p.api_key, p.model, p.temperature,
                    provider_id=p.id, provider_name=p.name, protocol=p.protocol, thinking_mode=p.thinking_mode,
                    supports_images=p.supports_images,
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


# ---------- 聊天补全 ----------

# 流式请求默认带 stream_options.include_usage：DashScope/Ollama 等不带就不回传用量。
# 少数端点（如 Mistral）会拒绝这个字段：收到 400/422 时去掉字段重发一次，
# 重发成功才记住这个地址，之后不再发送。非流式请求一律不带——DeepSeek 对
# 非流式请求带 stream_options 直接 400。
_STREAM_USAGE_REJECTED: set[str] = set()


def _record_usage(cfg: ModelConfig, raw_usage, *, messages: list[dict],
                  output_text: str = '', tool_calls=None, tools=None,
                  streamed: bool, status: str, timer) -> None:
    from personai.metrics.usage import record_call
    record_call(raw_usage, messages=messages, output_text=output_text,
                tool_calls=tool_calls, tools=tools, provider_id=cfg.provider_id,
                provider_name=cfg.provider_name, model=cfg.model,
                streamed=streamed, status=status, latency_ms=timer.elapsed_ms())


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


def describe_error(exc: BaseException) -> str:
    """可诊断的异常描述。

    httpx 的连接类异常经常 str() 是空串(尤其连接超时/池超时),只打 str(exc)
    会留下「重试:%s」后面什么都没有的日志,线上无法判断是 DNS、拒绝连接还是
    超时。所以类型名始终带上,消息为空时显式说明,不留空尾。
    """
    detail = str(exc).strip()
    name = type(exc).__name__
    return f"{name}: {detail}" if detail else f"{name}(无错误消息)"


def _annotate_connect_error(exc: BaseException, attempts: int, what: str) -> None:
    """就地把「连不上」的消息换成可诊断的句子。

    保留原异常类型：上游可能按 httpx 类型捕获，换类型是破坏契约。只换消息，
    因为空消息异常走到 Agent 层会被兜底成 "runtime failed"，UI 再翻译成
    「Agent 运行环境当前不可用」——把网络故障说成运行环境故障，排查方向直接跑偏。
    """
    note = (
        f"模型接口{what}:{describe_error(exc)};本次共尝试 {attempts} 次。"
        "请检查网络、代理设置与模型服务地址(base_url)是否可用。"
    )
    try:
        exc.args = (note,)
    except Exception:  # noqa: BLE001
        # 只读/不可变异常就放弃修饰，宁可消息粗糙也不能盖掉真实异常。
        pass


def _post_with_retry(
    url: str, headers: dict, payload: dict, timeout: float, retries: int, should_stop=None
) -> httpx.Response:
    """发 POST;仅在连接阶段失败(请求没送达)时退避重试,守住 POST 非幂等。

    should_stop 给定时,退避期间被取消就立刻抛出 RequestCancelled,不等满也不再重试。
    """
    deadline = time.monotonic() + timeout
    attempts = max(0, retries) + 1
    for attempt in range(1, attempts + 1):
        try:
            return _post(url, headers=headers, json=payload, timeout=timeout, should_stop=should_stop, deadline=deadline)
        except _RETRIABLE_ERRORS as e:
            if attempt >= attempts:
                _annotate_connect_error(e, attempts, "连接失败")
                raise
            _log.warning("连接失败,准备第 %d/%d 次重试:%s", attempt, attempts - 1, describe_error(e))
            if _interruptible_sleep(_RETRY_BACKOFF_SECONDS * attempt, should_stop, deadline):
                raise RequestCancelled('模型请求已取消') from e
    raise AssertionError("unreachable")  # 循环要么 return 要么 raise


def _request_headers(api_key: str) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


def _parse_tool_calls(message: dict) -> list:
    """Extract OpenAI-style tool_calls from an assistant message."""
    from personai.tools.types import ToolCall

    raw_calls = message.get("tool_calls")
    if not isinstance(raw_calls, list):
        return []
    out: list = []
    for item in raw_calls:
        if not isinstance(item, dict):
            continue
        fn = item.get("function") if isinstance(item.get("function"), dict) else {}
        name = str((fn or {}).get("name") or item.get("name") or "").strip()
        if not name:
            continue
        call_id = str(item.get("id") or "").strip()
        args_raw = (fn or {}).get("arguments")
        if args_raw is None:
            args_raw = item.get("arguments")
        if isinstance(args_raw, dict):
            args = args_raw
            args_raw_str = json.dumps(args_raw, ensure_ascii=False)
        else:
            args_raw_str = str(args_raw or "").strip() or "{}"
            try:
                parsed = json.loads(args_raw_str)
                args = parsed if isinstance(parsed, dict) else {}
            except json.JSONDecodeError:
                args = {}
        out.append(
            ToolCall(
                id=call_id or f"call_{len(out)+1}",
                name=name,
                arguments=args,
                arguments_raw=args_raw_str,
            )
        )
    return out


def complete_chat_result(
    messages: list[dict],
    mode: Mode = "default",
    *,
    config: Optional[ModelConfig] = None,
    max_tokens: Optional[int] = None,
    timeout: float = 30.0,
    retries: int = _DEFAULT_RETRIES,
    should_stop=None,
    tools: Optional[list] = None,
    tool_choice: Optional[str | dict] = None,
):
    """非流式补全，返回 ChatCompletionResult（可含 tool_calls）。

    tools / tool_choice 为 OpenAI function calling 字段；不支持的端点会 4xx，
    由上层 tool loop 降级为无工具调用。
    """
    from personai.tools.types import ChatCompletionResult

    cfg = config or resolve_model_config(mode)
    url, headers, payload = build_request(cfg, messages, max_tokens=max_tokens, tools=tools, tool_choice=tool_choice)
    from personai.metrics.usage import CallTimer

    timer = CallTimer()
    resp = _post_with_retry(url, headers, payload, timeout, retries, should_stop)
    if resp.status_code >= 400:
        raise RuntimeError(f"Provider request failed: {resp.status_code} {resp.text}")
    raw_usage, content, tool_calls, status = None, "", [], "error"
    try:
        body = resp.text
        # 个别兼容端点会无视 stream:false 返回 SSE，仍由同一出口记一次。
        if body.lstrip().startswith("data:") and cfg.protocol == "openai":
            content, raw_usage = _parse_sse_with_usage(body, require_content=False)
            if not content.strip():
                raise RuntimeError("Provider SSE response did not include content.")
            status = "ok"
            return ChatCompletionResult(content=content, finish_reason="stop")
        data = resp.json()
        raw_usage = response_usage(cfg.protocol, data) if isinstance(data, dict) else None
        data = normalize_response(cfg.protocol, data)
        choice = (data.get("choices") or [{}])[0]
        message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
        content = message.get("content")
        if content is None:
            content = ""
        if not isinstance(content, str):
            content = str(content)
        tool_calls = _parse_tool_calls(message)
        finish_reason = str(choice.get("finish_reason") or "")
        # tool_calls 时 content 可为空，这是合法的。
        if not tool_calls and not content.strip():
            if finish_reason == 'length':
                raise ProviderResponseError('output_limit')
            if message.get('reasoning_content'):
                raise ProviderResponseError('reasoning_only')
            if finish_reason == 'content_filter':
                raise ProviderResponseError('content_filtered')
            raise ProviderResponseError('empty_content')
        status = "ok"
        return ChatCompletionResult(content=content, tool_calls=tool_calls,
                                    finish_reason=finish_reason, raw_message=message)
    finally:
        # A 2xx response may contain billable usage even when its content is invalid.
        _record_usage(cfg, raw_usage, messages=messages, output_text=content,
                      tool_calls=tool_calls, tools=tools, streamed=False, status=status, timer=timer)


def complete_chat(
    messages: list[dict],
    mode: Mode = "default",
    *,
    config: Optional[ModelConfig] = None,
    max_tokens: Optional[int] = None,
    timeout: float = 30.0,
    retries: int = _DEFAULT_RETRIES,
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
    result = complete_chat_result(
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


def test_connection(config: ModelConfig, *, timeout: float = 15.0) -> tuple[bool, str]:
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
        reply = complete_chat(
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


def _parse_sse(body: str) -> str:
    return _parse_sse_with_usage(body)[0]


def _parse_sse_with_usage(body: str, *, require_content: bool = True) -> tuple[str, Optional[dict]]:
    full = []
    usage = None
    for line in body.splitlines():
        if not line.startswith("data:"):
            continue
        payload = line[len("data:"):].strip()
        if payload == "[DONE]":
            break
        try:
            chunk = json.loads(payload)
        except json.JSONDecodeError:
            continue
        if not isinstance(chunk, dict):
            continue
        usage = _chunk_usage(chunk) or usage
        delta = _chunk_delta(chunk)
        if delta:
            full.append(delta)
    text = "".join(full)
    if not text and require_content:
        raise RuntimeError("Provider SSE response did not include content.")
    return text, usage


def stream_chat(
    messages: list[dict],
    mode: Mode = "default",
    *,
    config: Optional[ModelConfig] = None,
    on_delta=None,
    should_stop=None,
    max_tokens: Optional[int] = None,
    timeout: float = 30.0,
    retries: int = _DEFAULT_RETRIES,
) -> str:
    """流式聊天补全：每个文本片段回调 on_delta(text)，返回完整文本。

    config 显式给定时用它（多帮手协作里每个帮手挂各自模型）；否则用统一默认配置。
    retries：仅在「连接阶段失败且还没吐出任何内容」时退避重试——一旦开始产出
    就不重试(否则会重复回调 on_delta,且服务端已在生成非幂等补全)。
    """
    cfg = config or resolve_model_config(mode)
    url, headers, payload = build_request(cfg, messages, stream=True, max_tokens=max_tokens)
    usage_key = cfg.base_url.rstrip("/")
    from personai.metrics.usage import CallTimer

    deadline = time.monotonic() + timeout
    attempts = max(0, retries) + 1
    attempt = 0
    skip_usage_field = False
    while attempt < attempts:
        attempt += 1
        # 每次尝试前查取消:重试前用户可能已点停,不该再开新连接产出内容
        if should_stop and should_stop():
            return ""
        with_usage = cfg.protocol == "openai" and not skip_usage_field and usage_key not in _STREAM_USAGE_REJECTED
        request_payload = (
            {**payload, "stream_options": {"include_usage": True}} if with_usage else payload
        )
        collected: list[str] = []
        usage_raw = None
        decoder = StreamDecoder(cfg.protocol)
        responded = False
        cancelled = False
        timer = CallTimer()
        try:
            with _stream(
                "POST", url, headers=headers, json=request_payload, timeout=timeout, should_stop=should_stop, deadline=deadline
            ) as resp:
                if resp.status_code >= 400:
                    body_text = resp.read().decode("utf-8", "ignore")
                    if with_usage and resp.status_code in (400, 422):
                        # 可能是端点不认 stream_options:去掉重发一次,不占重试次数。
                        # 只有重发成功才记住这个地址——否则会把「上下文超长」之类的
                        # 400 误判成不支持,让这个端点从此再也拿不到用量
                        skip_usage_field = True
                        attempt -= 1
                        continue
                    raise RuntimeError(
                        f"Provider request failed: {resp.status_code} {body_text}"
                    )
                responded = True
                if skip_usage_field and usage_key not in _STREAM_USAGE_REJECTED:
                    _STREAM_USAGE_REJECTED.add(usage_key)
                    _log.info("端点不接受 stream_options,之后不再发送: %s", usage_key)
                buffer = ""
                # Flush a final SSE usage line even if the gateway omitted its newline.
                for chunk in chain(resp.iter_text(), ("\n",)):
                    if should_stop and should_stop():
                        cancelled = True
                        break
                    buffer += chunk
                    lines = buffer.split("\n")
                    buffer = lines.pop()
                    done = False
                    for line in lines:
                        if should_stop and should_stop():
                            cancelled = True
                            done = True
                            break
                        if not line.startswith("data:"):
                            continue
                        payload_line = line[len("data:"):].strip()
                        if payload_line == "[DONE]":
                            done = True
                            break
                        try:
                            obj = json.loads(payload_line)
                        except json.JSONDecodeError:
                            continue
                        if not isinstance(obj, dict):
                            continue
                        # 有的网关把 usage 放倒数第二帧、末帧给空值,取最后一次非空
                        if cfg.protocol == "openai":
                            usage_raw = _chunk_usage(obj) or usage_raw
                            delta = _chunk_delta(obj)
                        else:
                            delta = decoder.feed(obj)
                            usage_raw = decoder.usage
                            done = decoder.done
                        if delta:
                            collected.append(delta)
                            if on_delta:
                                on_delta(delta)
                    if done:
                        break
            if cfg.protocol != "openai" and not cancelled and not decoder.done:
                raise RuntimeError("Provider stream ended before completion")
            text = "".join(collected)
            _record_usage(cfg, usage_raw, messages=messages, output_text=text, streamed=True,
                          status="cancelled" if cancelled else "ok", timer=timer)
            return text
        except _RETRIABLE_ERRORS as e:
            # 只有连接阶段就失败(还没产出)才重试;否则已回调过 on_delta,重试会重复
            if responded:
                _record_usage(cfg, usage_raw, messages=messages, output_text="".join(collected),
                              streamed=True, status="error", timer=timer)
                raise
            if collected or attempt >= attempts:
                _annotate_connect_error(e, attempts, "流式连接失败")
                raise
            _log.warning("流式连接失败,准备第 %d/%d 次重试:%s", attempt, attempts - 1, describe_error(e))
            if _interruptible_sleep(_RETRY_BACKOFF_SECONDS * attempt, should_stop, deadline):
                raise RequestCancelled('模型请求已取消') from e
        except RequestCancelled:
            text = "".join(collected)
            _record_usage(cfg, usage_raw, messages=messages, output_text=text, streamed=True,
                          status="cancelled", timer=timer)
            return text
        except Exception:
            # 已开始产出后断流:服务端多半已计费,按已收到的内容估算记一笔
            if responded:
                _record_usage(cfg, usage_raw, messages=messages, output_text="".join(collected),
                              streamed=True, status="error", timer=timer)
            raise
    raise AssertionError("unreachable")  # 循环要么 return 要么 raise

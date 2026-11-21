"""Internal request engine. Business callers use ModelService."""
from __future__ import annotations
import json
import time
from itertools import chain
from typing import Optional
import httpx
from personai.common.log import get_logger
from .model_config import ModelConfig, context_window_value
from .adapters import ProviderAdapter, _chunk_usage, _chunk_delta
from . import provider_protocols
from .provider_protocols import ProviderResponseError, ProviderHTTPError
from .provider_transport import post as _post, stream as _stream, get_bytes as _get_bytes, RequestCancelled, RequestDeadlineExceeded

_log = get_logger('providers.requests')


def _observe_budget(messages, tools, config, max_tokens=None) -> None:
    """Context-compression review, step 1: log what this request weighs. Never changes it.

    Any failure here is swallowed: a measurement must not block a reply.
    """
    try:
        from personai.providers.budget import measure
        report = measure(messages, tools, context_window=config.context_window,
                         max_tokens=max_tokens, protocol=config.protocol)
        _log.info('%s model=%s', report.as_log_line(), getattr(config, 'model', ''))
    except Exception:  # noqa: BLE001
        _log.debug('request budget measurement failed', exc_info=True)
_RETRIABLE_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
_DEFAULT_RETRIES = 2
_RETRY_BACKOFF_SECONDS = 0.5
_RETRY_SLEEP_SLICE = 0.1
_STREAM_USAGE_REJECTED: set[str] = set()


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


def _usage_counters(raw_usage, prefix: str = '') -> dict:
    """The numeric fields of a provider's usage object, flattened one level deep.

    Numbers only: a usage object carries counts, and anything else (text, ids)
    is dropped so the log can never hold message content.
    """
    out: dict = {}
    if not isinstance(raw_usage, dict):
        return out
    for key, value in raw_usage.items():
        name = f'{prefix}{key}'
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            out[name] = value
        elif isinstance(value, dict) and not prefix:
            out.update(_usage_counters(value, prefix=f'{key}.'))
    return out


def _log_raw_usage(cfg: ModelConfig, raw_usage, *, streamed: bool) -> None:
    """Log the provider's own usage counters as received, before any normalisation.

    Diagnostic for 2026-11-16: whether an Anthropic-style relay counts cached
    tokens inside input_tokens (then parse_usage would count them twice). On by
    default while that is unsettled; app-config ``diagnostics.rawUsage: false``
    turns it off. Never raises.
    """
    try:
        from personai.config import load_app_config
        section = load_app_config().get('diagnostics')
        if isinstance(section, dict) and section.get('rawUsage') is False:
            return
        counters = _usage_counters(raw_usage)
        if not counters:
            return
        _log.info('raw-usage protocol=%s provider=%s model=%s streamed=%s %s',
                  cfg.protocol, cfg.provider_id, cfg.model, streamed,
                  ' '.join(f'{k}={v}' for k, v in sorted(counters.items())))
    except Exception:  # noqa: BLE001
        _log.debug('raw usage logging failed', exc_info=True)


def _decoded_served(decoder) -> str:
    return str(getattr(decoder, 'served', '') or '')


def _record_usage(cfg: ModelConfig, raw_usage, *, messages: list[dict],
                  output_text: str = '', tool_calls=None, tools=None,
                  streamed: bool, status: str, timer, served: str = '') -> None:
    _log_raw_usage(cfg, raw_usage, streamed=streamed)
    from personai.metrics.usage import record_call
    record_call(raw_usage, messages=messages, output_text=output_text,
                tool_calls=tool_calls, tools=tools, provider_id=cfg.provider_id,
                provider_name=cfg.provider_name, model=cfg.model, served_model=served,
                streamed=streamed, status=status, latency_ms=timer.elapsed_ms())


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
    raise AssertionError("unreachable")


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
    *,
    config: ModelConfig,
    adapter: ProviderAdapter,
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

    cfg = config
    _observe_budget(messages, tools, cfg, max_tokens=max_tokens)
    url, headers, payload = adapter.build_request(cfg, messages, max_tokens=max_tokens, tools=tools, tool_choice=tool_choice)
    from personai.metrics.usage import CallTimer

    timer = CallTimer()
    resp = _post_with_retry(url, headers, payload, timeout, retries, should_stop)
    if resp.status_code >= 400:
        raise ProviderHTTPError(resp.status_code, resp.text)
    raw_usage, content, tool_calls, status, served = None, "", [], "error", ""
    try:
        body = resp.text
        # 个别兼容端点会无视 stream:false 返回 SSE，仍由同一出口记一次。
        if body.lstrip().startswith("data:") and adapter.accepts_sse_completion:
            content, raw_usage, served = _parse_sse_with_usage(body, require_content=False, with_model=True)
            if not content.strip():
                raise RuntimeError("Provider SSE response did not include content.")
            status = "ok"
            return ChatCompletionResult(content=content, finish_reason="stop")
        data = resp.json()
        raw_usage = adapter.response_usage(data) if isinstance(data, dict) else None
        served = _served_of(adapter, data)
        data = adapter.normalize_response(data)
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
                      tool_calls=tool_calls, tools=tools, streamed=False, status=status, timer=timer,
                      served=served)


def _served_of(adapter, data) -> str:
    """The model the reply names; '' when the adapter cannot say or it fails."""
    try:
        reader = getattr(adapter, 'served_model', None)
        return reader(data) if callable(reader) else ''
    except Exception:  # noqa: BLE001
        return ''


def _parse_sse(body: str) -> str:
    return _parse_sse_with_usage(body)[0]


def _parse_sse_with_usage(body: str, *, require_content: bool = True, with_model: bool = False):
    full = []
    usage = None
    served = ""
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
        served = provider_protocols.served_model('openai', chunk) or served
        delta = _chunk_delta(chunk)
        if delta:
            full.append(delta)
    text = "".join(full)
    if not text and require_content:
        raise RuntimeError("Provider SSE response did not include content.")
    return (text, usage, served) if with_model else (text, usage)


def stream_chat(
    messages: list[dict],
    *,
    config: ModelConfig,
    adapter: ProviderAdapter,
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
    cfg = config
    _observe_budget(messages, None, cfg, max_tokens=max_tokens)
    url, headers, payload = adapter.build_request(cfg, messages, stream=True, max_tokens=max_tokens)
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
        with_usage = adapter.supports_stream_usage and not skip_usage_field and usage_key not in _STREAM_USAGE_REJECTED
        request_payload = (
            {**payload, "stream_options": {"include_usage": True}} if with_usage else payload
        )
        collected: list[str] = []
        usage_raw = None
        decoder = adapter.decoder()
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
                    raise ProviderHTTPError(resp.status_code, body_text)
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
                        delta = decoder.feed(obj)
                        usage_raw = decoder.usage
                        done = decoder.done
                        if delta:
                            collected.append(delta)
                            if on_delta:
                                on_delta(delta)
                    if done:
                        break
            if adapter.requires_stream_completion and not cancelled and not decoder.done:
                raise RuntimeError("Provider stream ended before completion")
            text = "".join(collected)
            _record_usage(cfg, usage_raw, messages=messages, output_text=text, streamed=True,
                          status="cancelled" if cancelled else "ok", timer=timer, served=_decoded_served(decoder))
            return text
        except _RETRIABLE_ERRORS as e:
            # 只有连接阶段就失败(还没产出)才重试;否则已回调过 on_delta,重试会重复
            if responded:
                _record_usage(cfg, usage_raw, messages=messages, output_text="".join(collected),
                              streamed=True, status="error", timer=timer, served=_decoded_served(decoder))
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
                          status="cancelled", timer=timer, served=_decoded_served(decoder))
            return text
        except Exception:
            # 已开始产出后断流:服务端多半已计费,按已收到的内容估算记一笔
            if responded:
                _record_usage(cfg, usage_raw, messages=messages, output_text="".join(collected),
                              streamed=True, status="error", timer=timer, served=_decoded_served(decoder))
            raise
    raise AssertionError("unreachable")


def list_model_catalog(config: ModelConfig, adapter: ProviderAdapter, *, timeout: float,
                       should_stop=None) -> dict[str, int | None]:
    payload = _get_bytes(config.base_url.rstrip('/') + '/models', headers=adapter.headers(config),
                         timeout=timeout, should_stop=should_stop, max_bytes=1_000_000)
    data = json.loads(payload)
    rows = data.get('data') if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ValueError('服务未返回兼容的模型列表，请手动填写模型名。')
    candidates: dict[str, set[int]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        model = row.get('id')
        if not isinstance(model, str) or not 0 < len(model) <= 200:
            continue
        windows = candidates.setdefault(model, set())
        # Total context only. Max input/output tokens are different limits.
        for field in ('context_length', 'context_window', 'max_model_len'):
            if (window := context_window_value(row.get(field))) is not None:
                windows.add(window)
    return dict(sorted((model, next(iter(windows)) if len(windows) == 1 else None)
                       for model, windows in candidates.items())[:1000])

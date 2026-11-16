"""Public accounting entry point for providers and background model calls.

Business callers tag a source; transports call record_call exactly once for each
accepted request. Pure values, SQLite storage and report queries live separately.
Existing public helpers remain available here for compatibility.
"""
from __future__ import annotations

import contextlib
import contextvars
import time
from typing import Any, Iterator, Optional

from personai.metrics import usage_store
from personai.common.log import get_logger
from personai.metrics.reporting_time import DEFAULT_DAYS, MAX_DAYS
from personai.metrics.usage_values import Usage, cost_of, estimate_messages_tokens, estimate_text_tokens, normalize_pricing, parse_usage

_log = get_logger('usage')
_source: contextvars.ContextVar[str] = contextvars.ContextVar('personai_usage_source', default='other')
_session: contextvars.ContextVar[str] = contextvars.ContextVar('personai_usage_session', default='')

@contextlib.contextmanager
def usage_source(source: str, session_id: str = "") -> Iterator[None]:
    """在这段代码里发起的模型调用都记到 source 名下（可嵌套，内层优先）。"""
    token = _source.set(str(source or "other"))
    session_token = _session.set(str(session_id or "")) if session_id else None
    try:
        yield
    finally:
        if session_token is not None:
            _session.reset(session_token)
        _source.reset(token)


def current_source() -> str:
    return _source.get()


def record(usage: Optional[Usage], *, provider_id: str = '', provider_name: str = '',
           model: str = '', source: Optional[str] = None, session_id: Optional[str] = None,
           streamed: bool = False, status: str = 'ok', latency_ms: Optional[float] = None,
           served_model: str = '') -> None:
    """Persist only counters and labels; accounting failures never fail a model call."""
    try:
        if usage is None or not (usage.prompt_tokens or usage.completion_tokens):
            return
        usage_store.append(usage, provider_id=provider_id, provider_name=provider_name,
            model=model, served_model=served_model, source=source or _source.get(),
            session_id=_session.get() if session_id is None else session_id,
            streamed=streamed, status=status, latency_ms=latency_ms)
    except Exception:  # noqa: BLE001
        _log.warning('记录模型用量失败', exc_info=True)


def record_call(raw_usage: Any, *, messages: list[dict], output_text: str = '',
                tool_calls=None, tools=None, provider_id: str = '', provider_name: str = '',
                model: str = '', source: Optional[str] = None, session_id: Optional[str] = None,
                streamed: bool = False, status: str = 'ok', latency_ms: Optional[float] = None,
                served_model: str = '') -> None:
    """Normalize a transport response, or estimate text-only usage without image payloads."""
    try:
        parsed = parse_usage(raw_usage)
        if parsed is None:
            import json
            extra = ''.join(str(getattr(call, 'arguments_raw', '') or '') for call in (tool_calls or []))
            schema_tokens = estimate_text_tokens(json.dumps(tools, ensure_ascii=False)) if tools else 0
            parsed = Usage(
                prompt_tokens=estimate_messages_tokens(messages) + schema_tokens,
                completion_tokens=estimate_text_tokens(output_text + extra), estimated=True)
        record(parsed, provider_id=provider_id, provider_name=provider_name, model=model,
               source=source, session_id=session_id, streamed=streamed, status=status,
               latency_ms=latency_ms, served_model=served_model)
    except Exception:  # noqa: BLE001
        _log.warning('用量解析失败', exc_info=True)


def usage_overview(days: int = DEFAULT_DAYS) -> dict:
    """Compatibility entry; new report consumers may import usage_stats directly."""
    from personai.metrics.usage_stats import usage_overview as overview
    return overview(days)


class CallTimer:
    """模型请求引擎用的小工具：记下开始时间，结束时算耗时。"""

    def __init__(self) -> None:
        self.started = time.monotonic()

    def elapsed_ms(self) -> float:
        return (time.monotonic() - self.started) * 1000

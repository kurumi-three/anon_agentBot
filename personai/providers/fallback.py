"""Default-model fallback (decision 0018): classification, rests and candidates.

No network calls here. ChatApiRuntime asks the next candidate only while the
turn has produced nothing and run no tool; this module says whether a failure
is the provider's (another one may answer) or the request's own (any provider
would refuse it), how long a failed provider rests, and in which order the
providers of a turn are tried.

Rests live in this process only. Saving model settings and restarting clear
them, and the admin page can lift one by hand.
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

import httpx

from personai.common.log import get_logger

_log = get_logger(__name__)

MAX_FALLBACKS = 3
SHORT_REST_SECONDS = 60
LONG_REST_SECONDS = 30 * 60

# A request that may already be running upstream (and billed) is never sent
# to another provider: read timeouts after the request went out, and gateway
# timeouts. 408 is the server giving up on reading the request.
_NOT_SWITCHED_STATUS = frozenset({408, 504, 524})
_SHORT_STATUS = frozenset({429})
_LONG_STATUS = frozenset({401, 402, 403, 404})

# A 400/422 is the request's own fault unless the body says the key, the
# balance or the model is the problem (relays answer these with 400 too).
_LONG_WORDS = re.compile(
    r"insufficient[_ ](?:quota|balance|credit)|credit balance|exceeded your current quota|quota[_ ]exceeded"
    r"|invalid[_ ]api[_ ]key|incorrect api key|unauthori[sz]ed|account (?:is )?(?:disabled|suspended|deactivated)"
    r"|model[_ ]not[_ ]found|model .{0,60}(?:does not exist|not found|not available|not supported|is not served)"
    r"|no available channel|无可用渠道|余额不足|额度不足|额度已用尽|积分(?:已)?不足|配额(?:已)?用尽|欠费"
    r"|令牌.{0,6}(?:无效|过期|额度)|模型.{0,20}(?:不存在|不可用|不支持|未开放|无权)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Verdict:
    switch: bool
    rest_seconds: int = 0
    category: str = ""


_KEEP = Verdict(False)


def account_problem(body: str) -> bool:
    """Whether an error body blames the key, the balance or the model.

    Read once when the HTTP error is made; only this flag is kept on it,
    never the upstream body.
    """
    return bool(_LONG_WORDS.search((body or "")[:20_000]))


def classify(exc: BaseException) -> Verdict:
    """Whether another provider may answer a request that failed with exc."""
    from personai.providers.provider_protocols import ProviderHTTPError
    from personai.providers.provider_transport import RequestCancelled, RequestDeadlineExceeded
    from personai.providers.registry import ProviderUnavailable

    if isinstance(exc, (RequestCancelled, ProviderUnavailable)):
        return _KEEP
    if isinstance(exc, ProviderHTTPError):
        status = int(getattr(exc, "status_code", 0) or 0)
        if status in _NOT_SWITCHED_STATUS:
            return _KEEP
        if status in _LONG_STATUS:
            return Verdict(True, LONG_REST_SECONDS, f"http-{status}")
        if status in _SHORT_STATUS or status >= 500:
            return Verdict(True, SHORT_REST_SECONDS, f"http-{status}")
        if status in (400, 422) and getattr(exc, "account_problem", False) is True:
            return Verdict(True, LONG_REST_SECONDS, f"http-{status}-account")
        return _KEEP
    # Connection never established: nothing reached the provider.
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)):
        return Verdict(True, SHORT_REST_SECONDS, "connect")
    # Our total deadline, a read timeout, a stream cut mid-way, content
    # filtering, an empty reply: the request may have run upstream, or the
    # next provider would most likely fail the same way.
    if isinstance(exc, (RequestDeadlineExceeded, httpx.TimeoutException)):
        return _KEEP
    return _KEEP


class RestTable:
    """In-memory rests keyed by provider id; thread-safe."""

    def __init__(self, clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._wall = wall
        self._lock = threading.Lock()
        self._rests: dict[str, tuple[float, float, str]] = {}

    def rest(self, provider_id: str, seconds: int, category: str) -> None:
        if not provider_id or seconds <= 0:
            return
        with self._lock:
            self._rests[provider_id] = (self._clock() + seconds, self._wall() + seconds, category)

    def resting(self, provider_id: str) -> bool:
        with self._lock:
            entry = self._rests.get(provider_id)
            if entry is None:
                return False
            if entry[0] <= self._clock():
                del self._rests[provider_id]
                return False
            return True

    def lift(self, provider_id: str) -> bool:
        with self._lock:
            return self._rests.pop(provider_id, None) is not None

    def clear(self) -> None:
        with self._lock:
            self._rests.clear()

    def snapshot(self) -> list[dict[str, Any]]:
        now = self._clock()
        with self._lock:
            for key in [k for k, v in self._rests.items() if v[0] <= now]:
                del self._rests[key]
            return [{"providerId": key, "category": category,
                     "secondsLeft": max(1, int(until - now + 0.999)), "until": int(wall_until)}
                    for key, (until, wall_until, category) in sorted(self._rests.items())]


_rests = RestTable()
_listener_lock = threading.Lock()
_listening = False


def rests() -> RestTable:
    """The process-wide rest table. Saving model settings clears it."""
    global _listening
    with _listener_lock:
        if not _listening:
            from personai.common import event_bus

            def changed(event: dict) -> None:
                if (event.get("payload") or {}).get("section") == "models":
                    _rests.clear()

            event_bus.subscribe(changed, event_types={"admin.settings_changed"})
            _listening = True
    return _rests


def load_settings(app_config: Optional[dict] = None) -> dict[str, Any]:
    """{"enabled": bool, "providers": [ids]} with bad entries dropped.

    0020: no switch. A non-empty list is the user's choice to fall back;
    ``enabled`` is derived from it and an old stored ``enabled`` is ignored.
    """
    if app_config is None:
        from personai.config import load_app_config
        app_config = load_app_config()
    raw = app_config.get("modelFallback") if isinstance(app_config, dict) else None
    raw = raw if isinstance(raw, dict) else {}
    ids: list[str] = []
    for item in raw.get("providers") or []:
        if isinstance(item, str) and item.strip() and item.strip() not in ids:
            ids.append(item.strip())
    ids = ids[:MAX_FALLBACKS]
    return {"enabled": bool(ids), "providers": ids}


@dataclass(frozen=True)
class Candidate:
    config: Any
    resting: bool = False


def candidates(default_config: Any, *, settings: Optional[dict] = None,
               resolve_by_id: Optional[Callable[[str], Any]] = None,
               table: Optional[RestTable] = None) -> list[Any]:
    """Configs to try this turn, in order. One item when fallback is off.

    Providers at rest go behind the ones that are not, so a turn still has a
    try when all of them rest; a list of one is never reordered.
    """
    settings = settings if settings is not None else load_settings()
    if not settings["enabled"] or not settings["providers"]:
        return [default_config]
    if resolve_by_id is None:
        from personai.providers.model_config import resolve_model_config_by_id as resolve_by_id
    from personai.providers.model_config import is_non_chat_model
    table = table or rests()
    default_id = str(getattr(default_config, "provider_id", "") or "")
    ordered = [default_config]
    seen = {default_id} if default_id else set()
    for provider_id in settings["providers"]:
        if provider_id in seen:
            continue
        seen.add(provider_id)
        try:
            config = resolve_by_id(provider_id)
        except Exception:  # noqa: BLE001
            config = None
        if config is None or is_non_chat_model(
            getattr(config, "model", ""), getattr(config, "provider_name", "")
        ):
            _log.info("备用模型 %s 不可用（已删除、停用、非对话模型或配置不完整），本轮跳过", provider_id)
            continue
        ordered.append(config)
    if len(ordered) == 1:
        return ordered
    ready = [c for c in ordered if not table.resting(str(getattr(c, "provider_id", "") or ""))]
    waiting = [c for c in ordered if c not in ready]
    return ready + waiting


def label(config: Any) -> str:
    name = str(getattr(config, "provider_name", "") or getattr(config, "provider_id", "") or "")
    model = str(getattr(config, "model", "") or "")
    return f"{name} / {model}" if name and model else (name or model or "未命名模型")

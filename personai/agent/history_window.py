"""Short-term conversation history window and profile helpers (decision 0031).

Depends only on personai.config so context_service, compaction, memory_service
and host can read history limits without pulling in agent.conversation.
"""
from __future__ import annotations

from personai import config as _app_config

DEFAULT_HISTORY_MAX_MESSAGES = 60


def history_limit(cfg: dict | None = None) -> int:
    source = cfg if isinstance(cfg, dict) else _app_config.load_app_config()
    try:
        return int(source.get("chatHistoryMaxMessages", DEFAULT_HISTORY_MAX_MESSAGES))
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_HISTORY_MAX_MESSAGES


def tail_history(messages: list[dict], *, limit: int | None = None) -> list[dict]:
    effective = history_limit() if limit is None else limit
    tail = list(messages[-effective:] if effective > 0 else messages)
    while tail and tail[0].get("role") == "assistant":
        tail.pop(0)
    return tail


def is_group_profile(profile: dict | None) -> bool:
    data = profile or {}
    return (
        data.get("channel") == "qq"
        and bool(data.get("groupId") or str(data.get("senderId") or "").startswith("group:"))
    )

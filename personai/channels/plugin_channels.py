"""Conversation channels that a plugin provides (decision 0013).

A plugin channel registers, while its plugin runs, what the core needs to
handle that channel's sessions: an execution-time refusal rule, and optionally
a narrowing answer for the owner's exceptions (0012). Stopping the plugin
withdraws the registration.

Which channel a session belongs to is read from host records only (its
stored workspace prefix and the conversation saved at creation), never from
the plugin. Whatever is missing fails closed **for that channel**: a session
of a known plugin channel whose plugin is not running gets every tool call
refused, while desktop, pet and task sessions never consult a plugin and are
unaffected.

First-party channels are listed in ``KNOWN_CHANNELS`` with the module that
provides them, so a session of such a channel is recognised even when the
plugin was never started in this process.
"""
from __future__ import annotations

import importlib
import threading
from dataclasses import dataclass
from typing import Callable, Optional

from personai.common.log import get_logger

_log = get_logger("channels.plugin_channels")

# channel -> (workspace prefix that marks its sessions, module that registers it)
KNOWN_CHANNELS: dict[str, tuple[str, str]] = {
    "qq": ("qq:", "personai.channels.qq_tools"),
}

ChannelRule = Callable[[str, object], str]


@dataclass(frozen=True)
class PluginChannel:
    """What one running plugin channel gives the core."""

    name: str
    # (session_id, spec) -> refusal text, or "" to add no refusal.
    refuse: ChannelRule
    # session_id -> whether the owner's exceptions (0012) currently apply.
    # Only consulted after the core has found the session eligible from its own
    # records; it can narrow, never widen.
    owner_full: Optional[Callable[[str], bool]] = None


_channels: dict[str, PluginChannel] = {}
_lock = threading.Lock()


def register_channel(channel: PluginChannel) -> Callable[[], None]:
    """Register a running channel; returns the function that withdraws it."""
    if channel.name not in KNOWN_CHANNELS:
        raise ValueError(f"unknown plugin channel {channel.name!r}")
    if not callable(channel.refuse):
        raise TypeError("refuse must be callable")
    with _lock:
        _channels[channel.name] = channel

    def release() -> None:
        with _lock:
            if _channels.get(channel.name) is channel:
                del _channels[channel.name]
    return release


def registered(name: str) -> Optional[PluginChannel]:
    with _lock:
        return _channels.get(name)


def _load(name: str) -> Optional[PluginChannel]:
    """The registered channel, importing its first-party module once if it was
    never loaded in this process. None when it cannot be loaded."""
    channel = registered(name)
    if channel is not None:
        return channel
    try:
        importlib.import_module(KNOWN_CHANNELS[name][1])
    except Exception:  # noqa: BLE001 - absent or broken plugin: fail closed for this channel
        _log.warning("渠道 %s 的插件不可用", name, exc_info=True)
        return None
    return registered(name)


def session_channel(session_id: str) -> str:
    """The plugin channel this session belongs to by host records, or ""."""
    sessions = importlib.import_module("personai.agent.sessions")
    session = sessions.get_session(str(session_id or "")) if session_id else None
    if not session:
        return ""
    workspace = str(session.get("workspace_id") or "")
    for name, (prefix, _module) in KNOWN_CHANNELS.items():
        if workspace.startswith(prefix):
            return name
    spec = sessions.get_harness_spec(session["id"]) or {}
    conversation = spec.get("conversation") if isinstance(spec, dict) else None
    saved = conversation.get("channel") if isinstance(conversation, dict) else ""
    return saved if saved in KNOWN_CHANNELS else ""


def refusal(session_id: str, spec: object) -> str:
    """Execution-time refusal for a plugin-channel session, or "".

    Not a plugin-channel session: "". Its plugin unavailable, its rule raising
    or returning anything but a string: refused.
    """
    name = session_channel(session_id)
    if not name:
        return ""
    channel = _load(name)
    if channel is None:
        return f"{name} 渠道的插件没有启用；这个会话的操作没有执行"
    try:
        reason = channel.refuse(session_id, spec)
    except Exception:  # noqa: BLE001
        return "渠道安全规则检查失败；操作没有执行"
    if not isinstance(reason, str):
        return "渠道安全规则返回了无效结果；操作没有执行"
    return reason


def owner_candidate(session_id: str) -> bool:
    """The core's own judgement, before any plugin is asked: a root session of
    a plugin channel whose saved conversation names that channel with no sender
    and no group, i.e. the owner's private chat as stored at creation."""
    sessions = importlib.import_module("personai.agent.sessions")
    name = session_channel(session_id)
    session = sessions.get_session(str(session_id or "")) if name else None
    if not session or str(session.get("parent_session_id") or "").strip():
        return False
    spec = sessions.get_harness_spec(session["id"]) or {}
    conversation = spec.get("conversation") if isinstance(spec, dict) else None
    return (isinstance(conversation, dict) and conversation.get("channel") == name
            and not conversation.get("senderId") and not conversation.get("groupId"))


def owner_full(session_id: str) -> bool:
    """Whether the owner's exceptions (0012) apply: the core finds the session
    eligible from its records first, then the plugin may narrow. False when the
    plugin is unavailable, gives no answer, or fails."""
    if not owner_candidate(session_id):
        return False
    channel = _load(session_channel(session_id))
    if channel is None or channel.owner_full is None:
        return False
    try:
        return channel.owner_full(session_id) is True
    except Exception:  # noqa: BLE001
        return False

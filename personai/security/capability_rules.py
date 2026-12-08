"""Which sessions may use which capability: one table (decision 0022, step 2).

A session is classified once from the host's own records (the stored session row
and its harness spec, never a model argument or a channel's own claim), and one
table answers for every capability.

Session kinds (``classify``):

- ``pet``          the pet chat (its workspace is the app itself)
- ``desktop``      a pet-space conversation in a project the owner chose
- ``manual-task``  a task the owner created in the pet space
- ``scheduler`` / ``desk`` / ``agent_api``  automated local task origins
- ``child``        a local child/sub-agent session
- ``qq-owner``     the owner's private QQ chat in the full tier (0012)
- ``qq``           any other QQ session (friends, groups, limited tier, QQ child)
- ``unknown``      no record, no spec, or anything else

Capabilities:

- ``run_command``  platform shell tool (process lifecycle + permission tiers)
- ``edit_project`` write_file / edit_file
- ``mcp_plugin``   host-installed MCP / local tool plugins
"""
from __future__ import annotations

from dataclasses import dataclass

_LOCAL_AUTOMATION = frozenset({"desktop", "manual-task", "scheduler", "desk", "agent_api", "child"})

# capability -> session kinds allowed. Anything not listed is refused.
ALLOWED: dict[str, frozenset[str]] = {
    "run_command": _LOCAL_AUTOMATION | {"pet", "qq-owner"},
    "edit_project": _LOCAL_AUTOMATION,
    "mcp_plugin": _LOCAL_AUTOMATION | {"pet", "qq-owner"},
}

# What the refusal says, by capability; {what} is filled in per kind below.
_WHAT = {
    "run_command": "执行命令",
    "edit_project": "改项目文件",
    "mcp_plugin": "调用本地插件",
}
_KIND_REASON = {
    "missing": "会话不存在",
    "child": "子会话不能{what}",
    "qq": "QQ 会话不能{what}",
    "qq-owner": "QQ 会话不能{what}",
    "pet": "桌宠聊天不能{what}；请在桌宠空间里选好项目目录再说",
    "scheduler": "定时任务不能{what}",
    "desk": "便签任务不能{what}",
    "agent_api": "通过本机接口创建的任务不能{what}",
    "task-unknown": "任务来源不明，不能{what}",
    "task-unattended": "这个任务不能接收确认",
    "channel-unknown": "这个渠道不能{what}",
    "unknown": "会话来源不明",
}


@dataclass(frozen=True)
class SessionKind:
    kind: str        # one of the kinds in the module docstring
    detail: str = ""  # a finer reason key for refusals (task-unknown, channel-unknown ...)
    approval: bool = True  # whether the session can show interactive confirmations


def _is_qq_record(session: dict, spec: object) -> bool:
    if str(session.get("workspace_id") or "").startswith("qq:"):
        return True
    conversation = spec.get("conversation") if isinstance(spec, dict) else None
    return isinstance(conversation, dict) and str(conversation.get("channel") or "") == "qq"


def classify(session_id: str) -> SessionKind:
    """The session's kind from the host's records only: the stored session row
    and its harness spec, never a model argument or a channel's own claim."""
    from personai.agent import sessions

    sid = str(session_id or "").strip()
    session = sessions.get_session(sid) if sid else None
    if not session:
        return SessionKind("unknown", "missing")
    spec = sessions.get_harness_spec(sid)
    parent_id = str(session.get("parent_session_id") or "").strip()
    if _is_qq_record(session, spec):
        # Child sessions of QQ never enter the owner full tier or local child set.
        if parent_id:
            return SessionKind("qq", "qq")
        return SessionKind("qq-owner" if _owner_full(sid) else "qq", "qq")
    if parent_id:
        parent = sessions.get_session(parent_id)
        parent_spec = sessions.get_harness_spec(parent_id) if parent else None
        if not parent or _is_qq_record(parent, parent_spec):
            return SessionKind("qq" if parent else "unknown", "qq" if parent else "unknown")
        return SessionKind("child", "child")
    if not isinstance(spec, dict):
        return SessionKind("unknown", "unknown")
    kind = str(session.get("kind") or "")
    if kind == "chat":
        conversation = spec.get("conversation")
        channel = str(conversation.get("channel") or "") if isinstance(conversation, dict) else ""
        if channel in ("pet", "desktop"):
            return SessionKind(channel, channel)
        if channel == "qq":
            return SessionKind("qq", "qq")
        return SessionKind("unknown", "channel-unknown")
    if kind == "task":
        origin = str(spec.get("taskOrigin") or "")
        attended = spec.get("approvalAvailable", True) is True
        if origin == "manual":
            return SessionKind("manual-task", "manual-task", approval=attended)
        if origin in ("scheduler", "desk", "agent_api"):
            return SessionKind(origin, origin, approval=attended)
        return SessionKind("unknown", "task-unknown")
    return SessionKind("unknown", "unknown")


def _owner_full(session_id: str) -> bool:
    """Decision 0012: the owner's private QQ chat, as a root session, in the
    full tier. The core finds the candidate from its records; the QQ plugin,
    when running, may only narrow (0013). A rule that cannot load refuses."""
    import importlib
    try:
        full = importlib.import_module("personai.channels.plugin_channels").owner_full(session_id)
    except Exception:  # noqa: BLE001
        return False
    return bool(full) and spec_confirms_owner(session_id)


def spec_confirms_owner(session_id: str) -> bool:
    """The saved conversation of a QQ session names the qq channel with no
    sender and no group: the owner's own private chat as stored at creation."""
    from personai.agent import sessions
    spec = sessions.get_harness_spec(session_id)
    conversation = spec.get("conversation") if isinstance(spec, dict) else None
    return (isinstance(conversation, dict) and conversation.get("channel") == "qq"
            and not conversation.get("senderId") and not conversation.get("groupId"))


def allowed(capability: str, session_id: str) -> tuple[bool, str]:
    """(allowed, label): the session kind when allowed, otherwise the reason."""
    what = _WHAT[capability]
    session = classify(session_id)
    if session.kind in ALLOWED[capability]:
        return True, session.kind
    if session.detail == "channel-unknown" and capability == "run_command":
        return False, _KIND_REASON["unknown"]
    reason = _KIND_REASON.get(session.detail) or _KIND_REASON["unknown"]
    return False, reason.format(what=what)

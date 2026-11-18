"""Which sessions may use which capability: one table (decision 0022, step 2).

Before this, each capability had its own source function that classified the
session again (``owner_shell_source`` for 0009, ``editing_source`` for 0019,
``command_source`` for 0021). They agreed by copy. Now a session is classified
once, from the host's own records only, and one table answers for every
capability. The old functions remain as thin wrappers so callers and their
reasons are unchanged.

Session kinds (``classify``):

- ``pet``          the pet chat (its workspace is the app itself)
- ``desktop``      a pet-space conversation in a project the owner chose
- ``manual-task``  a task the owner created in the pet space
- ``qq-owner``     the owner's private QQ chat in the full tier (0012)
- ``qq``           any other QQ session (friends, groups, limited tier)
- ``scheduler`` / ``desk`` / ``agent_api``  unattended task origins
- ``child``        a child session
- ``unknown``      no record, no spec, or anything else

Capabilities:

- ``owner_shell``      run_shell, unisolated (0009)
- ``edit_project``     write_file / edit_file (0019)
- ``confined_command`` run_command in the sandbox (0021); also needs
  workspace-write and a session that is not network-blocked
"""
from __future__ import annotations

from dataclasses import dataclass

# capability -> session kinds allowed. Anything not listed is refused.
ALLOWED: dict[str, frozenset[str]] = {
    "owner_shell": frozenset({"pet", "desktop", "manual-task", "qq-owner"}),
    "edit_project": frozenset({"desktop", "manual-task"}),
    "confined_command": frozenset({"desktop", "manual-task"}),
}

# What the refusal says, by capability; {what} is filled in per kind below.
_WHAT = {"owner_shell": "执行命令", "edit_project": "改项目文件", "confined_command": "运行沙箱命令"}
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
    approval: bool = True  # a manual task that can show confirmations


def classify(session_id: str) -> SessionKind:
    """The session's kind from the host's records only: the stored session row
    and its harness spec, never a model argument or a channel's own claim."""
    from personai.agent import sessions

    sid = str(session_id or "").strip()
    session = sessions.get_session(sid) if sid else None
    if not session:
        return SessionKind("unknown", "missing")
    if str(session.get("parent_session_id") or "").strip():
        return SessionKind("child", "child")
    if str(session.get("workspace_id") or "").startswith("qq:"):
        return SessionKind("qq-owner" if _owner_full(sid) else "qq", "qq")
    spec = sessions.get_harness_spec(sid)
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
        if origin == "manual":
            return SessionKind("manual-task", "manual-task", approval=spec.get("approvalAvailable") is True)
        if origin in ("scheduler", "desk", "agent_api"):
            return SessionKind(origin, origin)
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
        # The owner shell asks before every command: a task that cannot show
        # a confirmation may not use it (0009).
        if session.kind == "manual-task" and capability == "owner_shell" and not session.approval:
            return False, _KIND_REASON["task-unattended"]
        return True, session.kind
    if capability == "owner_shell" and session.detail == "channel-unknown":
        return False, _KIND_REASON["unknown"]
    reason = _KIND_REASON.get(session.detail) or _KIND_REASON["unknown"]
    return False, reason.format(what=what)

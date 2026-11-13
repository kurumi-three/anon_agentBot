"""The owner's QQ access tier (decision 0012), decided from host records only.

Two tiers for the owner's private QQ chat, set on the computer only
(``qq-channel.json`` ``ownerAccess``, shown as "QQ 主人权限" on the admin page):

- ``read-only`` (default; shown as "受限"): decision 0010's allowlist;
- ``full``: the desktop pet's tool table, confirmations answered in QQ.

"Owner private chat" is judged from what the host stored, never from a model
argument: the session's workspace is ``qq:<bot>:<owner>`` for the configured
bot and owner, the saved conversation has no ``senderId`` and no group, and
the session is a root session. Friends, groups and child sessions are never
in the full tier, whatever the setting says.
"""
from __future__ import annotations

import importlib


def _sessions():
    # By name: a static import would tie channels to the agent package and
    # grow the import cycle (tools/check.py ceiling).
    return importlib.import_module("personai.agent.sessions")

FULL = "full"
READ_ONLY = "read-only"
TIERS = (READ_ONLY, FULL)


def owner_access() -> str:
    """The configured tier; anything but an explicit "full" is read-only."""
    from personai.channels.qq_channel import load_qq_settings
    try:
        settings = load_qq_settings(with_token=False)
    except Exception:  # noqa: BLE001 - unreadable settings never grant access
        return READ_ONLY
    return FULL if settings.owner_access == FULL else READ_ONLY


def owner_workspace() -> str:
    """``qq:<bot>:<owner>`` for the configured accounts, or "" when unset."""
    from personai.channels.qq_channel import load_qq_settings, qq_id
    try:
        settings = load_qq_settings(with_token=False)
    except Exception:  # noqa: BLE001
        return ""
    bot, owner = qq_id(settings.bot_id), qq_id(settings.owner_id)
    return f"qq:{bot}:{owner}" if bot and owner and bot != owner else ""


def is_owner_private_session(session_id: str) -> bool:
    """The owner's own private QQ chat, as a root session, by host records."""
    sessions = _sessions()

    workspace = owner_workspace()
    session = sessions.get_session(str(session_id or "")) if session_id and workspace else None
    if not session or str(session.get("workspace_id") or "") != workspace:
        return False
    if str(session.get("parent_session_id") or "").strip():
        return False
    spec = sessions.get_harness_spec(session["id"]) or {}
    conversation = spec.get("conversation") if isinstance(spec, dict) else None
    if not isinstance(conversation, dict) or conversation.get("channel") != "qq":
        return False
    return not conversation.get("senderId") and not conversation.get("groupId")


def full_owner_session(session_id: str) -> bool:
    """The owner's private QQ chat while the tier is full."""
    return owner_access() == FULL and is_owner_private_session(session_id)


def revoke_owner_full_access(bot_id: str, owner_id: str, *, host=None, store=None) -> dict:
    """Withdraw what the full tier handed out (decision 0012, section 3).

    Called when the tier leaves ``full`` or the owner/bot account changes, for
    the previous accounts. In order: QQ approval messages stop being
    answerable; every session of the owner's private chat that is still
    running is cancelled, which expires its pending confirmations, rejects
    approved-but-unstarted calls and ends a running command's process tree;
    the binding is cleared so the next message starts a new session. An
    approval that was not consumed yet is also refused at execution, because
    the source and tier are rechecked there. History is kept.
    """
    sessions = _sessions()
    from personai.channels.qq_channel import QQStore, qq_id

    bot, owner = qq_id(bot_id), qq_id(owner_id)
    if not bot or not owner:
        return {"cancelled": 0, "approvals": 0}
    store = store or QQStore()
    approvals = store.expire_approvals(bot, owner, "revoked")
    workspace = f"qq:{bot}:{owner}"
    if host is None:
        host = importlib.import_module("personai.agent.host").get_agent_host()
    cancelled = 0
    for status in ("running", "pausing", "paused"):
        for session in sessions.list_sessions(status=status, kind="chat", limit=500):
            if str(session.get("workspace_id") or "") != workspace:
                continue
            result = host.cancel_session(str(session["id"]))
            cancelled += 1 if result.get("ok") else 0
    with store.connect() as conn:
        conn.execute("DELETE FROM bindings WHERE bot=? AND peer=?", (bot, owner))
    return {"cancelled": cancelled, "approvals": approvals}

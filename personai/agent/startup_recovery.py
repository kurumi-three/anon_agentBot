"""Startup recovery: settle durable sessions whose runtime died with the previous process.

A process-local runtime cannot be rebuilt from SQLite, so a session that the store
still calls active, but that has no live binding in this Host, is settled once:
its active turns become interrupted, the session gets a terminal status, running
tool evidence is closed, queued control commands fail, and (for the interrupted
status) a lifecycle note explains what happened. History is never deleted.

Runs before the app accepts new work, while it holds the data-directory lock.
"""
from __future__ import annotations

from typing import Any, Callable

from personai.agent import sessions as agent_sessions
from personai.common import event_bus

STALE_STATUSES = {"failed", "cancelled", "interrupted"}
# Runtimes that only live inside this process. Anything else may be an external
# execution that outlived us, so its whole session tree is left alone.
LOCAL_RUNTIME_KINDS = {"", "chat_api", "coding_cli"}
INTERRUPTED_NOTICE = "启动恢复：上次应用运行未完成收尾，本地执行连接已不可恢复。会话标记为已中断，原讨论记录和工具回执已保留。启动后将核对工作台任务的接续条件。"


def recover_stale_sessions(
    store: Any,
    *,
    is_live: Callable[[str], bool],
    stale_session_status: str = "failed",
    local_only: bool = False,
) -> dict:
    """Settle active sessions without a live runtime; return what was settled and skipped.

    is_live(session_id) reports a binding in the current Host. A live session, or
    any session under the same root as a live one (or, with local_only, as one on
    an external runtime), is skipped so a running tree is never half-settled.
    Retired coding_cli runs were local too, so stale historical ones are settled.
    """
    terminal_status = str(stale_session_status or "failed").strip()
    if terminal_status not in STALE_STATUSES:
        raise ValueError("stale_session_status must be failed, cancelled or interrupted")
    recovered: list[dict] = []
    skipped: list[str] = []
    active_sessions: dict[str, dict] = {}
    for session in store.list_recovery_candidates():
        active_sessions[str(session.get("id") or "")] = session
    protected_roots = {
        str(item.get("root_session_id") or item.get("id") or "")
        for item in active_sessions.values()
        if is_live(str(item.get("id") or "")) or (
            local_only and str(item.get("runtime_kind") or "") not in LOCAL_RUNTIME_KINDS
        )
    }
    for session in active_sessions.values():
        session_id = str(session.get("id") or "")
        if not session_id:
            continue
        root_id = str(session.get("root_session_id") or session_id)
        if is_live(session_id) or root_id in protected_roots:
            skipped.append(session_id)
            continue
        turns = store.list_active_turns(session_id)
        turn_ids = [str(turn.get("id") or "") for turn in turns if str(turn.get("id") or "")]
        if store is agent_sessions and local_only and terminal_status == 'interrupted' and turn_ids:
            from personai.agent.startup_continuation import enqueue
            enqueue(session, turn_ids[-1])
        if store is agent_sessions:
            from personai.agent import tool_evidence
            tool_evidence.settle(session_id, reason="runtime_lost")
        for turn_id in turn_ids:
            if store is agent_sessions:
                store.finish_turn(turn_id, "interrupted", reason="runtime_lost")
            else:
                store.finish_turn(turn_id, "interrupted")
        store.finish_session(session_id, terminal_status)
        if terminal_status == "interrupted":
            store.append_message(
                session_id, role="system", kind="lifecycle",
                content=INTERRUPTED_NOTICE, status="interrupted",
            )
        fail_commands = getattr(store, "fail_active_session_commands", None)
        if callable(fail_commands):
            fail_commands(session_id, status="failed", error="runtime_controller_lost")
        recovered.append({"sessionId": session_id, "turnIds": turn_ids, "status": terminal_status})
    event_bus.publish(
        "agent.host.recovered",
        {"recovered": recovered, "skippedSessionIds": skipped},
        source="agent_host",
    )
    return {"recovered": recovered, "skippedSessionIds": skipped}

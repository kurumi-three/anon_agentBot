"""Headless query service for persisted multi-agent sessions."""
from __future__ import annotations

from typing import Callable, Optional

from . import agent_sessions, event_bus
from .agent_host import get_agent_host
from .agent_runtime import (
    AgentTargetDisabled,
    AgentTargetNotFound,
    RuntimeAdapterNotFound,
    RuntimeBusyError,
    RuntimeLaunchError,
)

SessionEventCallback = Callable[[dict], None]
SessionCancelCallback = Callable[[], None]

_SESSION_EVENT_TYPES = {
    "agent.session.created",
    "agent.session.cancel_requested",
    "agent.session.control_dispatched",
    "agent.session.control_ready",
    "agent.session.finished",
    "agent.session.status_changed",
    "agent.turn.started",
    "agent.turn.finished",
    "agent.turn.cancel_requested",
    "agent.message.created",
    "agent.runtime.started",
    "agent.runtime.delta",
    "agent.runtime.interaction",
    "agent.runtime.error",
    "agent.runtime.finished",
    "agent.interaction.responded",
    "agent.handoff.created",
    "agent.handoff.updated",
    "agent.resource.shared",
    "agent.command.created",
    "agent.command.updated",
    "discussion.instruction.requested",
    "discussion.instruction.applied",
    "discussion.pause.requested",
    "discussion.paused",
    "discussion.resume.requested",
    "discussion.resumed",
    "discussion.agent.retry_requested",
    "discussion.agent.retrying",
    "discussion.reconverge.requested",
    "discussion.reconverging",
}

def _limit(value: int, *, maximum: int = 500) -> int:
    return max(1, min(int(value), maximum))


def _session_id_from_event(event: dict) -> str:
    payload = event.get("payload")
    if not isinstance(payload, dict):
        return ""
    direct = str(payload.get("sessionId") or "").strip()
    if direct:
        return direct
    session = payload.get("session")
    if isinstance(session, dict):
        return str(session.get("id") or "").strip()
    return ""


def _is_session_or_descendant(session_id: str, ancestor_id: str) -> bool:
    current_id = str(session_id or "").strip()
    wanted_id = str(ancestor_id or "").strip()
    visited: set[str] = set()
    while current_id and current_id not in visited:
        if current_id == wanted_id:
            return True
        visited.add(current_id)
        session = agent_sessions.get_session(current_id)
        if session is None:
            return False
        current_id = str(session.get("parent_session_id") or "").strip()
    return False


def _card(session: dict) -> dict:
    session_id = str(session.get("id") or "")
    participants = agent_sessions.list_participants(session_id)
    stats = agent_sessions.message_stats(session_id)
    children = agent_sessions.list_child_sessions(session_id)
    root_session_id = (
        str(session.get("root_session_id") or "").strip()
        or session_id
    )
    related_sessions = agent_sessions.list_related_sessions(root_session_id)
    agent_runs = [
        item
        for item in related_sessions
        if str(item.get("id") or "") != root_session_id
    ]
    handoffs = agent_sessions.list_handoffs(
        root_session_id=root_session_id,
        limit=500,
    )
    resources = agent_sessions.list_shared_resources(
        root_session_id=root_session_id,
        limit=500,
    )
    command_stats = agent_sessions.session_command_stats(session_id)
    pending_interactions = get_agent_host().list_pending_interactions(
        root_session_id=root_session_id,
    )
    return {
        **session,
        "participants": participants,
        "participantCount": len(participants),
        "childCount": len(children),
        "activeChildCount": sum(
            str(item.get("status") or "") == "running"
            for item in children
        ),
        "handoffCount": len(handoffs),
        "activeHandoffCount": sum(
            str(item.get("status") or "") == "running"
            for item in handoffs
        ),
        "resourceCount": len(resources),
        "commandCount": command_stats["total"],
        "pendingCommandCount": (
            command_stats["pending"] + command_stats["processing"]
        ),
        "pendingInteractionCount": len(pending_interactions),
        "agentRunCount": len(agent_runs),
        "activeAgentCount": sum(
            str(item.get("status") or "") == "running"
            for item in agent_runs
        ),
        "cancellable": get_agent_host().has_runtime(session_id),
        "controllable": get_agent_host().can_control_session(session_id),
        **stats,
    }


def register_session_controller(
    session_id: str,
    cancel: SessionCancelCallback,
) -> Callable[[], None]:
    """Compatibility adapter; new runtimes register directly with AgentHost."""
    return get_agent_host().register_runtime(session_id, cancel=cancel)


def unregister_session_controller(
    session_id: str,
    *,
    cancel: Optional[SessionCancelCallback] = None,
) -> None:
    get_agent_host().unregister_runtime(session_id, cancel=cancel)


def cancel_session(session_id: str) -> dict:
    return get_agent_host().cancel_session(session_id)


def respond_session_interaction(
    session_id: str,
    interaction_id: str,
    decision: str,
    *,
    content: str = "",
    client_submit_id: str,
) -> dict:
    return get_agent_host().respond_to_interaction(
        session_id,
        interaction_id,
        decision,
        content=content,
        client_submit_id=client_submit_id,
    )


def send_session_input(
    session_id: str,
    content: str,
    *,
    client_submit_id: str,
) -> dict:
    """Start the next Turn of one durable single-Agent Session.

    Running multi-Agent roots intentionally remain unsupported: writing a
    prompt to SQLite would not mean that their coordinator consumed it.
    """
    normalized_id = str(session_id or "").strip()
    prompt = str(content or "").strip()
    submit_id = str(client_submit_id or "").strip()
    host = get_agent_host()
    session = host.get_session(normalized_id)
    if session is None:
        return {"ok": False, "reason": "session_not_found", "sessionId": normalized_id}
    if not str(session.get("agent_target_id") or "").strip():
        return {
            "ok": False,
            "reason": "unsupported_session_type",
            "sessionId": normalized_id,
        }
    if not prompt:
        return {"ok": False, "reason": "input_empty", "sessionId": normalized_id}
    if not submit_id:
        return {
            "ok": False,
            "reason": "client_submit_id_required",
            "sessionId": normalized_id,
        }
    try:
        execution = host.send_input(
            normalized_id,
            prompt,
            client_submit_id=submit_id,
        )
    except RuntimeBusyError:
        reason = "session_busy"
    except AgentTargetNotFound:
        reason = "target_not_found"
    except AgentTargetDisabled:
        reason = "target_disabled"
    except RuntimeAdapterNotFound:
        reason = "runtime_unavailable"
    except RuntimeLaunchError:
        reason = "runtime_launch_failed"
    except ValueError:
        reason = "invalid_request"
    except Exception:  # noqa: BLE001
        reason = "internal_error"
    else:
        return {
            "ok": True,
            "reason": "accepted",
            "sessionId": normalized_id,
            "execution": execution,
        }
    return {"ok": False, "reason": reason, "sessionId": normalized_id}


def list_session_cards(
    *,
    status: Optional[str] = None,
    kind: Optional[str] = None,
    include_children: bool = False,
    limit: int = 50,
) -> list[dict]:
    """Return recent sessions enriched for desktop or mobile list views."""
    sessions = agent_sessions.list_sessions(
        status=(status or "").strip() or None,
        kind=(kind or "").strip() or None,
        root_only=not bool(include_children),
        limit=_limit(limit),
    )
    return [_card(session) for session in sessions]


def search_sessions(
    query: str,
    *,
    limit: int = 30,
    include_archived: bool = False,
) -> list[dict]:
    """搜会话（标题优先、必要时翻正文），返回与列表同构的卡片。"""
    sessions = agent_sessions.search_sessions(
        str(query or ""),
        limit=_limit(limit),
        include_archived=include_archived,
    )
    cards: list[dict] = []
    for session in sessions:
        card = _card(session)
        card["matchedIn"] = str(session.get("matchedIn") or "title")
        cards.append(card)
    return cards


def archive_session(session_id: str) -> Optional[dict]:
    session = agent_sessions.set_session_archived(session_id, True)
    return _card(session) if session else None


def restore_session(session_id: str) -> Optional[dict]:
    session = agent_sessions.set_session_archived(session_id, False)
    return _card(session) if session else None


def list_archived(*, limit: int = 50) -> list[dict]:
    return [
        _card(session)
        for session in agent_sessions.list_archived_sessions(limit=_limit(limit))
    ]


def delete_session(session_id: str) -> bool:
    """永久删除，不可恢复。调用方须先确认。"""
    return agent_sessions.delete_session(session_id)


def get_session_detail(
    session_id: str,
    *,
    after_version: int = 0,
    message_limit: int = 100,
    turn_limit: int = 100,
) -> Optional[dict]:
    """Return metadata, participants, turns, and one forward message page."""
    session = agent_sessions.get_session(session_id)
    if session is None:
        return None
    safe_after = max(0, int(after_version))
    participants = agent_sessions.list_participants(session_id)
    turns = agent_sessions.list_turns(session_id, limit=_limit(turn_limit))
    children = agent_sessions.list_child_sessions(session_id)
    root_session_id = (
        str(session.get("root_session_id") or "").strip()
        or str(session.get("id") or "")
    )
    related_sessions = [
        item
        for item in agent_sessions.list_related_sessions(root_session_id)
        if str(item.get("id") or "") != str(session.get("id") or "")
    ]
    handoffs = agent_sessions.list_handoffs(
        root_session_id=root_session_id,
        limit=500,
    )
    resources = agent_sessions.list_shared_resources(
        root_session_id=root_session_id,
        limit=500,
    )
    commands = agent_sessions.list_session_commands(session_id, limit=500)
    pending_interactions = get_agent_host().list_pending_interactions(
        root_session_id=root_session_id,
    )
    messages = agent_sessions.list_messages(
        session_id,
        after_version=safe_after,
        limit=_limit(message_limit),
    )
    stats = agent_sessions.message_stats(session_id)
    next_version = messages[-1]["version"] if messages else safe_after
    return {
        "session": session,
        "cancellable": get_agent_host().has_runtime(session_id),
        "controllable": get_agent_host().can_control_session(session_id),
        "participants": participants,
        "turns": turns,
        "children": children,
        "relatedSessions": related_sessions,
        "handoffs": handoffs,
        "resources": resources,
        "commands": commands,
        "pendingInteractions": pending_interactions,
        "messages": messages,
        "paging": {
            "afterVersion": safe_after,
            "nextVersion": next_version,
            "latestVersion": stats["latestVersion"],
            "hasMore": next_version < stats["latestVersion"],
        },
        "counts": {
            "participants": len(participants),
            "turns": len(turns),
            "messages": stats["messageCount"],
            "children": len(children),
            "relatedSessions": len(related_sessions),
            "handoffs": len(handoffs),
            "resources": len(resources),
            "commands": len(commands),
            "pendingInteractions": len(pending_interactions),
        },
    }


def get_session_updates(
    session_id: str,
    *,
    after_version: int = 0,
    limit: int = 100,
) -> Optional[dict]:
    """Return a lightweight incremental response for polling or WebSocket sync."""
    session = agent_sessions.get_session(session_id)
    if session is None:
        return None
    safe_after = max(0, int(after_version))
    messages = agent_sessions.list_messages(
        session_id,
        after_version=safe_after,
        limit=_limit(limit),
    )
    stats = agent_sessions.message_stats(session_id)
    next_version = messages[-1]["version"] if messages else safe_after
    return {
        "sessionId": session_id,
        "status": session.get("status"),
        "updatedAt": session.get("updated_at"),
        "messages": messages,
        "nextVersion": next_version,
        "latestVersion": stats["latestVersion"],
        "hasMore": next_version < stats["latestVersion"],
    }


def session_snapshot(*, recent_limit: int = 20) -> dict:
    """Return exact aggregate counts plus recent enriched sessions."""
    return {
        "counts": agent_sessions.session_counts(root_only=True),
        "sessions": list_session_cards(limit=_limit(recent_limit)),
    }


def subscribe_session_events(
    callback: SessionEventCallback,
    *,
    session_id: Optional[str] = None,
    include_descendants: bool = True,
) -> Callable[[], None]:
    """Subscribe to structured agent events, optionally for one session only."""
    wanted_session_id = str(session_id or "").strip()

    def on_event(event: dict) -> None:
        if wanted_session_id:
            event_session_id = _session_id_from_event(event)
            payload = event.get("payload")
            payload = payload if isinstance(payload, dict) else {}
            direct_relation = wanted_session_id in {
                str(payload.get("parentSessionId") or "").strip(),
                str(payload.get("rootSessionId") or "").strip(),
            }
            if (
                event_session_id != wanted_session_id
                and not (include_descendants and direct_relation)
                and not (
                    include_descendants
                    and _is_session_or_descendant(
                        event_session_id,
                        wanted_session_id,
                    )
                )
            ):
                return
        callback(event)

    return event_bus.subscribe(on_event, event_types=set(_SESSION_EVENT_TYPES))

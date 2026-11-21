"""Headless query service for persisted multi-agent sessions."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence

from personai.agent import file_permissions, evaluation as agent_evaluation, sessions as agent_sessions
from personai.common import event_bus
from personai.agent.host import get_agent_host
from personai.agent.runtime import (
    AgentTargetDisabled,
    AgentTargetNotFound,
    RuntimeAdapterNotFound,
    RuntimeBusyError,
    RuntimeLaunchError,
)

SessionEventCallback = Callable[[dict], None]
SessionCancelCallback = Callable[[], None]

_ACTIVE_STATUSES = {"running", "pausing", "paused"}
_TERMINAL_STATUSES = {"completed", "failed", "cancelled", "interrupted"}
_COMMAND_ALIASES = {
    "append_requirement": "append_instruction",
    "continue": "input",
    "continue_session": "input",
    "cancel_session": "cancel",
    "retry": "retry_agent",
}

_SESSION_EVENT_TYPES = {
    "agent.session.created",
    "agent.session.policy_changed",
    "agent.session.deleted",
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
    "agent.evaluation.started",
    "agent.evaluation.updated",
    "agent.command.created",
    "agent.command.updated",
    "agent.tool.updated",
    "agent.artifact.updated",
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
    error_message = (
        agent_sessions.latest_error_message(session_id)
        if session.get("status") in {"failed", "interrupted"} else None
    )
    latest_error = str((error_message or {}).get("content") or "")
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
    evaluation = agent_evaluation.project(
        agent_evaluation.get(session_id),
        session=session,
        latest_version=stats["latestVersion"],
    )
    pending_interactions = get_agent_host().list_pending_interactions(
        root_session_id=root_session_id,
    )
    spec = agent_sessions.get_harness_spec(session_id)
    conversation = spec.get("conversation") if isinstance(spec, dict) else None
    return {
        **session,
        # The saved chat channel ("desktop", "pet", "qq", ...): the pet space
        # lists outside channels in their own group, apart from project work.
        "channel": str(conversation.get("channel") or "") if isinstance(conversation, dict) else "",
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
        "latestTurnId": str((agent_sessions.latest_turn(session_id) or {}).get("id") or ""),
        "error": latest_error,
        "errorReason": _error_reason(latest_error),
        "cancellable": get_agent_host().has_runtime(session_id),
        "controllable": get_agent_host().can_control_session(session_id),
        "evaluation": evaluation,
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
    attachments: Optional[list] = None,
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
    if not prompt and not attachments:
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
            # 只有真的带图才多传一个参数：普通文字输入保持原有调用形状。
            **({"attachments": attachments} if attachments else {}),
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


def retry_session_turn(session_id: str, *, turn_id: str = "", client_submit_id: str) -> dict:
    normalized = str(session_id or "").strip()
    host = get_agent_host()
    session = host.get_session(normalized)
    if session is None:
        return {"ok": False, "reason": "session_not_found", "sessionId": normalized}
    if session.get("kind") not in {"agent", "task", "chat"} or not session.get("agent_target_id"):
        return {"ok": False, "reason": "unsupported_session_type", "sessionId": normalized}
    if not str(client_submit_id or "").strip():
        return {"ok": False, "reason": "client_submit_id_required", "sessionId": normalized}
    try:
        execution = host.retry_turn(normalized, turn_id=turn_id, client_submit_id=client_submit_id)
        return {"ok": True, "reason": "retry_started", "sessionId": normalized, "execution": execution}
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
    except ValueError as exc:
        reason = str(exc) if str(exc) in {"retry_turn_changed", "retry_not_needed"} else "invalid_request"
    except Exception:
        reason = "internal_error"
    return {"ok": False, "reason": reason, "sessionId": normalized}


@agent_sessions.read_snapshot()
def list_session_cards(
    *,
    status: Optional[str] = None,
    kind: Optional[str] = None,
    include_children: bool = False,
    limit: int = 50,
    exclude_conversation_channel: str = '',
    conversation_channel: str = '',
) -> list[dict]:
    """Return recent sessions enriched for desktop or mobile list views."""
    sessions = agent_sessions.list_sessions(
        status=(status or "").strip() or None,
        kind=(kind or "").strip() or None,
        root_only=not bool(include_children),
        limit=_limit(limit),
        exclude_conversation_channel=exclude_conversation_channel,
        conversation_channel=conversation_channel,
    )
    return [_card(session) for session in sessions]


def search_sessions(
    query: str,
    *,
    limit: int = 30,
    include_archived: bool = False,
    exclude_conversation_channel: str = '',
) -> list[dict]:
    """Search durable session cards without leaking excluded channel records."""
    sessions = agent_sessions.search_sessions(
        str(query or ""),
        limit=_limit(limit),
        include_archived=include_archived,
        exclude_conversation_channel=exclude_conversation_channel,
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
    target = str(session_id or "").strip()
    if not target:
        return False
    session = agent_sessions.get_session(target)
    if session is None:
        return False
    root_id = str(session.get("root_session_id") or target)
    related = agent_sessions.list_related_sessions(root_id, limit=500)
    host = get_agent_host()
    if host.has_runtime(target) or any(host.has_runtime(str(item.get("id") or "")) for item in related):
        raise RuntimeBusyError("会话仍在运行，请先停止后再删除。")
    # 删除档案柜中的根记录时连同其讨论子会话一起删除；否则底层为避免
    # 悬空引用会把子会话摘成新的根记录，下一次刷新又会重新出现在档案柜。
    ids = [str(item.get("id") or "").strip() for item in related]
    if target == root_id:
        for child_id in reversed([item for item in ids if item and item != target]):
            agent_sessions.delete_session(child_id)
        removed = agent_sessions.delete_session(target)
    else:
        removed = agent_sessions.delete_session(target)
    if removed:
        event_bus.publish("agent.session.deleted", {"sessionId": target})
    return removed


@agent_sessions.read_snapshot()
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
    evaluation_history = [
        agent_evaluation.project(
            item, session=session, latest_version=stats["latestVersion"],
        )
        for item in agent_evaluation.list_history(session_id)
    ]
    from personai.agent import tool_evidence
    evidence_page = tool_evidence.page(session_id)
    try:
        file_policy, file_policy_error = file_permissions.get(session_id), ''
    except (ValueError, OSError) as exc:
        file_policy, file_policy_error = None, str(exc)
    return {
        "session": session,
        "filePolicy": file_policy,
        "filePolicyError": file_policy_error,
        "cancellable": get_agent_host().has_runtime(session_id),
        "harnessSpec": agent_sessions.get_harness_spec(session_id),
        "controllable": get_agent_host().can_control_session(session_id),
        "evaluation": evaluation_history[0] if evaluation_history else None,
        "evaluationHistory": evaluation_history,
        "toolExecutions": evidence_page,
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


@agent_sessions.read_snapshot()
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


def get_session_evaluation(session_id: str) -> Optional[dict]:
    """Return the newest acceptance record, flagged stale if output moved on."""
    return agent_evaluation.resolve(session_id)


def list_session_evaluations(session_id: str) -> list[dict]:
    """Return every acceptance record of a session, newest first."""
    return agent_evaluation.resolve_history(session_id)


def _latest_deliverable(session_id: str, latest_version: int) -> str:
    """The text a reviewer judges: the final summary, else the last reply."""
    if latest_version <= 0:
        return ""
    window = agent_sessions.list_messages(
        session_id, after_version=max(0, latest_version - 50), limit=50,
    )
    for message in reversed(window):
        if str(message.get("kind") or "") == "summary":
            return str(message.get("content") or "").strip()
    for message in reversed(window):
        if (
            str(message.get("role") or "") == "assistant"
            and str(message.get("kind") or "") not in {"error", "lifecycle"}
            and str(message.get("content") or "").strip()
        ):
            return str(message.get("content") or "").strip()
    return ""


def _clip(text: str, limit: int) -> str:
    value = str(text or "").strip()
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 1)].rstrip() + "…"


_VERDICT_LABELS = {
    "accepted": "通过",
    "rejected": "未通过",
    "blocked": "受阻",
    "evaluating": "验收中",
}


@agent_sessions.read_snapshot()
def build_rework_request(session_id: str, *, note: str = "") -> dict:
    """Compose a new delegation that carries the old ask, result and verdict.

    Nothing is created here: the caller decides whether to make the task and
    the user decides whether to start it. The source session is untouched.
    """
    normalized = str(session_id or "").strip()
    session = agent_sessions.get_session(normalized)
    if session is None:
        return {"ok": False, "reason": "session_not_found", "sessionId": normalized}
    if str(session.get("status") or "") in _ACTIVE_STATUSES:
        return {"ok": False, "reason": "session_active", "sessionId": normalized}
    spec = agent_sessions.get_harness_spec(normalized) or {}
    objective = str(
        spec.get("objective") or session.get("topic") or session.get("title") or ""
    ).strip()
    base_title = str(session.get("title") or spec.get("title") or objective[:40]).strip()
    for prefix in ("返工：", "重试："):
        if base_title.startswith(prefix):
            base_title = base_title[len(prefix):].strip()
    stats = agent_sessions.message_stats(normalized)
    deliverable = _latest_deliverable(normalized, int(stats["latestVersion"]))
    evaluation = agent_evaluation.project(
        agent_evaluation.get(normalized),
        session=session,
        latest_version=stats["latestVersion"],
    )
    parts = [f"【原要求】\n{objective or '（未记录）'}"]
    from personai.agent.contract import normalize_contract, contract_prompt
    contract = normalize_contract(spec.get("taskContract"))
    if contract:
        parts.append(contract_prompt(contract))
    if deliverable:
        parts.append(f"【上次交付结果】\n{_clip(deliverable, 1200)}")
    verdict = str((evaluation or {}).get("status") or "")
    if evaluation is not None and verdict in _VERDICT_LABELS:
        lines = [f"结论：{_VERDICT_LABELS[verdict]}"]
        summary = str(evaluation.get("summary") or "").strip()
        if summary:
            lines.append(summary)
        labels = {
            str(item.get("id") or ""): str(item.get("label") or "")
            for item in evaluation.get("criteria") or []
        }
        for result in evaluation.get("results") or []:
            if not isinstance(result, dict):
                continue
            label = str(result.get("label") or labels.get(str(result.get("id") or "")) or "").strip()
            note_text = str(result.get("note") or "").strip()
            if label and result.get('passed') is False:
                lines.append(f"未满足：{label}" + (f"（{note_text}）" if note_text else ""))
            for evidence in result.get('evidence') or []:
                lines.append('条件「' + label + '」关联成果（历史证据，不代表当前内容）：' + str(evidence.get('path') or '')
                    + '；工具记录 ' + str(evidence.get('execution_id') or '')
                    + '；SHA-256 ' + str(evidence.get('sha256') or '')
                    + '；上次核实 ' + str((evidence.get('verification') or {}).get('status') or '未核实'))
        parts.append("【验收意见】\n" + "\n".join(lines))
    extra = str(note or "").strip()
    if extra:
        parts.append(f"【补充要求】\n{extra}")
    parts.append("【本次要求】\n请针对验收意见逐条修正后重新交付，并说明每条意见的处理方式；已经通过的部分保持不变。")
    return {
        "ok": True,
        "reason": "rework_ready",
        "planFirst": bool(spec.get('approvedPlan')),
        "taskContract": contract,
        "sessionId": normalized,
        "title": f"返工：{base_title or '未命名委托'}",
        "desc": "\n\n".join(parts),
        "memberIds": [
            str(item.get("id") or "").strip()
            for item in agent_sessions.list_participants(normalized)
            if str(item.get("id") or "").strip()
        ],
        "evaluationStatus": verdict,
    }


def begin_session_evaluation(
    session_id: str,
    *,
    criteria: Optional[Iterable[Any]] = None,
    evaluator_id: str = "",
) -> dict:
    """Create an evaluating record without changing execution status."""
    return agent_evaluation.begin(
        session_id, criteria=criteria, evaluator_id=evaluator_id,
    )


def update_session_evaluation(
    session_id: str,
    *,
    status: str,
    results: Optional[Iterable[Any]] = None,
    summary: str = "",
    evaluator_id: Optional[str] = None,
) -> dict:
    """Persist an evaluator decision separately from the runtime result."""
    return agent_evaluation.update(
        session_id,
        status=status,
        results=results,
        summary=summary,
        evaluator_id=evaluator_id,
    )

@agent_sessions.read_snapshot()
def session_snapshot(*, recent_limit: int = 20, exclude_conversation_channel: str = '') -> dict:
    """Return exact aggregate counts plus recent enriched sessions."""
    return {
        "counts": agent_sessions.session_counts(
            root_only=True, exclude_conversation_channel=exclude_conversation_channel,
        ),
        "sessions": list_session_cards(
            limit=_limit(recent_limit), exclude_conversation_channel=exclude_conversation_channel,
        ),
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

def _error_reason(error: object) -> str | None:
    text = str(error or "").strip().lower()
    if not text:
        return None
    if "tool_round_limit:" in text or "tool_context_limit:" in text:
        return "tool_budget"
    if "question_timeout:" in text:
        return "question_timeout"
    if "工具指令写进了正文" in text or "工具调用兼容性" in text:
        return "tool_protocol"
    text = re.sub(r"https?://\S+", "", text)
    if any(token in text for token in (
        "timeout", "timed out", "connection refused", "connection reset",
        "connecterror", "network", "dns", "超时", "连接失败", "网络",
    )):
        return "network_error"
    if re.search(r"\b(?:http(?: status)?|status(?: code)?|client error|server error)\s*[:=]?\s*['\"]?[45]\d{2}\b", text) or any(
        token in text for token in (
            "invalid api key", "unauthorized", "rate limit", "model not found",
            "provider", "api 调用失败", "模型请求失败", "没有可用的模型",
        )
    ):
        return "provider_error"
    if any(token in text for token in (
        "runtime failed", "runtime unavailable", "process exited", "process failed",
        "agent failed", "运行环境", "进程退出", "进程异常",
    )):
        return "agent_error"
    return "execution_error"

def _workspace_attention_reasons(card: Mapping[str, Any]) -> list[str]:
    """Return machine-readable reasons why a room card needs attention."""
    status = str(card.get("status") or "")
    reasons: list[str] = []
    if status == "failed":
        reasons.append("failed")
        classified = _error_reason(card.get("error"))
        if classified:
            reasons.append(classified)
    if int(card.get("pendingInteractionCount") or 0) > 0:
        reasons.append("pending_interaction")
    if status in _ACTIVE_STATUSES and card.get("cancellable") is False:
        reasons.append("runtime_lost")
    if (
        status in _ACTIVE_STATUSES
        and str(card.get("kind") or "") in {"discussion", "delegation"}
        and card.get("controllable") is False
    ):
        reasons.append("control_unavailable")
    return reasons


def acceptance_state(card: Mapping[str, Any]) -> str:
    """Display projection of acceptance, independent of execution status.

    ``pending``: execution completed, nobody has judged the current output.
    ``stale``: the newest verdict judged an older output of this session.
    Otherwise the record's own status, or "" when acceptance does not apply.
    """
    if str(card.get("status") or "") != "completed" or card.get("kind") == "chat":
        return ""
    evaluation = card.get("evaluation")
    if not isinstance(evaluation, Mapping):
        return "pending"
    if evaluation.get("stale"):
        return "stale"
    return str(evaluation.get("status") or "pending")


def _workspace_fact(card: Mapping[str, Any]) -> dict[str, Any]:
    session_id = str(card.get("id") or "")
    status = str(card.get("status") or "")
    reasons = _workspace_attention_reasons(card)
    active = status in _ACTIVE_STATUSES
    terminal = status in _TERMINAL_STATUSES
    location = "discussion_table" if active else "archive"
    return {
        "sessionId": session_id,
        "status": status,
        "acceptance": acceptance_state(card),
        "active": active,
        "terminal": terminal,
        "needsAttention": bool(reasons),
        "attentionReasons": reasons,
        "location": location,
        "messageVersion": int(card.get("latestVersion") or 0),
        "updatedAt": card.get("updated_at"),
    }


def _workspace_artifact(
    card: Mapping[str, Any],
    *,
    location: str,
) -> dict[str, Any]:
    session_id = str(card.get("id") or "")
    latest_version = int(card.get("latestVersion") or 0)
    preview = ""
    if latest_version:
        latest = agent_sessions.list_messages(
            session_id,
            after_version=max(0, latest_version - 1),
            limit=1,
        )
        if latest:
            preview = str(latest[-1].get("content") or "").strip()
            if len(preview) > 240:
                preview = preview[:237] + "..."
    return {
        "id": f"{location}:{session_id}",
        "type": "discussion_card",
        "location": location,
        "sessionId": session_id,
        "title": str(card.get("title") or card.get("topic") or "未命名讨论"),
        "topic": str(card.get("topic") or ""),
        "status": str(card.get("status") or ""),
        "acceptance": acceptance_state(card),
        "participants": list(card.get("participants") or []),
        "participantCount": int(card.get("participantCount") or 0),
        "messageCount": int(card.get("messageCount") or 0),
        "latestVersion": latest_version,
        "latestPreview": preview,
        "needsAttention": bool(_workspace_attention_reasons(card)),
        "updatedAt": card.get("updated_at"),
    }


def workspace_snapshot(*, recent_limit: int = 60) -> dict[str, Any]:
    """Build the projection consumed by the desktop room and future adapters.

    SQLite remains the source of truth. This method only shapes durable session
    records into room facts and display artifacts.
    """
    return project_workspace(list_session_cards(limit=_limit(recent_limit)))


@agent_sessions.read_snapshot()
def project_workspace(cards: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Project the loaded window; version is an opaque token, not a cursor."""
    facts = [_workspace_fact(card) for card in cards]
    active_cards = [card for card in cards if str(card.get("status") or "") in _ACTIVE_STATUSES]
    archive_cards = [card for card in cards if str(card.get("status") or "") not in _ACTIVE_STATUSES]
    attention_cards = [
        card for card in cards if _workspace_attention_reasons(card)
    ]
    discussion_artifacts = [
        _workspace_artifact(card, location="discussion_table")
        for card in active_cards
    ]
    archive_artifacts = [
        _workspace_artifact(card, location="archive")
        for card in archive_cards
    ]
    attention_artifacts = [
        {
            "id": f"attention:{card.get('id')}",
            "type": "attention_badge",
            "location": "attention",
            "sessionId": str(card.get("id") or ""),
            "reasons": _workspace_attention_reasons(card),
            "status": str(card.get("status") or ""),
        }
        for card in attention_cards
    ]
    projection = {
        "schemaVersion": 1,
        "facts": {
            "sessionCount": len(cards),
            "runningCount": len(active_cards),
            "attentionCount": len(attention_cards),
            "hasRunning": bool(active_cards),
            "hasAttention": bool(attention_cards),
            "sessions": facts,
        },
        "artifacts": {
            "discussionTable": discussion_artifacts,
            "archive": archive_artifacts,
            "attention": attention_artifacts,
        },
    }
    projection["version"] = hashlib.sha256(
        json.dumps(projection, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    return projection


def _workspace_event(event: Mapping[str, Any]) -> dict[str, Any]:
    """Translate a durable agent event into a room-oriented event."""
    event_type = str(event.get("type") or "")
    payload = dict(event.get("payload") or {})
    session_id = _session_id_from_event(dict(event))
    if event_type == "agent.message.created":
        room_type = "workspace.message.created"
        invalidated = [f"discussion_table:{session_id}"] if session_id else []
    elif event_type == "agent.artifact.updated":
        room_type = "workspace.artifact.updated"
        invalidated = [f"artifacts:{session_id}"] if session_id else []
    elif event_type == "agent.tool.updated":
        room_type = "workspace.tool.updated"
        invalidated = [f"tool_executions:{session_id}"] if session_id else []
    elif event_type in {
        "agent.session.created",
    "agent.session.policy_changed", "agent.session.finished", "agent.session.status_changed",
        "agent.evaluation.started", "agent.evaluation.updated",
    }:
        room_type = "workspace.session.updated"
        invalidated = (
            [f"discussion_table:{session_id}", f"archive:{session_id}"]
            if session_id
            else []
        )
    elif event_type.startswith("discussion.") or event_type.startswith("agent.command."):
        room_type = "workspace.command.updated"
        invalidated = [f"discussion_table:{session_id}"] if session_id else []
    else:
        room_type = "workspace.session.updated"
        invalidated = [f"discussion_table:{session_id}"] if session_id else []
    return {
        "id": str(event.get("id") or ""),
        "type": room_type,
        "source": "agent_session_service",
        "timestamp": event.get("timestamp"),
        "payload": {
            **payload,
            "sessionId": session_id or payload.get("sessionId"),
            "sourceEventType": event_type,
            "invalidatedArtifacts": invalidated,
        },
    }


def subscribe_workspace_events(
    callback: SessionEventCallback,
    *,
    session_id: Optional[str] = None,
    include_descendants: bool = True,
) -> Callable[[], None]:
    """Subscribe to room events while preserving session filtering semantics."""
    if not callable(callback):
        raise TypeError("callback must be callable")
    return subscribe_session_events(
        lambda event: callback(_workspace_event(event)),
        session_id=session_id,
        include_descendants=include_descendants,
    )


def dispatch_session_command(
    session_id: str,
    command_type: str,
    *,
    content: str = "",
    target: str = "coordinator",
    agent_id: str = "",
    client_submit_id: str = "",
    attachments: Optional[list] = None,
) -> dict[str, Any]:
    """Route room/CLI/future QQ commands through one business entry point."""
    normalized_id = str(session_id or "").strip()
    normalized_type = _COMMAND_ALIASES.get(
        str(command_type or "").strip().lower(),
        str(command_type or "").strip().lower(),
    )
    if not normalized_id or not normalized_type:
        return {
            "ok": False,
            "reason": "invalid_request",
            "sessionId": normalized_id,
            "commandType": normalized_type,
        }
    if normalized_type == "cancel":
        result = cancel_session(normalized_id)
    elif normalized_type == "retry_turn":
        result = retry_session_turn(normalized_id, turn_id=content, client_submit_id=client_submit_id)
    elif normalized_type == "input":
        result = send_session_input(
            normalized_id,
            content,
            client_submit_id=client_submit_id,
            **({"attachments": attachments} if attachments else {}),
        )
    else:
        from personai.agent import collaboration_control as agent_discussion_control_service

        if normalized_type == "append_instruction":
            result = agent_discussion_control_service.append_instruction(
                normalized_id,
                content,
                target=target,
                client_submit_id=client_submit_id,
                **({"attachments": attachments} if attachments else {}),
            )
        elif normalized_type == "pause":
            result = agent_discussion_control_service.pause_session(
                normalized_id,
                client_submit_id=client_submit_id,
            )
        elif normalized_type == "resume":
            result = agent_discussion_control_service.resume_session(
                normalized_id,
                client_submit_id=client_submit_id,
            )
        elif normalized_type == "retry_agent":
            result = agent_discussion_control_service.retry_agent(
                normalized_id,
                agent_id,
                client_submit_id=client_submit_id,
            )
        elif normalized_type == "reconverge":
            result = agent_discussion_control_service.reconverge_session(
                normalized_id,
                client_submit_id=client_submit_id,
            )
        else:
            return {
                "ok": False,
                "reason": "unknown_command",
                "sessionId": normalized_id,
                "commandType": normalized_type,
            }
    return {
        **dict(result or {}),
        "sessionId": normalized_id,
        "commandType": normalized_type,
    }

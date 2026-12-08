"""Durable, headless controls for live assistant and discussion sessions."""
from __future__ import annotations

from typing import Optional

from personai.agent import sessions as agent_sessions
from personai.common import event_bus
from personai.agent.host import get_agent_host

_ACTIVE_STATUSES = {"running", "pausing", "paused"}
_MAX_INSTRUCTION_CHARS = 12_000
_REQUEST_EVENTS = {
    "append_instruction": "discussion.instruction.requested",
    "pause": "discussion.pause.requested",
    "resume": "discussion.resume.requested",
    "retry_agent": "discussion.agent.retry_requested",
    "reconverge": "discussion.reconverge.requested",
}
_ACCEPTED_REASONS = {
    "append_instruction": "instruction_queued",
    "pause": "pause_requested",
    "resume": "resume_requested",
    "retry_agent": "retry_queued",
    "reconverge": "reconverge_queued",
}


def _result(
    *,
    ok: bool,
    reason: str,
    session_id: str,
    command: Optional[dict] = None,
    duplicate: bool = False,
) -> dict:
    payload = {
        "ok": bool(ok),
        "reason": str(reason or ""),
        "sessionId": str(session_id or ""),
        "duplicate": bool(duplicate),
    }
    if command is not None:
        payload["command"] = command
        payload["commandId"] = str(command.get("id") or "")
    return payload


def _existing_result(
    session_id: str,
    client_submit_id: str,
) -> Optional[dict]:
    command = agent_sessions.get_session_command_by_client_submit_id(
        session_id,
        client_submit_id,
    )
    if command is None:
        return None
    command_type = str(command.get("command_type") or "")
    status = str(command.get("status") or "")
    if status == "failed":
        return _result(
            ok=False,
            reason=str(command.get("error") or "command_failed"),
            session_id=session_id,
            command=command,
            duplicate=True,
        )
    if status == "cancelled":
        return _result(
            ok=False,
            reason="command_cancelled",
            session_id=session_id,
            command=command,
            duplicate=True,
        )
    return _result(
        ok=True,
        reason=_ACCEPTED_REASONS.get(command_type, "command_accepted"),
        session_id=session_id,
        command=command,
        duplicate=True,
    )


def _session_error(session_id: str) -> tuple[Optional[dict], Optional[dict]]:
    normalized_id = str(session_id or "").strip()
    session = agent_sessions.get_session(normalized_id)
    if session is None:
        return None, _result(
            ok=False,
            reason="session_not_found",
            session_id=normalized_id,
        )
    single = (session.get("kind") in {"agent", "task", "chat"}
              and session.get("runtime_kind") == "chat_api")
    if (
        not single and str(session.get("kind") or "") not in {"discussion", "delegation"}
        or str(session.get("parent_session_id") or "").strip()
    ):
        return None, _result(
            ok=False,
            reason="unsupported_session_type",
            session_id=normalized_id,
        )
    return session, None


def _submit_command(
    session: dict,
    command_type: str,
    *,
    client_submit_id: str,
    target_agent_id: str = "",
    content: str = "",
    session_status: str = "",
    attachments: Optional[list] = None,
    delivery: str = "queue",
) -> dict:
    session_id = str(session.get("id") or "")
    previous_status = str(session.get("status") or "")
    if session.get("kind") in {"agent", "task", "chat"}:
        if command_type not in {"append_instruction", "pause", "resume"}:
            return _result(ok=False, reason="unsupported_command", session_id=session_id)
        # Only the live runtime may project pausing. A completion racing this
        # request must not resurrect a terminal session through a stale write.
        session_status = ""
    try:
        command = agent_sessions.create_session_command(
            session_id,
            command_type,
            target_agent_id=target_agent_id,
            content=content,
            client_submit_id=client_submit_id,
            session_status=session_status,
            **({"attachments": attachments} if attachments else {}),
            **({"delivery": delivery} if delivery != "queue" else {}),
        )
    except (ValueError, TypeError):
        return _result(
            ok=False,
            reason="invalid_request",
            session_id=session_id,
        )
    except Exception:  # noqa: BLE001
        return _result(
            ok=False,
            reason="internal_error",
            session_id=session_id,
        )
    if bool(command.get("duplicate")):
        return _existing_result(session_id, client_submit_id) or _result(
            ok=True,
            reason=_ACCEPTED_REASONS.get(command_type, "command_accepted"),
            session_id=session_id,
            command=command,
            duplicate=True,
        )

    dispatch = get_agent_host().control_session(session_id, command)
    if not bool(dispatch.get("ok")):
        current = agent_sessions.get_session_command(str(command.get("id") or ""))
        if str((current or {}).get("status") or "") == "completed":
            return _result(
                ok=True,
                reason=_ACCEPTED_REASONS.get(command_type, "command_accepted"),
                session_id=session_id,
                command=current,
            )
        reason = str(dispatch.get("reason") or "controller_unavailable")
        command = agent_sessions.update_session_command(
            str(command.get("id") or ""),
            status="failed",
            error=reason,
        ) or command
        if session_status:
            current_session = agent_sessions.get_session(session_id)
            if str((current_session or {}).get("status") or "") == session_status:
                agent_sessions.set_session_status(session_id, previous_status)
        return _result(
            ok=False,
            reason=reason,
            session_id=session_id,
            command=command,
        )

    event_bus.publish(
        _REQUEST_EVENTS.get(command_type, "discussion.command.requested"),
        {"sessionId": session_id, "command": command},
        source="agent_discussion_control_service",
    )
    return _result(
        ok=True,
        reason=_ACCEPTED_REASONS.get(command_type, "command_accepted"),
        session_id=session_id,
        command=command,
    )


def append_instruction(
    session_id: str,
    content: str,
    *,
    target: str = "coordinator",
    client_submit_id: str,
    attachments: Optional[list] = None,
    delivery: str = "queue",
) -> dict:
    normalized_id = str(session_id or "").strip()
    submit_id = str(client_submit_id or "").strip()
    if not submit_id:
        return _result(
            ok=False,
            reason="client_submit_id_required",
            session_id=normalized_id,
        )
    existing = _existing_result(normalized_id, submit_id)
    if existing is not None:
        return existing
    session, error = _session_error(normalized_id)
    if error is not None:
        return error
    if str(session.get("status") or "") not in _ACTIVE_STATUSES:
        return _result(
            ok=False,
            reason="session_not_active",
            session_id=normalized_id,
        )
    if attachments:
        if session.get("kind") not in {"agent", "task", "chat"}:
            return _result(ok=False, reason="attachments_unsupported", session_id=normalized_id)
        from personai.attachments.store import AttachmentError, AttachmentRef, load_verified
        try:
            if len(attachments) > 8:
                raise ValueError("Too many images")
            attachments = [r if isinstance(r, AttachmentRef) else AttachmentRef.from_json(r) for r in attachments]
            for ref in attachments:
                load_verified(ref)
        except (AttachmentError, AttributeError, TypeError, ValueError, OSError):
            return _result(ok=False, reason="invalid_attachments", session_id=normalized_id)
    instruction = str(content or "").strip()
    if not instruction and not attachments:
        return _result(
            ok=False,
            reason="input_empty",
            session_id=normalized_id,
        )
    if len(instruction) > _MAX_INSTRUCTION_CHARS:
        return _result(
            ok=False,
            reason="input_too_long",
            session_id=normalized_id,
        )
    normalized_target = str(target or "coordinator").strip()
    aliases = {"": "coordinator", "moderator": "coordinator", "*": "all"}
    normalized_target = aliases.get(normalized_target, normalized_target)
    participant_ids = {
        str(item.get("id") or "")
        for item in agent_sessions.list_participants(normalized_id)
    }
    if normalized_target not in {"coordinator", "all"} | participant_ids:
        return _result(
            ok=False,
            reason="target_not_found",
            session_id=normalized_id,
        )
    return _submit_command(
        session,
        "append_instruction",
        client_submit_id=submit_id,
        target_agent_id=normalized_target,
        content=instruction,
        **({"attachments": attachments} if attachments else {}),
        **({"delivery": delivery} if delivery and delivery != "queue" else {}),
    )


def update_queued_instruction(
    session_id: str,
    command_id: str = "",
    *,
    action: str,
    content: str = "",
) -> dict:
    """Edit, remove, or steer pending queued instruction(s) on an active session."""
    normalized_id = str(session_id or "").strip()
    normalized_cmd = str(command_id or "").strip()
    normalized_action = str(action or "").strip().lower()
    if normalized_action not in {"edit", "remove", "steer"}:
        return _result(ok=False, reason="unsupported_command", session_id=normalized_id)
    session, error = _session_error(normalized_id)
    if error is not None:
        return error
    if str(session.get("status") or "") not in _ACTIVE_STATUSES:
        return _result(ok=False, reason="session_not_active", session_id=normalized_id)
    if normalized_action == "edit":
        text = str(content or "").strip()
        if not text:
            return _result(ok=False, reason="input_empty", session_id=normalized_id)
        if len(text) > _MAX_INSTRUCTION_CHARS:
            return _result(ok=False, reason="input_too_long", session_id=normalized_id)
        return agent_sessions.edit_pending_session_command(normalized_id, normalized_cmd, text)
    if normalized_action == "remove":
        return agent_sessions.delete_pending_session_command(normalized_id, normalized_cmd)
    # steer: requires an actively running session (not paused)
    if str(session.get("status") or "") in {"pausing", "paused"}:
        return _result(ok=False, reason="steer_requires_running", session_id=normalized_id)
    result = agent_sessions.steer_pending_session_commands(normalized_id, normalized_cmd)
    if result.get("ok"):
        get_agent_host().control_session(
            normalized_id,
            {"id": normalized_cmd, "command_type": "steer"},
        )
    return result


def pause_session(
    session_id: str,
    *,
    client_submit_id: str,
) -> dict:
    normalized_id = str(session_id or "").strip()
    submit_id = str(client_submit_id or "").strip()
    if not submit_id:
        return _result(
            ok=False,
            reason="client_submit_id_required",
            session_id=normalized_id,
        )
    existing = _existing_result(normalized_id, submit_id)
    if existing is not None:
        return existing
    session, error = _session_error(normalized_id)
    if error is not None:
        return error
    status = str(session.get("status") or "")
    if status in {"pausing", "paused"}:
        return _result(
            ok=True,
            reason="already_paused",
            session_id=normalized_id,
        )
    if status != "running":
        return _result(
            ok=False,
            reason="session_not_active",
            session_id=normalized_id,
        )
    return _submit_command(
        session,
        "pause",
        client_submit_id=submit_id,
        session_status="pausing",
    )


def resume_session(
    session_id: str,
    *,
    client_submit_id: str,
) -> dict:
    normalized_id = str(session_id or "").strip()
    submit_id = str(client_submit_id or "").strip()
    if not submit_id:
        return _result(
            ok=False,
            reason="client_submit_id_required",
            session_id=normalized_id,
        )
    existing = _existing_result(normalized_id, submit_id)
    if existing is not None:
        return existing
    session, error = _session_error(normalized_id)
    if error is not None:
        return error
    if str(session.get("status") or "") not in {"pausing", "paused"}:
        return _result(
            ok=False,
            reason="not_paused",
            session_id=normalized_id,
        )
    return _submit_command(
        session,
        "resume",
        client_submit_id=submit_id,
    )


def retry_agent(
    session_id: str,
    agent_id: str,
    *,
    client_submit_id: str,
) -> dict:
    normalized_id = str(session_id or "").strip()
    submit_id = str(client_submit_id or "").strip()
    if not submit_id:
        return _result(
            ok=False,
            reason="client_submit_id_required",
            session_id=normalized_id,
        )
    existing = _existing_result(normalized_id, submit_id)
    if existing is not None:
        return existing
    session, error = _session_error(normalized_id)
    if error is not None:
        return error
    if str(session.get("status") or "") not in _ACTIVE_STATUSES:
        return _result(
            ok=False,
            reason="session_not_active",
            session_id=normalized_id,
        )
    normalized_agent_id = str(agent_id or "").strip()
    participant_ids = {
        str(item.get("id") or "")
        for item in agent_sessions.list_participants(normalized_id)
    }
    if not normalized_agent_id or normalized_agent_id not in participant_ids:
        return _result(
            ok=False,
            reason="agent_not_found",
            session_id=normalized_id,
        )
    return _submit_command(
        session,
        "retry_agent",
        client_submit_id=submit_id,
        target_agent_id=normalized_agent_id,
    )


def reconverge_session(
    session_id: str,
    *,
    client_submit_id: str,
) -> dict:
    normalized_id = str(session_id or "").strip()
    submit_id = str(client_submit_id or "").strip()
    if not submit_id:
        return _result(
            ok=False,
            reason="client_submit_id_required",
            session_id=normalized_id,
        )
    existing = _existing_result(normalized_id, submit_id)
    if existing is not None:
        return existing
    session, error = _session_error(normalized_id)
    if error is not None:
        return error
    if str(session.get("status") or "") not in _ACTIVE_STATUSES:
        return _result(
            ok=False,
            reason="session_not_active",
            session_id=normalized_id,
        )
    return _submit_command(
        session,
        "reconverge",
        client_submit_id=submit_id,
    )


def list_commands(
    session_id: str,
    *,
    status: Optional[str] = None,
    limit: int = 100,
) -> list[dict]:
    return agent_sessions.list_session_commands(
        session_id,
        status=(status or "").strip() or None,
        limit=max(1, min(int(limit), 500)),
    )

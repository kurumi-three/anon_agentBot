"""Utilities for orchestrators that run real child Agents through AgentHost."""
from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from personai.agent.host import AgentHost, get_agent_host
from personai.agent.runtime import RuntimeEvents, RuntimeLaunchError


@dataclass(frozen=True)
class AgentTurnOutcome:
    session_id: str = ""
    turn_id: str = ""
    target_id: str = ""
    status: str = "failed"
    text: str = ""
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.status == "completed"


@dataclass
class ChildRunRegistry:
    """Tracks live child sessions so cancelling a parent cancels exact children."""

    _session_ids: set[str] = field(default_factory=set)
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    def add(self, session_id: str) -> None:
        normalized = str(session_id or "").strip()
        if not normalized:
            return
        with self._lock:
            self._session_ids.add(normalized)

    def discard(self, session_id: str) -> None:
        with self._lock:
            self._session_ids.discard(str(session_id or "").strip())

    def snapshot(self) -> list[str]:
        with self._lock:
            return sorted(self._session_ids)

    def cancel_all(self, host: Optional[AgentHost] = None) -> None:
        active_host = host or get_agent_host()
        for session_id in self.snapshot():
            try:
                active_host.cancel_session(session_id)
            except Exception:
                continue


def run_member_agent(
    member: dict,
    *,
    system_prompt: str,
    user_content: str,
    parent_session_id: str = "",
    parent_turn_id: str = "",
    workspace_id: str = "",
    kind: str = "agent-child",
    title: str = "",
    client_submit_id: str = "",
    mode: str = "default",
    max_tokens: Optional[int] = None,
    timeout: float = 60.0,
    on_delta: Optional[Callable[[str], None]] = None,
    should_stop: Optional[Callable[[], bool]] = None,
    registry: Optional[ChildRunRegistry] = None,
    host: Optional[AgentHost] = None,
) -> AgentTurnOutcome:
    """Start one child Agent, stream its output, and wait in an orchestrator thread."""
    active_host = host or get_agent_host()
    if callable(should_stop) and should_stop():
        return AgentTurnOutcome(status="cancelled")
    member_id = str(member.get("id") or "").strip()
    target = active_host.resolve_target_for_member(member_id)
    if target is None:
        return AgentTurnOutcome(
            status="failed",
            error=f"no AgentTarget for member: {member_id}",
        )
    shared_text = ""
    if parent_session_id:
        try:
            resources = active_host.list_shared_resources(parent_session_id)
        except Exception:
            resources = []
        if resources:
            shared_text = "\n\n共享资源：\n" + "\n".join(
                f"- {item.get('label') or item.get('uri')} "
                f"({item.get('kind')}): {item.get('uri')}"
                for item in resources
            )
    final_event = threading.Event()
    state_lock = threading.RLock()
    state: dict[str, Any] = {
        "text": "",
        "error": "",
        "status": "",
        "waiting_interaction_id": "",
    }

    def safe_delta(text: str) -> None:
        if callable(on_delta):
            try:
                on_delta(text)
            except Exception:
                return

    def on_message(text: str) -> None:
        with state_lock:
            state["text"] = str(text or "")

    def on_error(error: str) -> None:
        with state_lock:
            state["error"] = str(error or "")

    def on_finished(status: str) -> None:
        with state_lock:
            state["status"] = str(status or "failed")
        final_event.set()

    def on_interaction(interaction: dict[str, Any]) -> None:
        if str(interaction.get("type") or "") != "confirmation":
            return
        interaction_id = str(interaction.get("interactionId") or "").strip()
        status = str(interaction.get("status") or "").strip().lower()
        with state_lock:
            if status == "waiting":
                state["waiting_interaction_id"] = interaction_id
            elif interaction_id == state.get("waiting_interaction_id"):
                state["waiting_interaction_id"] = ""

    runtime_events = RuntimeEvents(
        on_delta=safe_delta,
        on_message=on_message,
        on_interaction=on_interaction,
        on_error=on_error,
        on_finished=on_finished,
    )
    result: dict[str, Any]
    try:
        result = active_host.start_agent(
            str(target.get("id") or ""),
            content=str(user_content or "") + shared_text,
            system_prompt=str(system_prompt or ""),
            title=str(title or "").strip() or str(member.get("name") or ""),
            workspace_id=str(workspace_id or ""),
            kind=str(kind or "agent-child"),
            parent_session_id=str(parent_session_id or ""),
            parent_turn_id=str(parent_turn_id or ""),
            client_submit_id=(
                str(client_submit_id or "").strip()
                or f"child-submit-{uuid.uuid4().hex}"
            ),
            mode=mode,
            max_tokens=max_tokens,
            timeout=timeout,
            events=runtime_events,
        )
    except RuntimeLaunchError as exc:
        return AgentTurnOutcome(
            session_id=exc.session_id,
            turn_id=exc.turn_id,
            target_id=str(target.get("id") or ""),
            status="failed",
            error=str(exc),
        )
    except Exception as exc:  # noqa: BLE001
        return AgentTurnOutcome(
            target_id=str(target.get("id") or ""),
            status="failed",
            error=str(exc),
        )
    session_id = str(result.get("sessionId") or "")
    turn_id = str(result.get("turnId") or "")
    if registry is not None:
        registry.add(session_id)
    remaining_seconds = max(1.0, float(timeout)) + 5.0
    last_tick = time.monotonic()
    timed_out = False
    try:
        while not final_event.wait(0.05):
            now = time.monotonic()
            with state_lock:
                waiting_for_user = bool(state.get("waiting_interaction_id"))
            if not waiting_for_user:
                remaining_seconds -= max(0.0, now - last_tick)
            last_tick = now
            if callable(should_stop) and should_stop():
                active_host.cancel_session(session_id)
                final_event.wait(0.25)
                break
            if remaining_seconds <= 0:
                timed_out = True
                active_host.cancel_session(session_id)
                final_event.wait(0.25)
                break
        snapshot = active_host.wait_for_turn(turn_id, timeout=0)
    finally:
        if registry is not None:
            registry.discard(session_id)
    with state_lock:
        status = state["status"] or str(snapshot.get("status") or "failed")
        text = state["text"] or str(snapshot.get("response") or "")
        error = state["error"] or str(snapshot.get("error") or "")
    if timed_out:
        status = "failed"
        error = error or f"child Agent timed out after {float(timeout):.1f}s"
    return AgentTurnOutcome(
        session_id=session_id,
        turn_id=turn_id,
        target_id=str(target.get("id") or ""),
        status=status,
        text=text,
        error=error,
    )

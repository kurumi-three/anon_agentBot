"""One runtime turn's event handling and settlement, owned by AgentHost.

AgentHost creates a RuntimeTurn per launched turn and gives its events() to the
runtime adapter. The turn persists the reply, errors and tool evidence, publishes
agent.runtime.* events, forwards to the caller's callbacks, and settles the turn
exactly once. Every callback first checks that its generation still owns the
session binding, so a cancelled or replaced runtime cannot write into a newer turn.
"""
from __future__ import annotations

import threading
from typing import Any, Callable, Optional

from personai.agent import sessions as agent_sessions
from personai.agent.runtime import RuntimeEvents
from personai.common import event_bus

SETTLED_STATUSES = {"completed", "failed", "cancelled", "interrupted"}


def _safe_callback(callback: Optional[Callable[..., Any]], *args: Any) -> None:
    """Caller callbacks must never break persistence or settlement."""
    if not callable(callback):
        return
    try:
        callback(*args)
    except Exception:
        return


class RuntimeTurn:
    """Event sink and settlement for one launched runtime turn.

    AgentHost owns the active runtime and admits any follow-up after settlement.
    """

    def __init__(
        self,
        host: Any,
        *,
        session: dict,
        target: dict,
        turn: dict,
        token: str,
        downstream: Optional[RuntimeEvents],
        goal_armed: bool = False,
    ) -> None:
        self._host = host
        self.session_id = str(session.get("id") or "")
        self.turn_id = str(turn.get("id") or "")
        self.target_id = str(target.get("id") or "")
        self.agent_id = str(target.get("memberId") or self.target_id)
        self.runtime_kind = str(target.get("runtimeKind") or "").strip()
        self.parent_session_id = str(session.get("parent_session_id") or "").strip()
        self.root_session_id = str(session.get("root_session_id") or "").strip() or self.session_id
        self.token = token
        self.downstream = downstream or RuntimeEvents()
        # Set once the request is built; completed conversational turns feed memory.
        self.conversation: Optional[dict] = None
        self._lock = threading.RLock()
        self._closed = False
        self._message = False
        self._error = False
        self._tool_round_limit = False
        self._successful_tool = False
        self._goal_armed = goal_armed

    # —— helpers ——

    def is_current(self) -> bool:
        return self._host._is_current_runtime(self.session_id, self.token)

    def _ids(self) -> dict[str, str]:
        return {
            "sessionId": self.session_id,
            "turnId": self.turn_id,
            "targetId": self.target_id,
            "parentSessionId": self.parent_session_id,
            "rootSessionId": self.root_session_id,
        }

    def _publish(self, event_type: str, **extra: Any) -> None:
        event_bus.publish(event_type, {**self._ids(), **extra}, source="agent_host")

    def _append_error(self, value: str) -> None:
        try:
            self._host.append_message(
                self.session_id,
                role="system",
                kind="error",
                content=value,
                agent_id=self.agent_id,
                turn_id=self.turn_id or None,
                status="failed",
            )
        except Exception:
            pass

    def events(self) -> RuntimeEvents:
        return RuntimeEvents(
            on_started=self.on_started,
            on_delta=self.on_delta,
            on_reasoning=self.on_reasoning,
            on_message=self.on_message,
            on_interaction=self.on_interaction,
            on_widget=self.on_widget,
            on_tool_evidence=self.on_tool_evidence,
            on_step_start=self.on_step_start,
            on_execution_event=self.on_execution_event,
            on_error=self.on_error,
            on_finished=self.finalize,
            on_tool_round_limit=self.on_tool_round_limit,
            on_provider_session_id=self.on_provider_session_id,
        )

    # —— runtime callbacks ——

    def on_started(self) -> None:
        if not self.is_current():
            return
        self._publish("agent.runtime.started", runtimeKind=self.runtime_kind)
        _safe_callback(self.downstream.on_started)

    def on_delta(self, text: str) -> None:
        if not self.is_current():
            return
        value = str(text or "")
        if not value:
            return
        self._publish("agent.runtime.delta", text=value)
        _safe_callback(self.downstream.on_delta, value)

    def on_reasoning(self, round_number: int, text: str, settled: bool = False) -> None:
        round_no = max(0, int(round_number or 0))
        value = str(text or "")
        with self._lock:
            if self._closed or not self.is_current():
                return
            if settled:
                if value.strip() and self._host._store is agent_sessions:
                    from personai.agent import tool_evidence
                    tool_evidence.record_thought(self.session_id, self.turn_id, round_no, value)
                elif not value.strip():
                    self._publish("agent.runtime.reasoning", round=round_no, text="", reset=True)
            elif value:
                self._publish("agent.runtime.reasoning", round=round_no, text=value)
        _safe_callback(self.downstream.on_reasoning, round_no, value, settled)

    def on_widget(self, widget: dict[str, Any]) -> dict[str, Any] | None:
        with self._lock:
            if self._closed or not self.is_current() or self._host._store is not agent_sessions:
                return None
            from personai.agent import tool_evidence
            recorded = tool_evidence.record_widget(
                self.session_id,
                self.turn_id,
                widget_id=str(widget.get("id") or ""),
                round_number=int(widget.get("round") or 0),
                title=str(widget.get("title") or ""),
                html=str(widget.get("html") or ""),
                secrets=tuple(widget.get("secrets") or ()),
            )
        if recorded is not None:
            _safe_callback(self.downstream.on_widget, recorded)
        return recorded

    def on_message(self, text: str) -> None:
        value = str(text or "")
        if not value:
            self.on_error("runtime returned an empty assistant message")
            return
        with self._lock:
            if self._closed or self._message or not self.is_current():
                return
            self._message = True
        try:
            self._host.append_message(
                self.session_id,
                role="assistant",
                kind="response",
                content=value,
                agent_id=self.agent_id,
                turn_id=self.turn_id or None,
            )
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                self._message = False
            self.on_error(f"failed to persist runtime response: {exc}")
            return
        _safe_callback(self.downstream.on_message, value)

    def on_interaction(self, interaction: dict[str, Any]) -> None:
        if not self.is_current():
            return
        event = dict(interaction or {})
        if event.get("type") == "command_output":
            with self._lock:
                if self._closed:
                    return
            self._publish("agent.tool.output", executionId=event["executionId"], text=event["text"])
            return
        answer = event.pop("answer", "") if event.get("type") == "question" else ""
        payload = self._host._track_runtime_interaction(
            event,
            session_id=self.session_id,
            turn_id=self.turn_id,
            target_id=self.target_id,
            parent_session_id=self.parent_session_id,
            root_session_id=self.root_session_id,
        )
        if payload.get("type") == "question" and payload.get("status") in {"answered", "timed_out"}:
            try:
                self._host.append_message(
                    self.session_id, role="assistant", kind="clarification_question",
                    content=payload["message"],
                    agent_id=self.agent_id, turn_id=self.turn_id,
                )
                if answer:
                    self._host.append_message(
                        self.session_id, role="user", kind="clarification_answer", content=answer,
                        agent_id=self.agent_id, turn_id=self.turn_id,
                    )
            except Exception:
                pass
        self._publish("agent.runtime.interaction", interaction=payload)
        # Channels answer confirmations by session; a new conversation is bound
        # only after submit returns, so say which session and turn asked.
        _safe_callback(self.downstream.on_interaction,
                       {**payload, "sessionId": self.session_id, "turnId": self.turn_id})

    def on_step_start(self) -> None:
        with self._lock:
            if self._closed or not self.is_current():
                return
            if self._host._store is agent_sessions:
                agent_sessions.record_step_start(self.turn_id)
        _safe_callback(self.downstream.on_step_start)

    def on_execution_event(self, event: dict[str, Any]) -> None:
        with self._lock:
            if self._closed or not self.is_current():
                return
            if self._host._store is agent_sessions:
                public = agent_sessions.record_execution_event(self.turn_id, event)
            else:
                return
        if public is not None:
            self._publish('agent.runtime.execution', event=public)
            _safe_callback(self.downstream.on_execution_event, public)

    def on_tool_evidence(self, evidence: dict[str, Any]) -> str | None:
        # Serialize with settlement so a late callback cannot insert a new
        # running row after cancellation or a replacement turn.
        with self._lock:
            if self._closed or not self.is_current():
                return None
            output = evidence.get("_commandOutput") or ""
            public = {key: value for key, value in evidence.items() if key != "_commandOutput"}
            if self._host._store is agent_sessions:
                from personai.agent import tool_evidence
                recorded = tool_evidence.record(self.session_id, self.turn_id, public, command_output=output)
                if self._goal_armed and recorded["status"] == "completed" and recorded["executed"] is True:
                    self._successful_tool = True
            ref = public["executionId"] if output and self._host._store is agent_sessions else None
            public.pop("_callFingerprint", None)
        _safe_callback(self.downstream.on_tool_evidence, public)
        return ref

    def on_tool_round_limit(self) -> None:
        with self._lock:
            if not self._closed and self.is_current():
                self._tool_round_limit = True

    def on_error(self, message: str) -> None:
        value = str(message or "runtime failed")
        with self._lock:
            if self._closed or self._error or not self.is_current():
                return
            self._error = True
        self._append_error(value)
        self._publish("agent.runtime.error", error=value)
        _safe_callback(self.downstream.on_error, value)

    def on_provider_session_id(self, value: str) -> None:
        if not self.is_current():
            return
        updater = getattr(self._host._store, "update_session_runtime", None)
        if not callable(updater):
            return
        try:
            updater(self.session_id, agent_target_id=self.target_id, runtime_kind=self.runtime_kind,
                    provider_session_id=str(value or "").strip())
        except Exception:
            return

    # —— settlement ——

    def finalize(self, status: str) -> None:
        """Settle once: a turn without a reply, or with an error, never counts as completed."""
        normalized = str(status or "failed").strip().lower()
        if normalized not in SETTLED_STATUSES:
            normalized = "failed"
        missing_message = False
        with self._lock:
            if self._closed or not self.is_current():
                return
            if normalized == "completed" and self._error:
                normalized = "failed"
            elif normalized == "completed" and not self._message:
                normalized = "failed"
                missing_message = not self._error
                self._error = True
            self._closed = True
        if missing_message:
            value = "runtime completed without a final assistant message"
            self._append_error(value)
            _safe_callback(self.downstream.on_error, value)
        host, store = self._host, self._host._store
        persistence_error = ""
        if store is agent_sessions:
            try:
                from personai.agent import tool_evidence
                tool_evidence.settle(self.session_id, turn_id=self.turn_id, reason=normalized)
            except Exception as exc:  # Evidence cleanup must not strand the session.
                persistence_error = str(exc)
        try:
            if normalized == "interrupted" and self._tool_round_limit and store is agent_sessions:
                store.finish_turn(self.turn_id, normalized, reason="tool_round_limit")
            elif missing_message and store is agent_sessions:
                store.finish_turn(self.turn_id, normalized, reason="missing_final_message")
            else:
                store.finish_turn(self.turn_id, normalized)
            # Keep the binding installed until both writes finish. A new turn
            # therefore cannot start between old-turn and session settlement
            # and be overwritten by this generation.
            store.finish_session(self.session_id, normalized)
            if normalized == "completed" and not persistence_error and store is agent_sessions:
                from personai.memory.recall import capture_completed_turn
                capture_completed_turn(self.session_id, self.turn_id, self.conversation)
        except Exception as exc:  # noqa: BLE001
            persistence_error = str(exc)
        finally:
            host.unregister_runtime(self.session_id, token=self.token)
        self._publish("agent.runtime.finished", status=normalized, persistenceError=persistence_error)
        _safe_callback(self.downstream.on_finished, normalized)
        if self._goal_armed:
            host._finish_goal_turn(
                self.session_id, self.turn_id,
                continue_goal=(normalized == "interrupted" and self._tool_round_limit
                               and self._successful_tool and not persistence_error),
            )

    def fail_launch(self, value: str) -> None:
        """The adapter could not create a handle: no binding exists yet, settle directly."""
        self._append_error(value)
        store = self._host._store
        try:
            if store is agent_sessions:
                store.finish_turn(self.turn_id, "failed", reason="launch_failed")
            else:
                store.finish_turn(self.turn_id, "failed")
        except Exception:
            pass
        try:
            store.finish_session(self.session_id, "failed")
        except Exception:
            pass
        _safe_callback(self.downstream.on_error, value)
        _safe_callback(self.downstream.on_finished, "failed")

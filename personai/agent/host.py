"""Provider-neutral application boundary for canonical agent lifecycle.

The host owns lifecycle decisions. SQLite remains a storage adapter, discussion
and delegation remain runtime adapters, and UI/network services remain query or
transport adapters. Keeping this boundary headless lets the same semantics be
used by the desktop room, a future daemon, and provider-native runtimes.
"""
from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Callable, Iterable, Optional

from personai.agent import sessions as agent_sessions
from personai.common import event_bus
from personai.agent.runtime import (
    INTERACTION_DECISIONS,
    QUESTION_ANSWER_MAX_LENGTH,
    AgentTargetDisabled,
    AgentTargetNotFound,
    RuntimeAdapterRegistry,
    RuntimeBusyError,
    RuntimeEvents,
    RuntimeLaunchError,
    RuntimeRequest,
    interaction_reply_error,
)
from personai.agent.targets import AgentTargetCatalog, get_agent_target_catalog

if TYPE_CHECKING:
    from personai.agent.context_service import ContextService
    from personai.tools.hooks import BeforeToolCallHooks

CancelCallback = Callable[[], None]
SendInputCallback = Callable[[str], Any]
ControlCallback = Callable[[dict[str, Any]], Any]
InteractionCallback = Callable[[str, str, str], Any]


@dataclass(frozen=True)
class RuntimeBinding:
    """Live provider/runtime controls associated with one durable session."""

    cancel: CancelCallback
    send_input: Optional[SendInputCallback] = None
    control: Optional[ControlCallback] = None
    respond_interaction: Optional[InteractionCallback] = None
    turn_id: str = ""
    target_id: str = ""
    runtime_kind: str = ""
    token: str = ""
    handle: Any = None
    adapter: Any = None
    finalize: Optional[Callable[[str], None]] = None


class AgentHost:
    """Canonical application core for sessions, turns, and live runtimes."""

    def __init__(
        self,
        *,
        store: Any = agent_sessions,
        target_catalog: Optional[AgentTargetCatalog] = None,
        runtime_registry: Optional[RuntimeAdapterRegistry] = None,
        context_service=None,
        memory_service=None,
        models=None,
    ) -> None:
        """models: returns the current ModelService and is called per use, by the
        default chat runtime (once per turn) and by model_service(). Without it
        both refuse. The default chat runtime is only built when runtime_registry
        is not supplied."""
        from personai.agent.context_service import ContextService
        from personai.agent.memory_service import MemoryService
        self._memory_service = (memory_service if memory_service is not None else
                                context_service.memory if context_service is not None else MemoryService())
        self._context_service = context_service if context_service is not None else ContextService(memory=self._memory_service)
        if self._context_service.memory is not self._memory_service:
            raise ValueError('Host 和 ContextService 必须共享同一个记忆服务')
        self._store = store
        self._targets = target_catalog or get_agent_target_catalog()
        self._models = models
        if runtime_registry is None:
            from personai.agent.runtimes.chat_api import ChatApiRuntimeAdapter
            from personai.agent.runtimes.codex_cli import CodexCliRuntimeAdapter

            # Without a resolver the chat runtime refuses turns ("未装配模型服务");
            # the application wires the default Host's resolver in assemble_agent_host().
            runtime_registry = RuntimeAdapterRegistry()
            runtime_registry.register(ChatApiRuntimeAdapter(models=models))
            runtime_registry.register(CodexCliRuntimeAdapter())
        self._runtime_registry = runtime_registry
        self._runtime_lock = threading.RLock()
        self._interaction_lock = threading.RLock()
        self._submit_lock = threading.RLock()
        from personai.agent.command_jobs import CommandJobs
        from personai.agent.subagents import Subagents
        self.subagents = Subagents(self)
        self.command_jobs = CommandJobs()
        from personai.agent.startup_continuation import StartupContinuation
        self.startup_continuation = StartupContinuation(self)
        self._goal_turns: dict[str, str] = {}
        self._runtimes: dict[str, RuntimeBinding] = {}
        self._pending_interactions: dict[tuple[str, str], dict[str, Any]] = {}
        self._interaction_responses: dict[tuple[str, str, str], dict[str, Any]] = {}

    @property
    def memory_service(self):
        return self._memory_service

    @property
    def context_service(self) -> ContextService:
        """The host's existing context builder, shared with trusted service adapters."""
        return self._context_service

    def model_service(self):
        """ModelService for host-owned model calls outside a runtime turn (task summaries).

        Resolved per call, so a stopped model plugin refuses it like a new turn.
        """
        if self._models is None:
            raise RuntimeLaunchError('Host 未装配模型服务')
        return self._models()

    # ---- canonical lifecycle -------------------------------------------------

    def create_session(
        self,
        *,
        kind: str,
        title: str = "",
        topic: str = "",
        workspace_id: str = "",
        participants: Optional[Iterable[dict[str, Any]]] = None,
        initial_content: str = "",
        initial_agent_id: str = "",
        client_submit_id: str = "",
        agent_target_id: str = "",
        runtime_kind: str = "",
        provider_session_id: str = "",
        parent_session_id: str = "",
        parent_turn_id: str = "",
        root_session_id: str = "",
        harness_spec: Optional[dict] = None,
    ) -> dict:
        session = self._store.create_session(
            kind=kind,
            title=title,
            topic=topic,
            workspace_id=workspace_id,
            participants=participants,
            agent_target_id=agent_target_id,
            runtime_kind=runtime_kind,
            provider_session_id=provider_session_id,
            parent_session_id=parent_session_id,
            parent_turn_id=parent_turn_id,
            root_session_id=root_session_id,
            **({"harness_spec": harness_spec} if harness_spec is not None else {}),
        )
        content = str(initial_content or "")
        if not content:
            return session
        turn = self.start_turn(
            str(session.get("id") or ""),
            agent_id=initial_agent_id,
            client_submit_id=client_submit_id,
        )
        if turn is None:
            return session
        self.append_message(
            str(session.get("id") or ""),
            role="user",
            kind="prompt",
            content=content,
            agent_id=initial_agent_id,
            turn_id=str(turn.get("id") or "") or None,
        )
        return session

    def get_session(self, session_id: str) -> Optional[dict]:
        return self._store.get_session(str(session_id or "").strip())

    def get_harness_spec(self, session_id: str) -> Optional[dict]:
        reader = getattr(self._store, "get_harness_spec", None)
        return reader(session_id) if callable(reader) else None

    def get_turn(self, turn_id: str) -> Optional[dict]:
        return self._store.get_turn(str(turn_id or "").strip())

    def start_turn(
        self,
        session_id: str,
        agent_id: str = "",
        *,
        client_submit_id: str = "",
        retry_of_turn_id: str = "",
    ) -> Optional[dict]:
        return self._store.start_turn(
            str(session_id or "").strip(),
            str(agent_id or "").strip(),
            client_submit_id=str(client_submit_id or "").strip(),
            **({"retry_of_turn_id": retry_of_turn_id} if retry_of_turn_id else {}),
        )

    def append_message(
        self,
        session_id: str,
        *,
        role: str,
        kind: str,
        content: str,
        agent_id: str = "",
        turn_id: Optional[str] = None,
        status: str = "completed",
        attachments: Optional[list] = None,
    ) -> Optional[dict]:
        return self._store.append_message(
            str(session_id or "").strip(),
            role=role,
            kind=kind,
            content=content,
            agent_id=agent_id,
            turn_id=turn_id,
            status=status,
            attachments=attachments,
        )

    def finish_turn(self, turn_id: str, status: str = "completed") -> bool:
        return bool(self._store.finish_turn(turn_id, status))

    def settle_session(self, session_id: str, status: str = "completed") -> bool:
        normalized_id = str(session_id or "").strip()
        self.unregister_runtime(normalized_id)
        return bool(self._store.finish_session(normalized_id, status))

    # ---- target and adapter catalogs ---------------------------------------

    def list_agent_targets(self) -> list[dict]:
        return self._targets.list_targets()

    def get_agent_target(self, target_id: str) -> Optional[dict]:
        return self._targets.get_target(str(target_id or "").strip())

    def resolve_target_for_member(self, member_id: str) -> Optional[dict]:
        return self._targets.resolve_target_for_member(str(member_id or "").strip())

    def set_agent_target_enabled(
        self,
        target_id: str,
        enabled: bool,
    ) -> Optional[dict]:
        return self._targets.set_target_enabled(target_id, enabled)

    def register_runtime_adapter(self, adapter: Any, *, replace: bool = False) -> None:
        self._runtime_registry.register(adapter, replace=replace)

    def unregister_runtime_adapter(self, runtime_kind: str) -> None:
        self._runtime_registry.unregister(runtime_kind)

    # ---- live runtime boundary ----------------------------------------------

    def register_runtime(
        self,
        session_id: str,
        *,
        cancel: CancelCallback,
        send_input: Optional[SendInputCallback] = None,
        control: Optional[ControlCallback] = None,
        respond_interaction: Optional[InteractionCallback] = None,
        turn_id: str = "",
        target_id: str = "",
        runtime_kind: str = "",
        token: str = "",
        handle: Any = None,
        adapter: Any = None,
        finalize: Optional[Callable[[str], None]] = None,
    ) -> Callable[[], None]:
        normalized_id = str(session_id or "").strip()
        if not normalized_id:
            return lambda: None
        if self.get_session(normalized_id) is None:
            raise ValueError(f"unknown agent session: {normalized_id}")
        if not callable(cancel):
            raise TypeError("cancel must be callable")
        if send_input is not None and not callable(send_input):
            raise TypeError("send_input must be callable")
        if control is not None and not callable(control):
            raise TypeError("control must be callable")
        if respond_interaction is not None and not callable(respond_interaction):
            raise TypeError("respond_interaction must be callable")
        binding = RuntimeBinding(
            cancel=cancel,
            send_input=send_input,
            control=control,
            respond_interaction=respond_interaction,
            turn_id=str(turn_id or "").strip(),
            target_id=str(target_id or "").strip(),
            runtime_kind=str(runtime_kind or "").strip(),
            token=str(token or "").strip() or f"runtime-{uuid.uuid4().hex}",
            handle=handle,
            adapter=adapter,
            finalize=finalize,
        )
        with self._runtime_lock:
            self._runtimes[normalized_id] = binding
        event_bus.publish(
            "agent.session.control_ready",
            {
                "sessionId": normalized_id,
                "turnId": binding.turn_id,
                "targetId": binding.target_id,
                "runtimeKind": binding.runtime_kind,
                "controllable": binding.control is not None,
                "interactive": binding.respond_interaction is not None,
            },
            source="agent_host",
        )

        def unregister() -> None:
            self.unregister_runtime(normalized_id, cancel=cancel)

        return unregister

    def unregister_runtime(
        self,
        session_id: str,
        *,
        cancel: Optional[CancelCallback] = None,
        token: str = "",
    ) -> None:
        normalized_id = str(session_id or "").strip()
        if not normalized_id:
            return
        with self._runtime_lock:
            current = self._runtimes.get(normalized_id)
            if current is None:
                return
            if cancel is not None and current.cancel is not cancel:
                return
            if token and current.token != str(token).strip():
                return
            self._runtimes.pop(normalized_id, None)
        self._clear_pending_interactions(normalized_id)

    def has_runtime(self, session_id: str) -> bool:
        normalized_id = str(session_id or "").strip()
        with self._runtime_lock:
            return bool(normalized_id and normalized_id in self._runtimes)

    def _runtime_binding(self, session_id: str) -> Optional[RuntimeBinding]:
        normalized_id = str(session_id or "").strip()
        with self._runtime_lock:
            return self._runtimes.get(normalized_id)

    def _is_current_runtime(self, session_id: str, token: str) -> bool:
        binding = self._runtime_binding(session_id)
        return bool(binding is not None and binding.token == token)

    def can_control_session(self, session_id: str) -> bool:
        binding = self._runtime_binding(session_id)
        return bool(binding is not None and binding.control is not None)

    def control_session(self, session_id: str, command: dict[str, Any]) -> dict:
        normalized_id = str(session_id or "").strip()
        session = self.get_session(normalized_id)
        if session is None:
            return {"ok": False, "reason": "not_found", "sessionId": normalized_id}
        binding = self._runtime_binding(normalized_id)
        if binding is None or binding.control is None:
            return {
                "ok": False,
                "reason": "controller_unavailable",
                "sessionId": normalized_id,
                "status": session.get("status"),
            }
        try:
            outcome = binding.control(dict(command or {}))
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "reason": "control_failed",
                "sessionId": normalized_id,
                "status": session.get("status"),
                "error": str(exc),
            }
        if outcome is False or (
            isinstance(outcome, dict) and outcome.get("ok") is False
        ):
            return {
                "ok": False,
                "reason": (
                    str(outcome.get("reason") or "control_rejected")
                    if isinstance(outcome, dict)
                    else "control_rejected"
                ),
                "sessionId": normalized_id,
                "status": session.get("status"),
            }
        event_bus.publish(
            "agent.session.control_dispatched",
            {
                "sessionId": normalized_id,
                "commandId": str(command.get("id") or ""),
                "commandType": str(command.get("command_type") or ""),
            },
            source="agent_host",
        )
        return {
            "ok": True,
            "reason": "control_dispatched",
            "sessionId": normalized_id,
            "status": session.get("status"),
        }

    def _track_runtime_interaction(
        self,
        interaction: dict[str, Any],
        *,
        session_id: str,
        turn_id: str,
        target_id: str,
        parent_session_id: str,
        root_session_id: str,
    ) -> dict[str, Any]:
        payload = dict(interaction or {})
        kind = str(payload.get("type") or "")
        if kind not in {"confirmation", "question"}:
            return payload
        status = str(payload.get("status") or "").strip().lower()
        interaction_id = str(payload.get("interactionId") or "").strip()
        if not interaction_id and status == "waiting":
            interaction_id = f"agent-interaction-{uuid.uuid4().hex}"
        if not interaction_id:
            return payload
        payload["interactionId"] = interaction_id
        key = (session_id, interaction_id)
        if status == "waiting":
            pending = {
                "interactionId": interaction_id,
                "sessionId": session_id,
                "turnId": turn_id,
                "targetId": target_id,
                "parentSessionId": parent_session_id,
                "rootSessionId": root_session_id or session_id,
                "type": kind,
                "status": "waiting",
                "title": str(payload.get("title") or "需要你的确认"),
                "message": str(payload.get("message") or "当前操作需要确认后才能继续。"),
                "risk": str(payload.get("risk") or "medium"),
                "action": (
                    dict(payload.get("action") or {})
                    if isinstance(payload.get("action"), dict)
                    else {}
                ),
                "notes": [str(note) for note in payload.get("notes") or [] if str(note).strip()][:6]
                if isinstance(payload.get("notes"), list) else [],
                "createdAt": str(payload.get("createdAt") or "")
                or datetime.now(timezone.utc).isoformat(),
            }
            if kind == "question":
                pending["maxLength"] = QUESTION_ANSWER_MAX_LENGTH
            elif isinstance(payload.get("approvalScope"), dict):
                pending["approvalScope"] = dict(payload["approvalScope"])
            with self._interaction_lock:
                self._pending_interactions[key] = pending
        else:
            with self._interaction_lock:
                self._pending_interactions.pop(key, None)
        return payload

    def list_pending_interactions(
        self,
        *,
        session_id: str = "",
        root_session_id: str = "",
    ) -> list[dict[str, Any]]:
        wanted_session = str(session_id or "").strip()
        wanted_root = str(root_session_id or "").strip()
        with self._interaction_lock:
            pending = [dict(item) for item in self._pending_interactions.values()]
        if wanted_session:
            pending = [item for item in pending if item.get("sessionId") == wanted_session]
        if wanted_root:
            pending = [
                item
                for item in pending
                if item.get("rootSessionId") == wanted_root
                or item.get("sessionId") == wanted_root
            ]
        return sorted(pending, key=lambda item: str(item.get("createdAt") or ""))

    def _clear_pending_interactions(self, session_id: str) -> None:
        normalized_id = str(session_id or "").strip()
        with self._interaction_lock:
            stale = [
                key for key in self._pending_interactions if key[0] == normalized_id
            ]
            for key in stale:
                self._pending_interactions.pop(key, None)

    def respond_to_interaction(
        self,
        session_id: str,
        interaction_id: str,
        decision: str,
        *,
        content: str = "",
        client_submit_id: str = "",
    ) -> dict[str, Any]:
        normalized_session = str(session_id or "").strip()
        normalized_interaction = str(interaction_id or "").strip()
        normalized_decision = str(decision or "").strip().lower()
        submit_id = str(client_submit_id or "").strip()
        note = str(content or "").strip()
        if normalized_decision not in INTERACTION_DECISIONS:
            return {"ok": False, "reason": "invalid_decision", "sessionId": normalized_session}
        if not normalized_session or not normalized_interaction or not submit_id:
            return {"ok": False, "reason": "invalid_request", "sessionId": normalized_session}
        response_key = (normalized_session, normalized_interaction, submit_id)
        interaction_key = (normalized_session, normalized_interaction)
        with self._interaction_lock:
            duplicate = self._interaction_responses.get(response_key)
            if duplicate is not None:
                return {**duplicate, "reason": "duplicate", "duplicate": True}
            pending = self._pending_interactions.get(interaction_key)
            if pending is None:
                return {
                    "ok": False,
                    "reason": "interaction_not_found",
                    "sessionId": normalized_session,
                }
            if pending.get("status") != "waiting":
                return {
                    "ok": False,
                    "reason": "interaction_stale",
                    "sessionId": normalized_session,
                }
            error = interaction_reply_error(pending["type"], normalized_decision, note,
                                            scoped_approval=bool(pending.get("approvalScope")))
            if error:
                return {"ok": False, "reason": error, "sessionId": normalized_session}
            binding = self._runtime_binding(normalized_session)
            if binding is None or binding.respond_interaction is None:
                return {
                    "ok": False,
                    "reason": "runtime_unavailable",
                    "sessionId": normalized_session,
                }
            pending["status"] = "responding"
        try:
            outcome = binding.respond_interaction(
                normalized_interaction,
                normalized_decision,
                note,
            )
        except Exception as exc:  # noqa: BLE001
            outcome = {"ok": False, "reason": "response_failed", "error": str(exc)}
        if outcome is False or (isinstance(outcome, dict) and outcome.get("ok") is False):
            with self._interaction_lock:
                current = self._pending_interactions.get(interaction_key)
                if current is not None:
                    current["status"] = "waiting"
            return {
                "ok": False,
                "reason": str(outcome.get("reason") or "response_failed")
                if isinstance(outcome, dict)
                else "response_failed",
                "sessionId": normalized_session,
            }
        if normalized_decision != "answer":
            response_text = {
                "approve": "已允许 Agent 执行该操作。",
                "approve_session": "已选择本会话允许此工具写入该目录。",
                "approve_workspace": "已选择在此工作区记住该目录的写入权限。",
                "reject": "已拒绝 Agent 执行该操作。",
                "revise": "已要求 Agent 修改方案后重新确认。",
            }[normalized_decision]
            if note:
                response_text += f"\n补充要求：{note}"
            try:
                self.append_message(
                    str(pending.get("rootSessionId") or normalized_session),
                    role="user",
                    kind="interaction_response",
                    content=response_text,
                    agent_id=str(pending.get("targetId") or ""),
                )
            except Exception:
                pass
        result = {
            "ok": True,
            "reason": "accepted",
            "sessionId": normalized_session,
            "interactionId": normalized_interaction,
            "decision": normalized_decision,
            "duplicate": False,
        }
        with self._interaction_lock:
            self._interaction_responses[response_key] = dict(result)
        event_bus.publish(
            "agent.interaction.responded",
            dict(result),
            source="agent_host",
        )
        return result

    # ---- provider-neutral agent execution ----------------------------------

    def _require_target(self, target_id: str) -> dict:
        normalized_id = str(target_id or "").strip()
        target = self.get_agent_target(normalized_id)
        if target is None:
            raise AgentTargetNotFound(f"unknown agent target: {normalized_id}")
        if not bool(target.get("enabled", True)):
            raise AgentTargetDisabled(f"agent target is disabled: {normalized_id}")
        return target

    def _target_for_session(self, session: dict) -> dict:
        target_id = str(session.get("agent_target_id") or "").strip()
        target = self.get_agent_target(target_id) if target_id else None
        if target is None:
            participants = self._store.list_participants(str(session.get("id") or ""))
            if len(participants) == 1:
                member_id = str(participants[0].get("id") or "").strip()
                target = self.resolve_target_for_member(member_id)
        if target is None:
            raise AgentTargetNotFound(
                f"session has no resolvable agent target: {session.get('id') or ''}"
            )
        if not bool(target.get("enabled", True)):
            raise AgentTargetDisabled(f"agent target is disabled: {target['id']}")
        # A delegated runtime still belongs to the pet's identity.
        return {**target, "runtimeKind": session.get("runtime_kind") or target.get("runtimeKind", "chat_api")}

    def _existing_submit_turn(
        self,
        session_id: str,
        client_submit_id: str,
    ) -> Optional[dict]:
        normalized_submit_id = str(client_submit_id or "").strip()
        getter = getattr(self._store, "get_turn_by_client_submit_id", None)
        if not normalized_submit_id or not callable(getter):
            return None
        return getter(session_id, normalized_submit_id)

    def _runtime_messages(self, session_id: str, conversation: Optional[dict] = None, *, exclude_failed: bool = False) -> list[dict[str, str]]:
        messages: list[dict[str, str]] = []
        spec_reader = getattr(self._store, "get_harness_spec", None)
        spec = (spec_reader(session_id) or {}) if callable(spec_reader) else {}
        profile = conversation if conversation is not None else spec.get("conversation")
        recent_reader = getattr(self._store, "list_conversation_messages", None)
        if (profile or exclude_failed) and callable(recent_reader):
            from personai.agent.history_window import history_limit
            rows = recent_reader(session_id, limit=history_limit() if profile else 500)
        else:
            rows = self._store.list_messages(session_id, limit=500)
        for message in rows:
            if str(message.get("kind") or "") == "error":
                continue
            role = str(message.get("role") or "user").strip()
            if role not in {"system", "user", "assistant"}:
                role = "assistant" if role == "moderator" else "user"
            content = str(message.get("content") or "")
            refs = message.get("attachments") or []
            if content or refs:
                entry: dict[str, Any] = {"role": role, "content": content}
                if refs:
                    # Keep the reference beside the text; the runtime decides per
                    # route whether to send bytes or a text placeholder.
                    entry["_attachments"] = list(refs)
                messages.append(entry)
        return messages

    @staticmethod
    def _execution_result(
        session: dict,
        target: dict,
        turn: dict,
        *,
        duplicate: bool,
        runtime_started: bool,
    ) -> dict:
        return {
            "session": session,
            "turn": turn,
            "target": target,
            "sessionId": str(session.get("id") or ""),
            "turnId": str(turn.get("id") or ""),
            "targetId": str(target.get("id") or ""),
            "runtimeKind": str(target.get("runtimeKind") or ""),
            "duplicate": bool(duplicate),
            "runtimeStarted": bool(runtime_started),
        }

    def start_agent(
        self,
        target_id: str,
        *,
        content: str,
        system_prompt: str = "",
        title: str = "",
        workspace_id: str = "",
        kind: str = "agent",
        parent_session_id: str = "",
        parent_turn_id: str = "",
        root_session_id: str = "",
        client_submit_id: str = "",
        mode: str = "default",
        max_tokens: Optional[int] = None,
        timeout: float = 60.0,
        events: Optional[RuntimeEvents] = None,
        harness_spec: Optional[dict] = None,
        attachments: Optional[list] = None,
        delegation=None,
    ) -> dict:
        if kind == "subagent" and (delegation is None or delegation.parent_session != parent_session_id
                                   or delegation.parent_turn != parent_turn_id):
            raise ValueError("子任务需要本轮父会话委派")
        target = self._require_target(target_id)
        if kind == "subagent" and delegation.review_config is not None:
            review = delegation.review_config
            target = {**target, "providerId": review.provider_id, "defaultModel": review.model,
                      "capabilities": {**(target.get("capabilities") or {}), "tools": review.supports_tools}}
        launch_spec = harness_spec or {}
        requested_runtime = str(launch_spec.get("runtimeKind") or "").strip()
        if requested_runtime and requested_runtime not in {"chat_api", "codex_cli"}:
            raise ValueError("unsupported runtime kind")
        runtime_kind = requested_runtime or str(target.get("runtimeKind") or "").strip()
        if runtime_kind != str(target.get("runtimeKind") or "").strip():
            target = {**target, "runtimeKind": runtime_kind}
        adapter = self._runtime_registry.require(runtime_kind)
        prompt = str(content or "").strip()
        # 只发图片也是有效输入：正文为空但带附件时放行。
        if not prompt and not attachments:
            raise ValueError("agent input must not be empty")
        normalized_parent_id = str(parent_session_id or "").strip()
        normalized_parent_turn_id = str(parent_turn_id or "").strip()
        normalized_root_id = str(root_session_id or "").strip()
        if normalized_parent_id:
            parent = self.get_session(normalized_parent_id)
            if parent is None:
                raise ValueError(f"unknown parent session: {normalized_parent_id}")
            normalized_root_id = (
                normalized_root_id
                or str(parent.get("root_session_id") or "").strip()
                or normalized_parent_id
            )
            if normalized_parent_turn_id:
                parent_turn = self._store.get_turn(normalized_parent_turn_id)
                if (
                    parent_turn is None
                    or str(parent_turn.get("session_id") or "")
                    != normalized_parent_id
                ):
                    raise ValueError(
                        "parent_turn_id does not belong to parent_session_id"
                    )
        elif normalized_parent_turn_id:
            raise ValueError("parent_turn_id requires parent_session_id")
        if normalized_root_id and self.get_session(normalized_root_id) is None:
            raise ValueError(f"unknown root session: {normalized_root_id}")
        participant_id = str(target.get("memberId") or target["id"])
        if not normalized_parent_id:
            from personai.agent.planning import claim_execution
            launch_spec = harness_spec or {}
            claim_execution(workspace_id, launch_spec.get('approvedPlan'),
                            objective=prompt, contract=launch_spec.get('taskContract'))
        session = self.create_session(
            kind=str(kind or "agent").strip() or "agent",
            title=str(title or "").strip() or prompt[:80] or "图片对话",
            topic=prompt,
            workspace_id=workspace_id,
            participants=[
                {
                    "id": participant_id,
                    "name": str(target.get("name") or ""),
                    "providerId": str(target.get("providerId") or ""),
                }
            ],
            agent_target_id=str(target["id"]),
            runtime_kind=runtime_kind,
            parent_session_id=normalized_parent_id,
            parent_turn_id=normalized_parent_turn_id,
            root_session_id=normalized_root_id,
            harness_spec=harness_spec,
        )
        return self._submit_runtime_turn(
            session,
            target,
            adapter,
            content=prompt,
            system_prompt=system_prompt,
            client_submit_id=client_submit_id,
            mode=mode,
            max_tokens=max_tokens,
            timeout=timeout,
            events=events,
            operation="create",
            attachments=attachments,
            arm_goal=self._goal_round_limit(session) > 1,
            delegation=delegation,
        )

    def send_input(
        self,
        session_id: str,
        content: str,
        *,
        client_submit_id: str = "",
        mode: str = "default",
        max_tokens: Optional[int] = None,
        timeout: float = 60.0,
        events: Optional[RuntimeEvents] = None,
        conversation: Optional[dict] = None,
        attachments: Optional[list] = None,
    ) -> dict:
        normalized_id = str(session_id or "").strip()
        session = self.get_session(normalized_id)
        if session is None:
            raise ValueError(f"unknown agent session: {normalized_id}")
        existing = self._existing_submit_turn(normalized_id, client_submit_id)
        if existing is not None:
            target = self._target_for_session(session)
            return self._execution_result(
                session,
                target,
                existing,
                duplicate=True,
                runtime_started=False,
            )
        if self.has_runtime(normalized_id):
            raise RuntimeBusyError(
                f"agent session already has an active runtime: {normalized_id}"
            )
        target = self._target_for_session(session)
        runtime_kind = (
            str(session.get("runtime_kind") or "").strip()
            or str(target.get("runtimeKind") or "").strip()
        )
        adapter = self._runtime_registry.require(runtime_kind)
        return self._submit_runtime_turn(
            session,
            target,
            adapter,
            content=content,
            client_submit_id=client_submit_id,
            mode=mode,
            max_tokens=max_tokens,
            timeout=timeout,
            events=events,
            operation="send_input",
            conversation=conversation,
            attachments=attachments,
        )

    def _goal_round_limit(self, session: dict) -> int:
        if (self._store is not agent_sessions or session.get("kind") != "chat"
                or session.get("runtime_kind") != "chat_api" or session.get("parent_session_id")):
            return 0
        spec = self.get_harness_spec(session["id"]) or {}
        cap = spec.get("goalRoundLimit")
        return cap if type(cap) is int and 1 <= cap <= 5 and (
            spec.get("conversation") or {}
        ).get("channel") == "desktop" else 0

    def _goal_can_continue_after_retry(self, session: dict, latest: dict) -> bool:
        limit = self._goal_round_limit(session)
        if limit < 3:
            return False
        first = self._store.list_turns(session["id"], limit=1)
        current = latest
        # The retry being submitted consumes one of the remaining rounds.
        for _ in range(limit - 2):
            if not current or current["session_id"] != session["id"]:
                return False
            if first and current["id"] == first[0]["id"]:
                return True
            current = self.get_turn(current.get("retry_of_turn_id") or "")
        return False

    def _finish_goal_turn(self, session_id: str, turn_id: str, *, continue_goal: bool) -> None:
        with self._submit_lock:
            if self._goal_turns.get(session_id) != turn_id:
                return
            del self._goal_turns[session_id]
            if not continue_goal:
                return
            session = self.get_session(session_id)
            if not session or session.get("archived_at") or session.get("status") != "interrupted":
                return
            try:
                self.retry_turn(session_id, turn_id=turn_id, client_submit_id=f"goal-continuation:{turn_id}")
            except (RuntimeBusyError, RuntimeLaunchError, ValueError):
                # Recovery rejected a stale turn or published a launch error.
                return

    def retry_turn(self, session_id: str, *, turn_id: str = "", client_submit_id: str,
                   events: Optional[RuntimeEvents] = None) -> dict:
        """Start a new attempt in the same session; keep prior attempts immutable."""
        with self._submit_lock:
            session = self.get_session(session_id)
            if session is None:
                raise ValueError("session_not_found")
            target = self._target_for_session(session)
            existing = self._existing_submit_turn(session_id, client_submit_id)
            if existing is not None:
                return self._execution_result(session, target, existing, duplicate=True, runtime_started=False)
            if self.has_runtime(session_id) or session.get("status") in {"running", "pausing", "paused"}:
                raise RuntimeBusyError("session_busy")
            latest = self._store.latest_turn(session_id)
            if not latest or (turn_id and turn_id != latest["id"]):
                raise ValueError("retry_turn_changed")
            if latest["status"] not in {"failed", "cancelled", "interrupted"}:
                raise ValueError("retry_not_needed")
            adapter = self._runtime_registry.require(str(session.get("runtime_kind") or target["runtimeKind"]))
            from personai.agent.recovery import context_for_retry
            context = context_for_retry(session_id, latest["id"])
            return self._submit_runtime_turn(
                session, target, adapter, content="继续处理上一轮未完成的要求",
                client_submit_id=client_submit_id, mode="default", max_tokens=None,
                timeout=60.0, events=events, operation="send_input",
                retry_of_turn_id=latest["id"], recovery_context=context,
                arm_goal=self._goal_can_continue_after_retry(session, latest),
            )

    def resume_session(
        self,
        session_id: str,
        *,
        mode: str = "default",
        max_tokens: Optional[int] = None,
        timeout: float = 60.0,
        events: Optional[RuntimeEvents] = None,
    ) -> dict:
        with self._submit_lock:
            normalized_id = str(session_id or "").strip()
            session = self.get_session(normalized_id)
            if session is None:
                raise ValueError(f"unknown agent session: {normalized_id}")
            if self.has_runtime(normalized_id):
                raise RuntimeBusyError(
                    f"agent session already has an active runtime: {normalized_id}"
                )
            if session.get("kind") == "subagent":
                raise ValueError("请从父会话重新委派子任务")
            active_turns = self._store.list_active_turns(normalized_id)
            if not active_turns:
                raise ValueError(
                    f"agent session has no active turn to resume: {normalized_id}"
                )
            turn = active_turns[-1]
            target = self._target_for_session(session)
            runtime_kind = (
                str(session.get("runtime_kind") or "").strip()
                or str(target.get("runtimeKind") or "").strip()
            )
            adapter = self._runtime_registry.require(runtime_kind)
            return self._launch_runtime_turn(
                session,
                target,
                turn,
                adapter,
                messages=self._runtime_messages(normalized_id),
                mode=mode,
                max_tokens=max_tokens,
                timeout=timeout,
                events=events,
                operation="resume",
            )

    def wait_for_turn(
        self,
        turn_id: str,
        *,
        timeout: Optional[float] = None,
    ) -> dict:
        """Wait for a durable turn and return its final response/error snapshot."""
        normalized_turn_id = str(turn_id or "").strip()
        turn = self._store.get_turn(normalized_turn_id)
        if turn is None:
            return {
                "ok": False,
                "reason": "not_found",
                "turnId": normalized_turn_id,
            }
        terminal = {"completed", "failed", "cancelled", "interrupted"}
        done = threading.Event()

        def on_event(event: dict) -> None:
            payload = event.get("payload")
            if not isinstance(payload, dict):
                return
            if str(payload.get("turnId") or "") == normalized_turn_id:
                done.set()

        unsubscribe = event_bus.subscribe(
            on_event,
            event_types={"agent.turn.finished"},
        )
        try:
            turn = self._store.get_turn(normalized_turn_id) or turn
            if str(turn.get("status") or "") not in terminal:
                done.wait(timeout)
        finally:
            unsubscribe()
        turn = self._store.get_turn(normalized_turn_id) or turn
        status = str(turn.get("status") or "")
        session_id = str(turn.get("session_id") or "")
        messages = [
            message
            for message in self._store.list_messages(session_id, limit=500)
            if str(message.get("turn_id") or "") == normalized_turn_id
        ]
        response = next(
            (
                str(message.get("content") or "")
                for message in reversed(messages)
                if str(message.get("role") or "") == "assistant"
                and str(message.get("kind") or "") == "response"
            ),
            "",
        )
        error = next(
            (
                str(message.get("content") or "")
                for message in reversed(messages)
                if str(message.get("kind") or "") == "error"
            ),
            "",
        )
        timed_out = status not in terminal
        return {
            "ok": status == "completed",
            "reason": "timeout" if timed_out else status,
            "sessionId": session_id,
            "turnId": normalized_turn_id,
            "status": status,
            "turn": turn,
            "response": response,
            "error": error,
            "messages": messages,
        }

    def list_shared_resources(
        self,
        session_id: str,
        *,
        kind: Optional[str] = None,
        limit: int = 500,
    ) -> list[dict]:
        return self._store.list_shared_resources(
            session_id=session_id,
            kind=kind,
            limit=limit,
        )

    def _submit_runtime_turn(
        self,
        session: dict,
        target: dict,
        adapter: Any,
        *,
        content: str,
        system_prompt: str = "",
        client_submit_id: str = "",
        mode: str,
        max_tokens: Optional[int],
        timeout: float,
        events: Optional[RuntimeEvents],
        operation: str,
        conversation: Optional[dict] = None,
        attachments: Optional[list] = None,
        retry_of_turn_id: str = "",
        recovery_context: Optional[list] = None,
        arm_goal: bool = False,
        delegation=None,
    ) -> dict:
        if session.get("kind") == "subagent" and delegation is None:
            raise ValueError("子任务已结束，请从父会话重新委派")
        with self._submit_lock:
            session_id = str(session.get("id") or "")
            prompt = str(content or "").strip()
            if not prompt and not attachments:
                raise ValueError("agent input must not be empty")
            existing = self._existing_submit_turn(session_id, client_submit_id)
            if existing is not None:
                return self._execution_result(
                    session,
                    target,
                    existing,
                    duplicate=True,
                    runtime_started=False,
                )
            if self.has_runtime(session_id):
                raise RuntimeBusyError(
                    f"agent session already has an active runtime: {session_id}"
                )
            member_id = str(target.get("memberId") or target.get("id") or "")
            turn = self.start_turn(
                session_id,
                member_id,
                client_submit_id=client_submit_id,
                **({"retry_of_turn_id": retry_of_turn_id} if retry_of_turn_id else {}),
            )
            if turn is None:
                raise ValueError(f"unable to create turn for session: {session_id}")
            if str(system_prompt or "").strip():
                self.append_message(
                    session_id,
                    role="system",
                    kind="system",
                    content=str(system_prompt).strip(),
                    agent_id=member_id,
                    turn_id=str(turn.get("id") or "") or None,
                )
            self.append_message(
                session_id,
                role="user",
                kind="retry" if retry_of_turn_id else "prompt",
                content=prompt,
                agent_id=member_id,
                turn_id=str(turn.get("id") or "") or None,
                attachments=attachments,
            )
            messages = self._runtime_messages(session_id, conversation, exclude_failed=bool(recovery_context))
            if recovery_context:
                messages[-1:-1] = recovery_context
            if arm_goal:
                self._goal_turns[session_id] = turn["id"]
            try:
                return self._launch_runtime_turn(
                    session, target, turn, adapter, messages=messages, mode=mode,
                    max_tokens=max_tokens, timeout=timeout, events=events,
                    operation=operation, conversation=conversation, delegation=delegation,
                )
            except Exception:
                if self._goal_turns.get(session_id) == turn["id"]:
                    del self._goal_turns[session_id]
                raise

    def _launch_runtime_turn(
        self,
        session: dict,
        target: dict,
        turn: dict,
        adapter: Any,
        *,
        messages: list[dict[str, str]],
        mode: str,
        max_tokens: Optional[int],
        timeout: float,
        events: Optional[RuntimeEvents],
        operation: str,
        conversation: Optional[dict] = None,
        delegation=None,
    ) -> dict:
        from personai.agent.runtime_turn import RuntimeTurn

        token = f"runtime-{uuid.uuid4().hex}"
        run = RuntimeTurn(
            self, session=session, target=target, turn=turn, token=token, downstream=events,
            goal_armed=self._goal_turns.get(session["id"]) == turn["id"],
        )
        session_id, turn_id = run.session_id, run.turn_id
        request = self._runtime_request(session, target, turn, messages=messages, mode=mode,
                                        max_tokens=max_tokens, timeout=timeout,
                                        conversation=conversation, operation=operation)
        if delegation is not None:
            request = replace(request, delegation=delegation)
        run.conversation = request.conversation
        runtime_events = run.events()

        try:
            if operation == "create":
                handle = adapter.create(request, runtime_events)
            elif operation == "resume":
                handle = adapter.resume(request, runtime_events)
            elif operation == "send_input":
                handle = adapter.send_input(None, request, runtime_events)
            else:
                raise ValueError(f"unsupported runtime operation: {operation}")
            if not callable(getattr(handle, "start", None)):
                raise TypeError("runtime adapter returned a handle without start()")
        except Exception as exc:  # noqa: BLE001
            value = str(exc) or exc.__class__.__name__
            run.fail_launch(value)
            raise RuntimeLaunchError(
                value,
                session_id=session_id,
                turn_id=turn_id,
            ) from exc

        def cancel_runtime() -> None:
            adapter.cancel(handle)

        runtime_responder = getattr(handle, "respond_interaction", None)
        bind_controls = getattr(handle, "bind_session_controls", None)
        if callable(bind_controls):
            bind_controls(self._store)
        runtime_control = getattr(handle, "control", None)

        self.register_runtime(
            session_id,
            cancel=cancel_runtime,
            control=runtime_control if callable(runtime_control) else None,
            respond_interaction=(
                runtime_responder if callable(runtime_responder) else None
            ),
            turn_id=turn_id,
            target_id=run.target_id,
            runtime_kind=run.runtime_kind,
            token=token,
            handle=handle,
            adapter=adapter,
            finalize=run.finalize,
        )
        try:
            if not run.is_current():
                return self._execution_result(
                    session,
                    target,
                    turn,
                    duplicate=False,
                    runtime_started=False,
                )
            updater = getattr(self._store, "update_session_runtime", None)
            if callable(updater):
                updated = updater(
                    session_id,
                    agent_target_id=run.target_id,
                    runtime_kind=run.runtime_kind,
                    provider_session_id=str(
                        getattr(handle, "provider_session_id", "") or ""
                    ),
                )
                if updated is not None:
                    session = updated
            if not run.is_current():
                return self._execution_result(
                    session,
                    target,
                    turn,
                    duplicate=False,
                    runtime_started=False,
                )
            handle.start()
        except Exception as exc:  # noqa: BLE001
            value = str(exc) or exc.__class__.__name__
            run.on_error(value)
            run.finalize("failed")
            try:
                adapter.cancel(handle)
            except Exception:
                pass
            raise RuntimeLaunchError(
                value,
                session_id=session_id,
                turn_id=turn_id,
            ) from exc
        return self._execution_result(
            session,
            target,
            turn,
            duplicate=False,
            runtime_started=True,
        )

    def _runtime_request(
        self,
        session: dict,
        target: dict,
        turn: dict,
        *,
        messages: list[dict[str, str]],
        mode: str,
        max_tokens: Optional[int],
        timeout: float,
        conversation: Optional[dict],
        operation: str,
    ) -> RuntimeRequest:
        """What the adapter gets for one turn: identity, policy, profile and history."""
        session_id = str(session.get("id") or "")
        parent_session_id = str(session.get("parent_session_id") or "").strip()
        spec_reader = getattr(self._store, "get_harness_spec", None)
        launch_spec = (spec_reader(session_id) or {}) if callable(spec_reader) else {}
        file_policy = None
        try:
            from personai.agent.file_permissions import get as get_file_policy
            file_policy = get_file_policy(session_id)
        except Exception:
            file_policy = None
        profile = conversation if conversation is not None else launch_spec.get("conversation")
        from personai.channels.route_manager import scoped_conversation_profile
        profile = scoped_conversation_profile(profile, str(session.get('workspace_id') or ''))
        if profile and conversation is None and operation != 'create':
            profile.pop('viaVoice', None)  # Input modality belongs only to its originating turn.
        approval_available = launch_spec.get('approvalAvailable', True) is True
        if parent_session_id and callable(spec_reader):
            approval_available = approval_available and (spec_reader(parent_session_id) or {}).get('approvalAvailable', True) is True
        from personai.agent.session_identity import SessionIdentity
        identity = SessionIdentity.from_session(session, profile, workspace_root=(file_policy or {}).get('root') or '')
        desktop_chat = identity.channel == 'desktop' and (profile or {}).get('channel') == 'desktop'
        pet_or_qq_chat = (
            identity.channel in ('pet', 'qq') and not parent_session_id and session.get('kind') == 'chat'
        )
        task_session = session.get('kind') == 'task' and not parent_session_id
        subagent_session = session.get('kind') == 'subagent' and bool(parent_session_id)
        manual_task = (identity.channel == 'task' and task_session
                       and launch_spec.get('taskOrigin') == 'manual')
        tool_output_budget = (
            self._store is agent_sessions
            and session.get('runtime_kind') == 'chat_api'
            and (
                (desktop_chat and not parent_session_id and session.get('kind') == 'chat')
                or task_session
                or subagent_session
            )
        )
        workbench = (self._store is agent_sessions and not parent_session_id and file_policy is not None
                        and session.get("runtime_kind") == "chat_api"
                        and ((desktop_chat and session.get("kind") == "chat"
                              and (launch_spec.get("conversation") or {}).get("channel") == "desktop") or manual_task))
        context_compaction = (
            self._store is agent_sessions
            and session.get('runtime_kind') == 'chat_api'
            and not turn.get('retry_of_turn_id')
            and operation != 'resume'
            and (
                (desktop_chat and not parent_session_id and session.get('kind') == 'chat')
                or pet_or_qq_chat
                or task_session
            )
        )
        return RuntimeRequest(
            identity=identity,
            context_compaction=context_compaction,
            tool_output_budget=tool_output_budget,
            workbench=workbench,
            subagents=self.subagents if workbench else None,
            command_jobs=self.command_jobs if self._store is agent_sessions and not parent_session_id and (desktop_chat or manual_task) else None,
            command_output_preview=not parent_session_id and (desktop_chat or manual_task),
            context_builder=self._context_service.prepare,
            approval_available=approval_available,
            question_available=not parent_session_id and (desktop_chat or manual_task),
            widget_available=self._store is agent_sessions and not parent_session_id and (desktop_chat or manual_task),
            pause_on_tool_budget=(
                launch_spec.get("pauseOnToolBudget") is True
                or not profile and not parent_session_id
            ),
            conversation=profile,
            task_contract=launch_spec.get("taskContract"),
            approved_plan=launch_spec.get('approvedPlan'),
            session_id=session_id,
            turn_id=str(turn.get("id") or ""),
            target=dict(target),
            messages=[dict(message) for message in messages],
            mode=str(mode or "default"),
            reasoning_effort=str(session.get("reasoning_effort") or "default"),
            max_tokens=max_tokens,
            timeout=float(timeout),
            provider_session_id=str(session.get("provider_session_id") or ""),
            workspace_root=str((file_policy or {}).get("root") or ""),
            file_policy=file_policy,
        )

    def cancel_turn(self, turn_id: str) -> dict:
        normalized_turn_id = str(turn_id or "").strip()
        turn = self._store.get_turn(normalized_turn_id)
        if turn is None:
            return {
                "ok": False,
                "reason": "not_found",
                "turnId": normalized_turn_id,
            }
        session_id = str(turn.get("session_id") or "")
        with self._submit_lock:
            if self._goal_turns.get(session_id) == normalized_turn_id:
                del self._goal_turns[session_id]
        stopped_jobs = self.command_jobs.cancel(session_id, normalized_turn_id)
        if str(turn.get("status") or "") not in {
            "submitted",
            "running",
            "waiting",
            "settling",
        }:
            if stopped_jobs:
                return {"ok": True, "reason": "cancel_requested", "sessionId": session_id, "turnId": normalized_turn_id}
            return {
                "ok": False,
                "reason": "not_running",
                "sessionId": session_id,
                "turnId": normalized_turn_id,
                "status": turn.get("status"),
            }
        binding = self._runtime_binding(session_id)
        if binding is None or (
            binding.turn_id and binding.turn_id != normalized_turn_id
        ):
            return {
                "ok": False,
                "reason": "controller_unavailable",
                "sessionId": session_id,
                "turnId": normalized_turn_id,
                "status": turn.get("status"),
            }
        try:
            binding.cancel()
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "reason": "cancel_failed",
                "sessionId": session_id,
                "turnId": normalized_turn_id,
                "error": str(exc),
            }
        if binding.finalize is not None:
            binding.finalize("cancelled")
        else:
            self.unregister_runtime(session_id, token=binding.token)
            self._store.finish_turn(normalized_turn_id, "cancelled")
        event_bus.publish(
            "agent.turn.cancel_requested",
            {"sessionId": session_id, "turnId": normalized_turn_id},
            source="agent_host",
        )
        return {
            "ok": True,
            "reason": "cancel_requested",
            "sessionId": session_id,
            "turnId": normalized_turn_id,
            "status": "cancelled",
        }

    def cancel_session(self, session_id: str) -> dict:
        normalized_id = str(session_id or "").strip()
        with self._submit_lock:
            disarmed_goal = self._goal_turns.pop(normalized_id, None)
            if self._store is agent_sessions:
                from personai.agent.startup_continuation import cancel_pending
                disarmed_goal = cancel_pending(normalized_id) or disarmed_goal
            session = self.get_session(normalized_id)
        if session is None:
            return {"ok": False, "reason": "not_found", "sessionId": normalized_id}
        stopped_jobs = self.command_jobs.cancel(normalized_id)
        self._memory_service.cancel(normalized_id)
        if session.get("status") not in {"running", "pausing", "paused"}:
            if disarmed_goal or stopped_jobs:
                return {"ok": True, "reason": "cancel_requested", "sessionId": normalized_id, "turnIds": []}
            return {
                "ok": False,
                "reason": "not_running",
                "sessionId": normalized_id,
                "status": session.get("status"),
            }
        with self._runtime_lock:
            binding = self._runtimes.get(normalized_id)
        if binding is None:
            return {
                "ok": False,
                "reason": "controller_unavailable",
                "sessionId": normalized_id,
                "status": session.get("status"),
            }
        active_turn_ids = [
            str(turn.get("id") or "")
            for turn in self._store.list_active_turns(normalized_id)
            if str(turn.get("id") or "")
        ]
        try:
            binding.cancel()
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "reason": "cancel_failed",
                "sessionId": normalized_id,
                "status": session.get("status"),
                "error": str(exc),
            }
        if binding.finalize is not None:
            binding.finalize("cancelled")
        else:
            self.unregister_runtime(normalized_id, cancel=binding.cancel)
        event_bus.publish(
            "agent.session.cancel_requested",
            {
                "sessionId": normalized_id,
                "turnIds": active_turn_ids,
            },
            source="agent_host",
        )
        return {
            "ok": True,
            "reason": "cancel_requested",
            "sessionId": normalized_id,
            "status": session.get("status"),
            "turnIds": active_turn_ids,
        }

    # ---- startup recovery ---------------------------------------------------

    def recover(self, *, stale_session_status: str = "failed", local_only: bool = False) -> dict:
        """Settle durable running sessions that have no live runtime binding.

        Call this before accepting new work; see startup_recovery for the rules.
        Desktop startup calls local_only=True while holding the data-directory
        instance lock, before creating any new work.
        """
        from personai.agent.startup_recovery import recover_stale_sessions

        if local_only and self._store is agent_sessions:
            self.command_jobs.recover()
        return recover_stale_sessions(
            self._store,
            is_live=self.has_runtime,
            stale_session_status=stale_session_status,
            local_only=local_only,
        )

    def clear_runtime_bindings(self) -> None:
        """Drop process-local bindings; intended for orderly shutdown/tests."""
        self.startup_continuation.stop()
        with self._submit_lock, self._runtime_lock:
            self._goal_turns.clear()
            self._runtimes.clear()
        with self._interaction_lock:
            self._pending_interactions.clear()
            self._interaction_responses.clear()


_default_host = AgentHost()


def get_agent_host() -> AgentHost:
    return _default_host


def assemble_agent_host(models: Callable[[], Any], *, tool_hooks: BeforeToolCallHooks | None = None) -> AgentHost:
    """Composition-root wiring: give the default Host's chat runtime its model resolver.

    Called once by each application entry point before any turn can start.
    Keeping the resolver out of this module is what keeps the agent package
    from importing the plugin assembly (and the plugins importing it back).
    The registered adapter is replaced, so an adapter a test registered on the
    default Host stays in place only if it is installed after this call.
    """
    from personai.agent.runtimes.chat_api import ChatApiRuntimeAdapter

    _default_host._models = models
    _default_host.register_runtime_adapter(ChatApiRuntimeAdapter(models=models, tool_hooks=tool_hooks), replace=True)
    return _default_host

"""Provider-neutral runtime contracts used by AgentHost."""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Protocol, runtime_checkable
from personai.agent.session_identity import SessionIdentity


QUESTION_ANSWER_MAX_LENGTH = 2000
SCOPED_APPROVAL_DECISIONS = frozenset({"approve_session", "approve_workspace"})
INTERACTION_DECISIONS = frozenset({"approve", "reject", "revise", "answer"}) | SCOPED_APPROVAL_DECISIONS


def interaction_reply_error(kind: str, decision: str, content: str, *, scoped_approval: bool = False) -> str:
    if kind == "question":
        if decision != "answer":
            return "invalid_decision"
        if not content or len(content) > QUESTION_ANSWER_MAX_LENGTH:
            return "invalid_answer"
        return ""
    if kind == "confirmation" and (
            decision in {"approve", "reject", "revise"}
            or scoped_approval and decision in SCOPED_APPROVAL_DECISIONS):
        return ""
    return "invalid_decision"


class AgentRuntimeError(RuntimeError):
    """Base class for stable runtime boundary errors."""


class RuntimeAdapterNotFound(AgentRuntimeError):
    pass


class RuntimeBusyError(AgentRuntimeError):
    pass


class AgentTargetNotFound(AgentRuntimeError):
    pass


class AgentTargetDisabled(AgentRuntimeError):
    pass


class RuntimeLaunchError(AgentRuntimeError):
    def __init__(self, message: str, *, session_id: str = "", turn_id: str = "") -> None:
        super().__init__(message)
        self.session_id = session_id
        self.turn_id = turn_id


@dataclass(frozen=True)
class RuntimeRequest:
    session_id: str
    turn_id: str
    target: dict[str, Any]
    messages: list[dict[str, str]]
    mode: str = "default"
    max_tokens: Optional[int] = None
    timeout: float = 60.0
    provider_session_id: str = ""
    workspace_root: str = ""
    file_policy: Optional[dict[str, Any]] = None
    task_contract: Optional[dict[str, Any]] = None
    approved_plan: Optional[dict[str, Any]] = None
    conversation: Optional[dict[str, Any]] = None
    pause_on_tool_budget: bool = False
    approval_available: bool = True
    question_available: bool = False
    widget_available: bool = False
    identity: Optional[SessionIdentity] = None
    context_builder: Optional[Callable[..., Any]] = field(default=None, repr=False, compare=False)

    context_compaction: bool = False
    tool_output_budget: bool = False
    preserve_history: bool = False
    command_output_preview: bool = False
    workbench: bool = False
    subagents: Any = field(default=None, repr=False, compare=False)
    delegation: Any = field(default=None, repr=False, compare=False)
    command_jobs: Any = field(default=None, repr=False, compare=False)
    reasoning_effort: str = "default"

    def prepare_context(self, messages=None, *, config=None, should_stop=lambda: False):
        builder = self.context_builder
        if builder is None:
            from personai.agent.context_service import ContextService
            builder = ContextService().prepare
        return builder(self, messages, config=config, should_stop=should_stop)


@dataclass
class RuntimeEvents:
    """Normalized callbacks emitted by every runtime adapter.

    Adapter callbacks deliberately contain only runtime-local data. AgentHost
    adds durable session/turn context and publishes structured bus events.
    """

    on_started: Optional[Callable[[], None]] = None
    on_delta: Optional[Callable[[str], None]] = None
    on_reasoning: Optional[Callable[[int, str, bool], None]] = None
    on_message: Optional[Callable[[str], None]] = None
    on_interaction: Optional[Callable[[dict[str, Any]], None]] = None
    on_widget: Optional[Callable[[dict[str, Any]], Optional[dict[str, Any]]]] = None
    on_error: Optional[Callable[[str], None]] = None
    on_finished: Optional[Callable[[str], None]] = None
    # Runtime-owned provider/session identity, e.g. an external CLI thread id.
    # Host persists it so a later turn can use the runner's native resume path.
    on_provider_session_id: Optional[Callable[[str], None]] = None
    # Unlike UI observers, evidence failures must stop before tool side effects.
    on_tool_evidence: Optional[Callable[[dict[str, Any]], Optional[str]]] = None
    # One logical model call (including any provider failover) in a host turn.
    on_step_start: Optional[Callable[[], None]] = None
    # Diagnostic phase timings, persisted by Host with the owning turn identity.
    on_execution_event: Optional[Callable[[dict[str, Any]], None]] = None
    on_tool_round_limit: Optional[Callable[[], None]] = None


@runtime_checkable
class RuntimeHandle(Protocol):
    provider_session_id: str

    def start(self) -> None: ...

    def cancel(self) -> None: ...

    def is_alive(self) -> bool: ...


@runtime_checkable
class AgentRuntimeAdapter(Protocol):
    runtime_kind: str

    def create(self, request: RuntimeRequest, events: RuntimeEvents) -> RuntimeHandle: ...

    def resume(self, request: RuntimeRequest, events: RuntimeEvents) -> RuntimeHandle: ...

    def send_input(
        self,
        previous: Optional[RuntimeHandle],
        request: RuntimeRequest,
        events: RuntimeEvents,
    ) -> RuntimeHandle: ...

    def cancel(self, handle: RuntimeHandle) -> None: ...


class RuntimeAdapterRegistry:
    """Process-local registry for provider/runtime implementations."""

    def __init__(self) -> None:
        self._adapters: dict[str, AgentRuntimeAdapter] = {}
        self._lock = threading.RLock()

    def register(
        self,
        adapter: AgentRuntimeAdapter,
        *,
        replace: bool = False,
    ) -> None:
        runtime_kind = str(getattr(adapter, "runtime_kind", "") or "").strip()
        if not runtime_kind:
            raise ValueError("runtime adapter must declare runtime_kind")
        with self._lock:
            if runtime_kind in self._adapters and not replace:
                raise ValueError(f"runtime adapter already registered: {runtime_kind}")
            self._adapters[runtime_kind] = adapter

    def unregister(self, runtime_kind: str) -> None:
        with self._lock:
            self._adapters.pop(str(runtime_kind or "").strip(), None)

    def get(self, runtime_kind: str) -> Optional[AgentRuntimeAdapter]:
        with self._lock:
            return self._adapters.get(str(runtime_kind or "").strip())

    def require(self, runtime_kind: str) -> AgentRuntimeAdapter:
        normalized = str(runtime_kind or "").strip()
        adapter = self.get(normalized)
        if adapter is None:
            raise RuntimeAdapterNotFound(
                f"no runtime adapter registered for runtimeKind={normalized or '<empty>'}"
            )
        return adapter

    def list_runtime_kinds(self) -> list[str]:
        with self._lock:
            return sorted(self._adapters)

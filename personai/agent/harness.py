"""Headless business boundary for the desktop-space Harness.

A run is an existing durable agent session, not a second in-memory state
machine. Execution completion is NOT an independent acceptance verdict.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Callable, Optional

from personai.agent.host import AgentHost, get_agent_host
from personai.agent.runtime import RuntimeEvents
from personai.agent.collaboration_events import DiscussionEvents
from personai.prompts.assistant_identity import ASSISTANT_ID, ASSISTANT_TARGET_ID

MAX_CONVERSATION_CHARS = 8000

def normalize_conversation_input(text: str, *, has_attachments: bool = False) -> str:
    """Validate a plain-chat first message before anything is persisted.

    A conversation needs no title, contract or plan, so the only user errors
    worth catching here are empty and oversized input. A message that carries
    only images is legitimate, so the empty check is skipped for it.
    """
    content = (text or '').strip()
    if not content and not has_attachments:
        raise ValueError('请先输入内容')
    if len(content) > MAX_CONVERSATION_CHARS:
        raise ValueError(f'内容太长（{len(content)} 字），请拆成几条发')
    return content


@dataclass(frozen=True)
class HarnessSpec:
    """Version 1 supports only settings that the current engines enforce."""

    objective: str
    strategy: str = "single"
    title: str = ""
    workspace_id: str = ""
    target_id: str = ""
    participant_ids: tuple[str, ...] = ()
    system_prompt: str = ""
    task_contract: Optional[dict] = None
    approved_plan: Optional[dict] = None
    runtime_kind: str = "chat_api"
    file_policy: Optional[dict] = None
    approval_available: bool = True
    # The task's recorded origin, copied from the task record by the host
    # (decision 0009). Never taken from a request or a model.
    task_origin: str = "unknown"

    def __post_init__(self) -> None:
        if type(self.approval_available) is not bool:
            raise ValueError("approval_available must be a boolean")
        from personai.workspace.workspace_tasks import TASK_ORIGINS
        if self.task_origin not in TASK_ORIGINS:
            raise ValueError("Unsupported task origin")
        from personai.agent.contract import normalize_contract
        object.__setattr__(self, "task_contract", normalize_contract(self.task_contract))
        if self.approved_plan is not None:
            from copy import deepcopy
            if not isinstance(self.approved_plan, dict) or set(self.approved_plan) != {'revision', 'fingerprint', 'content', 'approvedAt'}:
                raise ValueError('Invalid approved plan')
            object.__setattr__(self, 'approved_plan', deepcopy(self.approved_plan))
            if self.strategy != 'single':
                raise ValueError('计划审核当前只支持单助手委托')
        if self.task_contract and self.strategy != "single":
            raise ValueError("任务确认当前只支持单助手委托")
        for name in ("objective", "strategy", "title", "workspace_id", "target_id", "system_prompt", "runtime_kind"):
            value = getattr(self, name)
            if not isinstance(value, str):
                raise ValueError(f"{name} must be a string")
            object.__setattr__(self, name, value.strip())
        if not self.objective:
            raise ValueError("Harness objective must not be empty")
        if self.strategy == "delegation":
            # 旧委派引擎已移除（2026-09-22）；存量规格与外部调用按顺序引擎执行。
            object.__setattr__(self, "strategy", "sequential")
        if self.strategy not in {"single", "sequential"}:
            raise ValueError(f"Unsupported Harness strategy: {self.strategy}")
        if self.runtime_kind not in {"chat_api", "codex_cli"}:
            raise ValueError("Unsupported Harness runtime")
        if self.runtime_kind == "codex_cli" and self.strategy != "single":
            raise ValueError("External Runner currently supports single-agent tasks only")
        if self.file_policy is not None:
            if not isinstance(self.file_policy, dict):
                raise ValueError("Invalid file_policy")
            from copy import deepcopy
            policy = deepcopy(self.file_policy)
            if policy.get("preset") not in {"read-only", "workspace-write"}:
                raise ValueError("External Runner supports read-only or workspace-write mode")
            if policy.get("root") is not None and not isinstance(policy.get("root"), str):
                raise ValueError("Invalid file policy root")
            object.__setattr__(self, "file_policy", policy)
        if not isinstance(self.participant_ids, (tuple, list)):
            raise ValueError("participant_ids must be a list or tuple")
        if any(not isinstance(item, str) or not item.strip() for item in self.participant_ids):
            raise ValueError("participant_ids must contain non-empty strings")
        ids = tuple(item.strip() for item in self.participant_ids)
        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate Harness participants")
        object.__setattr__(self, "participant_ids", ids)
        if self.strategy == "single":
            if ids:
                raise ValueError("single requires target_id and no participant_ids")
            if not self.target_id:
                object.__setattr__(self, "target_id", ASSISTANT_TARGET_ID)
        elif not ids or self.target_id or self.system_prompt:
            raise ValueError("multi-agent runs require participants; target_id/system_prompt are single-only")

    def to_dict(self) -> dict:
        from personai.agent.contract import normalize_contract
        return {
            "schemaVersion": 1,
            "strategy": self.strategy,
            "objective": self.objective,
            "title": self.title or self.objective[:80],
            "workspaceId": self.workspace_id,
            "targetId": self.target_id,
            "participantIds": list(self.participant_ids),
            "systemPrompt": self.system_prompt,
            "runtimeKind": self.runtime_kind,
            "approvalAvailable": self.approval_available,
            "taskOrigin": self.task_origin,
            **({"taskContract": normalize_contract(self.task_contract)} if self.task_contract else {}),
            **({'approvedPlan': self.approved_plan} if self.approved_plan else {}),
            **({'filePolicy': self.file_policy} if self.file_policy else {}),
            **({"assistantId": ASSISTANT_ID} if self.target_id == ASSISTANT_TARGET_ID else {}),
        }


class HarnessController:
    """Reuse AgentHost, session persistence and existing execution engines.

    No background timer, second event history, or separate runtime registry.
    Approvals/tool permissions remain with existing runtime/tool policy.
    Independent evaluation is exposed by HarnessRuntime, separately from execution.
    """

    def __init__(self, *, host: Optional[AgentHost] = None) -> None:
        self._host = host if host is not None else get_agent_host()

    def start(
        self,
        spec: HarnessSpec,
        *,
        runtime_events: Optional[RuntimeEvents] = None,
        collaboration_events: Optional[DiscussionEvents] = None,
    ) -> dict:
        payload = spec.to_dict()
        from personai.agent.planning import claim_execution
        claim_execution(spec.workspace_id, spec.approved_plan,
                        objective=spec.objective, contract=spec.task_contract, consume=False)
        if spec.strategy == "single":
            if collaboration_events is not None:
                raise ValueError("single runs use runtime_events")
            result = self._host.start_agent(
                spec.target_id,
                content=spec.objective,
                system_prompt=spec.system_prompt,
                title=payload["title"],
                workspace_id=spec.workspace_id,
                kind="task",
                mode="default",
                max_tokens=None if spec.target_id == ASSISTANT_TARGET_ID else 800,
                timeout=60.0,
                events=runtime_events,
                harness_spec=payload,
            )
            return {**result, "runId": result["sessionId"]}
        if runtime_events is not None:
            raise ValueError("multi-agent runs use collaboration_events")
        from personai.workspace import members
        from personai.agent import execution as task_execution

        participants = []
        for member_id in spec.participant_ids:
            member = members.get_member(member_id)
            if member is None:
                raise ValueError(f"Unknown Harness participant: {member_id}")
            participants.append(member)
        events = collaboration_events or DiscussionEvents()
        handle = task_execution.run_task_execution(
            spec.objective, participants, events,
            workspace_id=spec.workspace_id, harness_spec=payload,
        )
        return {"runId": handle.session_id, "sessionId": handle.session_id}

    def get_run(self, run_id: str) -> Optional[dict]:
        from personai.agent import session_service as agent_session_service

        return agent_session_service.get_session_detail(run_id)

    def cancel(self, run_id: str) -> dict:
        return self._host.cancel_session(run_id)


class HarnessRuntime:
    """One facade over durable sessions, controls and execution strategies.

    runId is the existing session ID. This object has no timers, event history
    or runtime registry. Execution completion never implies acceptance.
    """

    def __init__(self, *, controller: Optional[HarnessController] = None, route_manager=None) -> None:
        from personai.agent.conversation import ConversationService
        self._controller = controller if controller is not None else HarnessController()
        self._conversation = ConversationService(host=self._controller._host, route_manager=route_manager)

    def start(
        self,
        spec: HarnessSpec,
        *,
        runtime_events: Optional[RuntimeEvents] = None,
        collaboration_events: Optional[DiscussionEvents] = None,
    ) -> dict:
        return self._controller.start(
            spec, runtime_events=runtime_events, collaboration_events=collaboration_events,
        )

    def open_conversation(self, *, channel: str, workspace_id: str = ''):
        """Bind a channel to the same Host used by task execution."""
        from personai.agent.conversation_channel import ConversationChannel
        return ConversationChannel(self._conversation, channel=channel, workspace_id=workspace_id)

    def start_conversation(
        self,
        content: str,
        *,
        channel: str = 'desktop',
        workspace_id: str = '',
        title: str = '',
        client_submit_id: str = '',
        workspace_root: str = '',
        permission_preset: str = '',
        attachments: Optional[list] = None,
    ) -> dict:
        """Start a plain conversation: kind='chat', no task contract.

        Delegation stays on ``start`` so a chat can never pick up acceptance
        criteria, a plan gate or a delivery manifest by accident.
        """
        return self._conversation.start(
            normalize_conversation_input(content, has_attachments=bool(attachments)),
            channel=channel,
            workspace_id=workspace_id, title=title, client_submit_id=client_submit_id,
            workspace_root=workspace_root, permission_preset=permission_preset,
            attachments=attachments,
            pause_on_tool_budget=channel == 'desktop',
        )

    def overview(self, *, recent_limit: int = 60, exclude_conversation_channel: str = '') -> dict:
        from personai.agent import session_service as service

        result = service.session_snapshot(
            recent_limit=recent_limit,
            exclude_conversation_channel=exclude_conversation_channel,
        )
        return {**result, "workspace": service.project_workspace(result["sessions"])}


    def list_runs(
        self, *, status: str = "", kind: str = "",
        include_children: bool = False, limit: int = 50,
        exclude_conversation_channel: str = '',
    ) -> list[dict]:
        from personai.agent import session_service as service

        return service.list_session_cards(
            status=status, kind=kind, include_children=include_children, limit=limit,
            exclude_conversation_channel=exclude_conversation_channel,
        )


    def detail(
        self, run_id: str, *, after_version: int = 0,
        message_limit: int = 100, turn_limit: int = 100,
    ) -> Optional[dict]:
        """Preserve the existing paged desktop detail contract."""
        from personai.agent import session_service as service

        return service.get_session_detail(
            run_id, after_version=after_version,
            message_limit=message_limit, turn_limit=turn_limit,
        )

    def snapshot(self, run_id: str) -> Optional[dict]:
        detail = self.detail(run_id, message_limit=1, turn_limit=1)
        if detail is None:
            return None
        session = detail["session"]
        status = str(session.get("status") or "")
        return {
            "runId": session["id"],
            "sessionId": session["id"],
            "phase": (
                "waiting_for_input"
                if status == "running" and detail["pendingInteractions"] else status
            ),
            "status": status,
            "kind": session.get("kind", ""),
            "title": session.get("title", ""),
            "workspaceId": session.get("workspace_id", ""),
            "participants": detail["participants"],
            "harnessSpec": detail["harnessSpec"],
            "messageCount": detail["counts"]["messages"],
            "latestVersion": detail["paging"]["latestVersion"],
            "cancellable": detail["cancellable"],
            "controllable": detail["controllable"],
            "evaluation": detail["evaluation"],
        }

    def evaluation(self, run_id: str) -> Optional[dict]:
        """Return independent acceptance state without changing execution.

        The record carries ``stale``: True when the run produced new output
        after the verdict, so an old "accepted" never vouches for new work.
        """
        from personai.agent import session_service as service

        return service.get_session_evaluation(run_id)

    def evaluation_history(self, run_id: str) -> list[dict]:
        from personai.agent import session_service as service

        return service.list_session_evaluations(run_id)

    def rework_request(self, run_id: str, *, note: str = "") -> dict:
        """Compose (not create) a follow-up delegation carrying the verdict."""
        from personai.agent import session_service as service

        return service.build_rework_request(run_id, note=note)

    def begin_evaluation(
        self,
        run_id: str,
        *,
        criteria: Optional[list[Any]] = None,
        evaluator_id: str = "",
    ) -> dict:
        from personai.agent import session_service as service

        return service.begin_session_evaluation(
            run_id, criteria=criteria, evaluator_id=evaluator_id,
        )

    def submit_evaluation(
        self,
        run_id: str,
        *,
        status: str,
        results: Optional[list[Any]] = None,
        summary: str = "",
        evaluator_id: Optional[str] = None,
    ) -> dict:
        from personai.agent import session_service as service

        return service.update_session_evaluation(
            run_id,
            status=status,
            results=results,
            summary=summary,
            evaluator_id=evaluator_id,
        )

    def messages(
        self, run_id: str, *, after_version: int = 0, limit: int = 100,
    ) -> Optional[dict]:
        from personai.agent import session_service as service

        return service.get_session_updates(run_id, after_version=after_version, limit=limit)

    def inbox(self, run_id: str, *, limit: int = 100) -> list[dict]:
        """Read queued controls without claiming or acknowledging them."""
        from personai.agent import sessions as agent_sessions

        return agent_sessions.list_session_commands(
            run_id, statuses=("pending", "processing"), limit=limit,
        )

    def tool_executions(self, run_id: str, *, before: int = 0, limit: int = 100) -> dict:
        from personai.agent.tool_evidence import page
        return page(run_id, before=before, limit=limit)

    def delivery_outputs(self, run_id: str):
        from personai.agent.delivery import outputs
        return outputs(run_id)

    def deliveries(self, run_id: str):
        from personai.agent.delivery import list_for_session
        return list_for_session(run_id)

    def submit_delivery(self, run_id: str, title: str, outputs: list):
        from personai.agent.delivery import create
        return create(run_id, title, outputs)

    def review_delivery(self, run_id: str, delivery_id: str, *, revision: int, decision='check', note=''):
        from personai.agent.delivery import review
        return review(run_id, delivery_id, revision=revision, decision=decision, note=note)

    def artifacts(self, run_id: str, *, before: int = 0, limit: int = 50) -> dict:
        from personai.agent.artifacts import page
        return page(run_id, before=before, limit=limit)

    def verify_artifact(self, run_id: str, artifact_id: str) -> dict:
        from personai.agent.artifacts import verify
        return verify(run_id, artifact_id)

    def artifact_content(self, run_id: str, artifact_id: str) -> dict:
        from personai.agent.artifacts import read_text
        return read_text(run_id, artifact_id)

    def artifact_evidence(self, run_id: str, artifact_id: str):
        from personai.agent.artifacts import get
        from personai.agent.tool_evidence import execution
        item = get(run_id, artifact_id)
        return execution(run_id, item['execution_id']) if item else None

    def send(
        self, run_id: str, content: str = "", *, command_type: str = "",
        target: str = "coordinator", agent_id: str = "", client_submit_id: str = "",
        attachments: Optional[list] = None,
    ) -> dict[str, Any]:
        """Dispatch a message or an explicit control (which may have no text).

        Callers retrying a request must reuse its clientSubmitId. Generating a
        new ID intentionally represents a new request, even for identical text.
        Live single-assistant input enters the durable Inbox; terminal input
        starts a follow-up turn through AgentHost.
        """
        from personai.agent import session_service as service, sessions as agent_sessions

        run_id = str(run_id or "").strip()
        submit_id = str(client_submit_id or "").strip() or uuid.uuid4().hex
        command = str(command_type or "").strip().lower()
        if not command:
            session = agent_sessions.get_session(run_id)
            if session is None:
                return {
                    "ok": False, "reason": "session_not_found", "sessionId": run_id,
                    "commandType": "", "clientSubmitId": submit_id,
                }
            if session.get("agent_target_id") or session.get("kind") == "task":
                command = (
                    "append_instruction"
                    if session.get("status") in {"running", "pausing", "paused"}
                    and session.get("runtime_kind") == "chat_api"
                    else "input"
                )
            elif session.get("kind") in {"discussion", "delegation"}:
                command = "append_instruction"
            else:
                return {
                    "ok": False, "reason": "unsupported_session_type", "sessionId": run_id,
                    "commandType": "", "clientSubmitId": submit_id,
                }
        if command in {"cancel", "cancel_session"}:
            result = self.cancel(run_id)
        else:
            result = service.dispatch_session_command(
                run_id, command, content=content, target=target,
                agent_id=agent_id, client_submit_id=submit_id,
                attachments=attachments,
            )
        return {**result, "clientSubmitId": submit_id}

    def cancel(self, run_id: str) -> dict:
        run_id = str(run_id or "").strip()
        return {
            **self._controller.cancel(run_id), "sessionId": run_id, "commandType": "cancel",
        }

    def respond_interaction(
        self, run_id: str, interaction_id: str, decision: str, *,
        content: str = "", client_submit_id: str,
    ) -> dict:
        from personai.agent import session_service as service

        return service.respond_session_interaction(
            run_id, interaction_id, decision,
            content=content, client_submit_id=client_submit_id,
        )

    def delete(self, run_id: str) -> bool:
        from personai.agent import session_service as service

        return service.delete_session(run_id)

    def subscribe(
        self, run_id: Optional[str], callback: Callable[[dict], None], *,
        include_descendants: bool = True, raw: bool = False,
    ) -> Callable[[], None]:
        """Subscribe to room events; raw=True preserves desktop stream events.

        None subscribes to all runs. Callbacks run on the publishing thread;
        UI consumers must marshal them to the GUI thread and unsubscribe at teardown.
        """
        from personai.agent import session_service as service

        if not callable(callback):
            raise TypeError("callback must be callable")
        subscribe = service.subscribe_session_events if raw else service.subscribe_workspace_events
        return subscribe(callback, session_id=run_id, include_descendants=include_descendants)

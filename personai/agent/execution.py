"""Task-based sequential execution engine (crewAI-inspired)."""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

from personai.agent import sessions as agent_sessions
from personai.common import event_bus
from personai.agent.collaboration import ChildRunRegistry, run_member_agent
from personai.agent.host import get_agent_host
from personai.agent.collaboration_sessions import PersistedDiscussionEvents, create_persisted_events
from personai.agent.collaboration_events import (
    DiscussionEvents,
    _finish_command_ids,
    _finish_control_command,
)
from personai.prompts.protocols import build_worker_prompt
from personai.prompts.prompt_builder import build_delivery_system_prompt
from personai.providers.model_config import ModelConfig
from personai.providers.model_service import get_model_service

_log = logging.getLogger(__name__)

_TASK_MAX_TOKENS = 900
_TASK_TIMEOUT = 60.0
_TASK_CONTEXT_CHARS = 1200


@dataclass
class TaskExecution:
    """Task execution context."""
    topic: str
    participants: list[dict]
    events: DiscussionEvents
    session_id: str
    workspace_id: str
    prior_knowledge: str

    _task_results: list[dict]
    _cancelled: threading.Event
    _thread: Optional[threading.Thread]
    _child_runs: ChildRunRegistry = field(default_factory=ChildRunRegistry)
    _control_condition: threading.Condition = field(
        default_factory=threading.Condition,
        repr=False,
    )
    _instructions: list[tuple[str, str, str]] = field(default_factory=list)
    _pending_retries: list[tuple[str, str]] = field(default_factory=list)
    _pause_command_ids: list[str] = field(default_factory=list)
    _resume_command_ids: list[str] = field(default_factory=list)
    _reconverge_command_ids: list[str] = field(default_factory=list)
    _pause_requested: bool = False
    _force_aggregate: bool = False

    def cancel(self) -> None:
        self._cancelled.set()
        self._child_runs.cancel_all()
        with self._control_condition:
            self._control_condition.notify_all()

    def notify_control(self, _command: dict) -> dict:
        if self._cancelled.is_set():
            return {"ok": False, "reason": "session_cancelled"}
        with self._control_condition:
            self._control_condition.notify_all()
        return {"ok": True, "reason": "accepted"}


def run_task_execution(
    topic: str,
    participants: list[dict],
    events: DiscussionEvents,
    *,
    workspace_id: str = "",
    session_id: str = "",
    prior_knowledge: str = "",
    harness_spec: Optional[dict] = None,
) -> TaskExecution:
    """启动顺序任务执行，返回句柄。"""
    if not str(topic or "").strip() or not participants:
        raise ValueError("Task execution requires a topic and participants")
    if isinstance(events, PersistedDiscussionEvents):
        if session_id and session_id != events.session_id:
            raise ValueError("Session does not match persisted events")
        session_id = events.session_id
    elif session_id:
        raise ValueError("An existing session requires its persisted event wrapper")
    else:
        events, session_id = create_persisted_events(
            topic=topic, participants=participants, events=events,
            kind="discussion", workspace_id=workspace_id, harness_spec=harness_spec,
        )
    exec_ctx = TaskExecution(
        topic=topic,
        participants=participants,
        events=events,
        session_id=session_id,
        workspace_id=workspace_id,
        prior_knowledge=prior_knowledge,
        _task_results=[],
        _cancelled=threading.Event(),
        _thread=None,
    )

    thread = threading.Thread(
        target=_run_sequential,
        args=(exec_ctx,),
        daemon=True,
        name=f"TaskExec-{exec_ctx.session_id}",
    )
    exec_ctx._thread = thread
    try:
        if session_id:
            get_agent_host().register_runtime(
                session_id,
                cancel=exec_ctx.cancel,
                control=exec_ctx.notify_control,
            )
        thread.start()
    except Exception as exc:
        try:
            if events.on_error:
                events.on_error(str(exc))
        finally:
            if events.on_finished:
                events.on_finished()
        raise

    return exec_ctx


def cancel(exec_ctx: TaskExecution) -> None:
    """取消执行。"""
    exec_ctx.cancel()


def _run_sequential(exec_ctx: TaskExecution) -> None:
    """后台线程：顺序执行所有任务。"""
    try:
        from personai.providers.model_config import resolve_model_config
        default_cfg = resolve_model_config()

        members_by_id = {
            str(member.get("id") or ""): member
            for member in exec_ctx.participants
        }
        for member in exec_ctx.participants:
            if not _control_checkpoint(exec_ctx) or exec_ctx._force_aggregate:
                break

            result = _execute_task(exec_ctx, member, default_cfg)
            if result is None:
                # Do not summarize partial success after a failed/cancelled step.
                break
            exec_ctx._task_results.append({
                "agent": member.get("name", ""),
                "output": result,
            })

        # Commands can arrive while the last participant runs. Consume them
        # before deciding whether the retry queue is empty.
        if not _control_checkpoint(exec_ctx):
            return
        while not exec_ctx._cancelled.is_set() and exec_ctx._pending_retries:
            if not _control_checkpoint(exec_ctx):
                break
            member_id, command_id = exec_ctx._pending_retries.pop(0)
            member = members_by_id.get(member_id)
            if member is None:
                _finish_control_command(
                    command_id, status="failed", error="agent_not_found",
                )
                continue
            if command_id:
                event_bus.publish(
                    "discussion.agent.retrying",
                    {
                        "sessionId": exec_ctx.session_id,
                        "commandId": command_id,
                        "agentId": member_id,
                    },
                    source="task_execution",
                )
            result = _execute_task(exec_ctx, member, default_cfg)
            if result is None:
                _finish_control_command(
                    command_id,
                    status="cancelled" if exec_ctx._cancelled.is_set() else "failed",
                    error=(
                        "session_cancelled"
                        if exec_ctx._cancelled.is_set()
                        else "agent_retry_failed"
                    ),
                )
                continue
            exec_ctx._task_results.append({
                "agent": member.get("name", ""),
                "output": result,
            })
            if command_id:
                _finish_control_command(
                    command_id,
                    result={"agentId": member_id, "status": "completed"},
                )

        if not _control_checkpoint(exec_ctx):
            return
        if (
            not exec_ctx._cancelled.is_set()
            and (
                exec_ctx._force_aggregate
                or len(exec_ctx._task_results) >= len(exec_ctx.participants)
            )
        ):
            if exec_ctx._reconverge_command_ids:
                event_bus.publish("discussion.reconverging", {
                    "sessionId": exec_ctx.session_id,
                    "commandIds": list(exec_ctx._reconverge_command_ids),
                }, source="task_execution")
            _summarize_tasks(exec_ctx, default_cfg)

    except Exception as e:
        _log.exception(f"Task execution fatal error: {e}")
        if not exec_ctx._cancelled.is_set() and exec_ctx.events.on_error:
            exec_ctx.events.on_error(f"执行失败：{e}")

    finally:
        if exec_ctx.session_id:
            current = agent_sessions.get_session(exec_ctx.session_id) or {}
            if exec_ctx._cancelled.is_set():
                agent_sessions.fail_active_session_commands(
                    exec_ctx.session_id,
                    status="cancelled",
                    error="session_cancelled",
                )
            elif str(current.get("status") or "") == "failed":
                agent_sessions.fail_active_session_commands(
                    exec_ctx.session_id,
                    status="failed",
                    error="session_failed",
                )
        if exec_ctx.events.on_finished:
            exec_ctx.events.on_finished()


def _task_system_prompt(
    member: dict,
    topic: str,
    prior_context: str,
    prior_knowledge: str,
    session_id: str,
    all_participants: list[dict],
) -> str:
    """构建任务执行的 system prompt。"""
    assignment = (
        f"你的任务：{topic}\n\n"
        f"工作要求：\n"
        f"- 完整完成任务，不是只说一两句\n"
        f"- 需要调工具就调（search_study、read_file、web_search 等）\n"
        f"- 把任务做完，不要留半截\n"
    )
    if prior_context:
        assignment += f"\n\n前序任务的产出：\n{prior_context}\n\n请在此基础上完成你的任务。"

    output_contract = (
        "输出完整的任务结果。\n"
        "如果查教材，把定义、公式、例题都查齐。\n"
        "如果验算，把步骤写完整。\n"
        "如果讲解，把来龙去脉说清楚。\n"
        "保留教材引用（文件路径:行号）。"
    )

    peers = ", ".join(p.get("name", "") for p in all_participants if p.get("id") != member.get("id"))

    return build_worker_prompt(
        session_kind="task_execution",
        agent_name=member.get("name", "帮手"),
        work_profile=member.get("description", ""),
        objective=topic,
        peers=peers or "无",
        assignment=assignment,
        output_contract=output_contract,
        session_id=session_id,
        prior_knowledge=prior_knowledge,
    )


def _task_user_prompt(topic: str, prior_context: str) -> str:
    """构建用户消息。"""
    if prior_context:
        return f"任务：{topic}\n\n前序产出：\n{prior_context}\n\n现在完整完成你的任务。"
    return f"任务：{topic}\n\n现在完整完成这个任务。"


def _execute_task(
    exec_ctx: TaskExecution,
    member: dict,
    default_cfg: ModelConfig,
) -> Optional[str]:
    """执行单个帮手的任务。"""
    if exec_ctx._cancelled.is_set():
        return None

    ev = exec_ctx.events
    member_name = member.get("name", "")
    member_id = member.get("id", "")

    if ev.on_speaker_start:
        ev.on_speaker_start(member_id, member_name)

    # 前序任务的输出（截断）
    prior_context = ""
    if exec_ctx._task_results:
        last_output = exec_ctx._task_results[-1]["output"]
        prior_context = last_output[:_TASK_CONTEXT_CHARS]
        if len(last_output) > _TASK_CONTEXT_CHARS:
            prior_context += "..."

    # 构建 prompt
    system_prompt = _task_system_prompt(
        member,
        exec_ctx.topic,
        prior_context,
        exec_ctx.prior_knowledge,
        exec_ctx.session_id,
        exec_ctx.participants,
    )
    user_prompt = _task_user_prompt(exec_ctx.topic, prior_context)
    instruction_context = _instruction_context(exec_ctx, target=str(member_id))
    if instruction_context:
        user_prompt += "\n\n" + instruction_context

    try:
        started = time.perf_counter()
        outcome = run_member_agent(
            member,
            system_prompt=system_prompt,
            user_content=user_prompt,
            max_tokens=_TASK_MAX_TOKENS,
            timeout=_TASK_TIMEOUT,
            workspace_id=exec_ctx.workspace_id,
            mode="task_execution",
            parent_session_id=exec_ctx.session_id,
            parent_turn_id=(
                ev.active_turn_id(member_id)
                if isinstance(ev, PersistedDiscussionEvents) else ""
            ),
            should_stop=exec_ctx._cancelled.is_set,
            registry=exec_ctx._child_runs,
            on_delta=(lambda text: ev.on_delta(member_id, text)) if ev.on_delta else None,
        )

        if exec_ctx._cancelled.is_set():
            return None
        if outcome.status != "completed":
            raise RuntimeError(outcome.error or "Agent execution failed")

        full_text = outcome.text
        elapsed = time.perf_counter() - started

        if ev.on_speaker_done:
            ev.on_speaker_done(member_id, full_text)
        if ev.on_timing:
            ev.on_timing(f"{member_name}任务执行", elapsed)

        return full_text

    except Exception as e:
        _log.warning(f"Task execution failed for {member_name}: {e}")
        if not exec_ctx._cancelled.is_set() and ev.on_error:
            ev.on_error(f"{member_name}任务执行失败：{e}")
        return None


def _summarize_tasks(
    exec_ctx: TaskExecution,
    default_cfg: ModelConfig,
) -> None:
    """汇总所有任务结果，生成最终交付。"""
    if exec_ctx._cancelled.is_set():
        return

    ev = exec_ctx.events

    # 构建汇总提示词
    task_outputs = []
    for i, result in enumerate(exec_ctx._task_results, 1):
        agent_name = result["agent"]
        output = result["output"]
        clipped = output[:1500] + "..." if len(output) > 1500 else output
        task_outputs.append(f"任务 {i}（{agent_name}）：\n{clipped}")

    context_block = "\n\n".join(task_outputs)
    prior_knowledge_block = (
        f"前序上下文：\n{exec_ctx.prior_knowledge}\n\n"
        if exec_ctx.prior_knowledge
        else ""
    )

    system_prompt = build_delivery_system_prompt(
        topic=exec_ctx.topic,
        delivery_kind="task_execution",
        session_id=exec_ctx.session_id,
        prior_knowledge=prior_knowledge_block + context_block,
        output_contract=(
            "汇总所有帮手的任务结果，生成完整、连贯、面向用户的最终答案。\n"
            "保留教材引用（文件路径:行号）。\n"
            "整合多个帮手的产出，不要简单拼接。\n"
            "输出直接面向用户，不要说「根据以上任务结果」之类的元话语。"
        ),
    )

    user_prompt = "现在汇总所有任务结果，生成最终答案。"
    instruction_context = _instruction_context(exec_ctx)
    if instruction_context:
        user_prompt += "\n\n" + instruction_context

    try:
        from personai.metrics.usage import usage_source

        started = time.perf_counter()
        with usage_source("task", str(getattr(exec_ctx, "session_id", "") or "")):
            summary = get_model_service().complete_chat(
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                config=default_cfg,
                max_tokens=900,
                timeout=30.0,
                should_stop=exec_ctx._cancelled.is_set,
            )
        elapsed = time.perf_counter() - started

        if exec_ctx._cancelled.is_set():
            return
        if ev.on_summary:
            ev.on_summary(summary)
        _finish_command_ids(exec_ctx._reconverge_command_ids, result={"status": "completed"})
        if ev.on_timing:
            ev.on_timing("汇总", elapsed)

    except Exception as e:
        _log.warning(f"Summarization failed: {e}")
        _finish_command_ids(exec_ctx._reconverge_command_ids, status="failed", error="summary_failed")
        if not exec_ctx._cancelled.is_set() and ev.on_error:
            ev.on_error(f"汇总失败：{e}")


def _instruction_context(
    exec_ctx: TaskExecution,
    *,
    target: str = "coordinator",
) -> str:
    relevant = [
        item
        for item in exec_ctx._instructions
        if target == "coordinator"
        or item[1] in {"all", "coordinator", target}
    ]
    if not relevant:
        return ""
    lines = []
    for _command_id, instruction_target, content in relevant[-8:]:
        label = (
            "协调器"
            if instruction_target == "coordinator"
            else "所有帮手"
            if instruction_target == "all"
            else instruction_target
        )
        lines.append(f"- 发给{label}：{content[:600]}")
    return "用户在执行中追加的要求：\n" + "\n".join(lines)


def _apply_control_commands(exec_ctx: TaskExecution) -> None:
    """Claim and apply queued commands; called only by the worker thread."""
    if not exec_ctx.session_id:
        return
    try:
        commands = agent_sessions.claim_session_commands(exec_ctx.session_id)
    except Exception as exc:  # noqa: BLE001
        _log.warning(f"控制命令读取失败: {exc}")
        return
    # Keep participant order stable when an instruction targets every agent.
    participant_ids = [
        str(item.get("id") or "") for item in exec_ctx.participants
    ]
    member_ids = set(participant_ids)
    for command in commands:
        command_id = str(command.get("id") or "")
        command_type = str(command.get("command_type") or "")
        target = str(command.get("target_agent_id") or "")
        try:
            if command_type == "append_instruction":
                content = str(command.get("content") or "").strip()
                if not content:
                    raise ValueError("instruction_empty")
                message = agent_sessions.append_message(
                    exec_ctx.session_id,
                    role="user",
                    kind="instruction",
                    content=content,
                    agent_id=target,
                )
                if message is None:
                    raise RuntimeError("instruction_persistence_failed")
                exec_ctx._instructions.append(
                    (command_id, target or "coordinator", content)
                )
                if target == "all":
                    exec_ctx._pending_retries.extend(
                        (item, "") for item in participant_ids if item
                    )
                elif target in member_ids:
                    exec_ctx._pending_retries.append((target, ""))
                _finish_control_command(
                    command_id,
                    result={
                        "target": target or "coordinator",
                        "messageId": str(message.get("id") or ""),
                        "messageVersion": int(message.get("version") or 0),
                    },
                )
                event_bus.publish(
                    "discussion.instruction.applied",
                    {
                        "sessionId": exec_ctx.session_id,
                        "commandId": command_id,
                        "target": target or "coordinator",
                        "message": message,
                    },
                    source="task_execution",
                )
            elif command_type == "pause":
                exec_ctx._pause_requested = True
                exec_ctx._pause_command_ids.append(command_id)
            elif command_type == "resume":
                exec_ctx._pause_requested = False
                exec_ctx._resume_command_ids.append(command_id)
            elif command_type == "retry_agent":
                if target not in member_ids:
                    raise ValueError("agent_not_found")
                exec_ctx._pending_retries.append((target, command_id))
            elif command_type == "reconverge":
                if not exec_ctx._task_results:
                    _finish_control_command(
                        command_id,
                        status="failed",
                        error="no_results_to_aggregate",
                    )
                else:
                    exec_ctx._force_aggregate = True
                    exec_ctx._reconverge_command_ids.append(command_id)
            else:
                raise ValueError("unsupported_command")
        except ValueError as exc:
            _finish_control_command(command_id, status="failed", error=str(exc))
        except Exception:  # noqa: BLE001
            _finish_control_command(
                command_id, status="failed", error="command_apply_failed"
            )


def _control_checkpoint(exec_ctx: TaskExecution) -> bool:
    """Pause at a worker boundary and wake when a resume command arrives."""
    if not exec_ctx.session_id:
        return not exec_ctx._cancelled.is_set()
    _apply_control_commands(exec_ctx)
    if exec_ctx._cancelled.is_set():
        return False
    if not exec_ctx._pause_requested:
        if exec_ctx._pause_command_ids:
            _finish_command_ids(
                exec_ctx._pause_command_ids,
                result={"status": "superseded_by_resume"},
            )
        if exec_ctx._resume_command_ids:
            agent_sessions.set_session_status(exec_ctx.session_id, "running")
            _finish_command_ids(
                exec_ctx._resume_command_ids,
                result={"status": "running"},
            )
            event_bus.publish(
                "discussion.resumed",
                {"sessionId": exec_ctx.session_id, "status": "running"},
                source="task_execution",
            )
        return True
    if agent_sessions.set_session_status(exec_ctx.session_id, "paused") is None:
        _finish_command_ids(
            exec_ctx._pause_command_ids, result={"status": "missing"}
        )
        return False
    _finish_command_ids(
        exec_ctx._pause_command_ids, result={"status": "paused"}
    )
    event_bus.publish(
        "discussion.paused",
        {"sessionId": exec_ctx.session_id, "status": "paused"},
        source="task_execution",
    )
    while exec_ctx._pause_requested and not exec_ctx._cancelled.is_set():
        with exec_ctx._control_condition:
            exec_ctx._control_condition.wait(timeout=0.5)
        _apply_control_commands(exec_ctx)
    if exec_ctx._cancelled.is_set():
        return False
    agent_sessions.set_session_status(exec_ctx.session_id, "running")
    _finish_command_ids(
        exec_ctx._resume_command_ids,
        result={"status": "running"},
    )
    event_bus.publish(
        "discussion.resumed",
        {"sessionId": exec_ctx.session_id, "status": "running"},
        source="task_execution",
    )
    return True

"""Task-based sequential execution engine (crewAI-inspired)."""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

from .agent_collaboration import run_member_agent
from .collaboration_events import DiscussionEvents
from .prompt_protocols import build_worker_prompt
from .prompt_builder import build_delivery_system_prompt
from .provider_client import ModelConfig, complete_chat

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


def run_task_execution(
    topic: str,
    participants: list[dict],
    events: DiscussionEvents,
    *,
    workspace_id: str = "",
    session_id: str = "",
    prior_knowledge: str = "",
) -> TaskExecution:
    """启动顺序任务执行，返回句柄。"""
    exec_ctx = TaskExecution(
        topic=topic,
        participants=participants,
        events=events,
        session_id=session_id or f"task_{int(time.time() * 1000)}",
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
    thread.start()

    return exec_ctx


def cancel(exec_ctx: TaskExecution) -> None:
    """取消执行。"""
    exec_ctx._cancelled.set()


def _run_sequential(exec_ctx: TaskExecution) -> None:
    """后台线程：顺序执行所有任务。"""
    try:
        from .provider_client import resolve_model_config
        default_cfg = resolve_model_config()

        for idx, member in enumerate(exec_ctx.participants):
            if exec_ctx._cancelled.is_set():
                break

            result = _execute_task(exec_ctx, member, default_cfg)
            if result is not None:
                exec_ctx._task_results.append({
                    "agent": member.get("name", ""),
                    "output": result,
                })

        if not exec_ctx._cancelled.is_set() and exec_ctx._task_results:
            _summarize_tasks(exec_ctx, default_cfg)

    except Exception as e:
        _log.exception(f"Task execution fatal error: {e}")
        if exec_ctx.events.on_error:
            exec_ctx.events.on_error(f"执行失败：{e}")

    finally:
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
        )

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
        if ev.on_error:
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

    try:
        started = time.perf_counter()
        summary = complete_chat(
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            config=default_cfg,
            max_tokens=900,
            timeout=30.0,
        )
        elapsed = time.perf_counter() - started

        if ev.on_summary:
            ev.on_summary(summary)
        if ev.on_timing:
            ev.on_timing("汇总", elapsed)

    except Exception as e:
        _log.warning(f"Summarization failed: {e}")
        if ev.on_error:
            ev.on_error(f"汇总失败：{e}")

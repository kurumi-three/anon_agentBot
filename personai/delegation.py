"""多帮手委托编排（协调器拆解 + 帮手执行 + 汇总）。

与多视角协作（discussion.py）并列的另一种 multi-agent 范式：
**分工干活**，而不是给每个 AI 塑造独立人格。

链路：
  用户写委托
    → 协调器把委托拆成一串子任务，每个指派给一个帮手
    → 依次让被指派的帮手带着「整体委托 + 它的子任务 + 已完成结果」执行（流式）
    → 协调器汇总所有帮手的产出，给出最终交付物

与 discussion.py 共用 DiscussionEvents 回调接口，所以 UI 几乎零改动：
  - on_moderator     → 协调器的计划/步骤旁白
  - on_speaker_*      → 某个帮手执行其子任务
  - on_summary        → 最终汇总交付物

设计要点（与协作引擎一致）：
- 纯后台线程，所有产出走回调，绝不阻塞。
- 每个帮手作为 AgentTarget 由 AgentHost 启动独立子 Session；Provider 由 RuntimeAdapter 解析。
- 协调器拆解走非流式 + JSON 解析，解析失败兜底成「每个帮手各处理一份」。
- 硬性封顶 max_steps，防计划过长烧 token。可 cancel()。

底座对所有帮手一视同仁，这里不出现任何具体领域名词。
"""
from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from . import agent_sessions, event_bus, member_profiles, prompt_protocols
from .agent_collaboration import ChildRunRegistry, run_member_agent
from .collaboration_events import (
    DiscussionEvents,
    _finish_command_ids,
    _finish_control_command,
)
from .prompt_builder import build_delivery_system_prompt
from .provider_client import (
    ModelConfig,
    complete_chat,
    resolve_model_config,
)

from .log import get_logger

_log = get_logger("delegation")

# 一个任务最多拆几个子步骤，防计划失控。
DEFAULT_MAX_STEPS = 4
_WORK_TIMEOUT = 60.0
_PLAN_TIMEOUT = 20.0
_MAX_PERSONA_CHARS = 180
_MAX_PRIOR_RESULT_CHARS = 700
_MAX_AGGREGATE_RESULT_CHARS = 900
_PLAN_MAX_TOKENS = 600
_WORK_MAX_TOKENS = 900
_AGGREGATE_MAX_TOKENS = 1200


@dataclass
class _Step:
    member_id: str
    member_name: str
    task: str
    result: str = ""
    status: str = "completed"


@dataclass
class _ControlInstruction:
    command_id: str
    target: str
    content: str


@dataclass
class Delegation:
    """一次委托分工的运行态。由 run_delegation 创建并驱动。"""

    task: str
    workers: list[dict]                       # 选中的帮手（含结构化工作配置）
    events: DiscussionEvents
    max_steps: int = DEFAULT_MAX_STEPS
    mode: str = "default"
    session_id: str = ""
    workspace_id: str = ""
    prior_knowledge: str = ""                 # 历史决策卡注入文本(空=无相关决策)
    _cancelled: threading.Event = field(default_factory=threading.Event)
    _child_runs: ChildRunRegistry = field(default_factory=ChildRunRegistry)
    _control_condition: threading.Condition = field(
        default_factory=threading.Condition,
        repr=False,
    )
    _instructions: list[_ControlInstruction] = field(default_factory=list)
    _pending_retries: list[tuple[str, str]] = field(default_factory=list)
    _pause_command_ids: list[str] = field(default_factory=list)
    _resume_command_ids: list[str] = field(default_factory=list)
    _reconverge_command_ids: list[str] = field(default_factory=list)
    _pause_requested: bool = False
    _force_aggregate: bool = False

    def __post_init__(self) -> None:
        self.mode = "default"

    def cancel(self) -> None:
        self._cancelled.set()
        self._child_runs.cancel_all()
        with self._control_condition:
            self._control_condition.notify_all()

    def notify_control(self, _command: dict[str, Any]) -> dict:
        if self._cancelled.is_set():
            return {"ok": False, "reason": "session_cancelled"}
        with self._control_condition:
            self._control_condition.notify_all()
        return {"ok": True, "reason": "accepted"}


# ---------- 提示词 ----------

def _clip_text(text: str, limit: int) -> str:
    value = " ".join((text or "").split())
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 3)] + "..."


def _instruction_context(deleg: Delegation, *, target: str = "coordinator") -> str:
    relevant: list[_ControlInstruction] = []
    for instruction in deleg._instructions:
        if target == "coordinator":
            relevant.append(instruction)
        elif instruction.target in {"all", "coordinator", target}:
            relevant.append(instruction)
    if not relevant:
        return ""
    lines = []
    for instruction in relevant[-8:]:
        target_label = (
            "协调器"
            if instruction.target == "coordinator"
            else "所有帮手"
            if instruction.target == "all"
            else instruction.target
        )
        lines.append(
            f"- 发给{target_label}：{_clip_text(instruction.content, 600)}"
        )
    return "用户在执行中追加的要求：\n" + "\n".join(lines)


def _workers_roster(workers: list[dict]) -> str:
    lines = []
    for w in workers:
        summary = member_profiles.member_roster_summary(
            w,
            fallback="通用帮手，按目标和约束完成委托",
            limit=_MAX_PERSONA_CHARS,
        )
        lines.append(f'- {w["name"]}（id={w["id"]}）：{summary}')
    return "\n".join(lines)




def _orchestrator_system(
    workers: list[dict],
    max_steps: int,
    prior: str = "",
    session_id: str = "",
) -> str:
    return prompt_protocols.build_coordinator_prompt(
        session_kind="delegation",
        session_id=session_id,
        objective="快速把委托拆成少量可执行步骤，并分配给合适能力帮手。",
        roster=_workers_roster(workers),
        limits=f"最多 {max_steps} 步；优先规划 2-4 步。",
        phase_rules=(
            "每步只分配给一名 Agent；子任务必须具体、短且可直接执行；"
            "不必使用全部 Agent。"
        ),
        prior_knowledge=prior,
        response_contract=(
            "只输出 JSON，不要多余文字："
            '{"plan":[{"member":"<帮手id>","task":"<具体子任务>"}],'
            '"reason":"<20字以内>"}'
        ),
    )


def _orchestrator_user(task: str) -> str:
    return f"委托：{task}\n\n请把它拆成有序子任务并指派，只输出那个 JSON 对象。"


def _worker_system(
    member: dict,
    task: str,
    prior: str = "",
    session_id: str = "",
    peers: Optional[list[dict]] = None,
) -> str:
    work_profile = member_profiles.member_work_prompt(
        member,
        fallback="按目标和约束完成分配的工作",
        description_limit=_MAX_PERSONA_CHARS,
        instructions_limit=900,
        conditions_limit=300,
    )
    peer_names = "、".join(
        str(item.get("name") or item.get("id") or "")
        for item in peers or []
        if str(item.get("id") or "") != str(member.get("id") or "")
    )
    return prompt_protocols.build_worker_prompt(
        session_kind="delegation",
        session_id=session_id,
        agent_name=str(member.get("name") or "能力帮手"),
        work_profile=work_profile,
        objective=task,
        peers=peer_names or "（暂无）",
        assignment="执行协调器分配的当前子任务，并交付可直接使用的产出。",
        prior_knowledge=prior,
        output_contract=(
            "只完成当前子任务，不替其它 Agent 做后续步骤。直接给可用产出，"
            "少解释过程；默认 300-600 字，代码或清单按必要长度输出。"
        ),
    )


def _worker_user(
    step: _Step,
    done: list[_Step],
    instructions: str = "",
) -> str:
    if done:
        prior = "\n\n".join(
            f"【{d.member_name} 完成的「{d.task}」】\n{_clip_text(d.result, _MAX_PRIOR_RESULT_CHARS)}"
            for d in done
        )
        context = "前面已完成的步骤：\n" + prior + "\n\n"
    else:
        context = ""
    instruction_block = f"\n\n{instructions}" if instructions else ""
    return (
        context
        + f"你的子任务：{step.task}\n\n现在开始执行。"
        + instruction_block
    )


def _aggregator_system(
    task: str,
    prior: str = "",
    session_id: str = "",
) -> str:
    output_contract = (
        "直接给最终结果，不复述内部过程；有冲突或缺口时做取舍并简短指出；"
        "结构清晰，可直接使用。"
    )
    if session_id or prior:
        return build_delivery_system_prompt(
            task,
            "delegation",
            session_id=session_id,
            prior_knowledge=prior,
            output_contract=output_contract,
        )
    return (
        build_delivery_system_prompt(
            task,
            "delegation",
        )
        + "\n\n"
        + output_contract
    )


# ---------- 计划解析 ----------

def _parse_plan(raw: str, worker_ids: set[str], max_steps: int) -> Optional[list[dict]]:
    """从协调器输出解析出 plan（[{member, task}]）。失败返回 None。"""
    if not raw:
        return None
    m = re.search(r"\{.*\}", raw, re.DOTALL)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    plan = obj.get("plan")
    if not isinstance(plan, list) or not plan:
        return None
    out: list[dict] = []
    for step in plan[:max_steps]:
        if not isinstance(step, dict):
            continue
        member = str(step.get("member", "")).strip()
        task = str(step.get("task", "")).strip()
        if member in worker_ids and task:
            out.append({"member": member, "task": task})
    return out or None


def _plan_reason(raw: str) -> str:
    m = re.search(r"\{.*\}", raw or "", re.DOTALL)
    if m:
        try:
            obj = json.loads(m.group(0))
            r = obj.get("reason")
            if isinstance(r, str) and r.strip():
                return r.strip()
        except json.JSONDecodeError:
            pass
    return ""


def _emit_timing(ev: DiscussionEvents, label: str, started_at: float) -> None:
    if ev.on_timing:
        ev.on_timing(label, max(0.0, time.perf_counter() - started_at))


def _apply_control_commands(deleg: Delegation) -> None:
    if not deleg.session_id:
        return
    try:
        commands = agent_sessions.claim_session_commands(deleg.session_id)
    except Exception as exc:  # noqa: BLE001
        _log.warning(f"控制命令读取失败: {exc}")
        return
    worker_ids = [str(item.get("id") or "") for item in deleg.workers]
    worker_id_set = set(worker_ids)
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
                    deleg.session_id,
                    role="user",
                    kind="instruction",
                    content=content,
                    agent_id=target,
                )
                if message is None:
                    raise RuntimeError("instruction_persistence_failed")
                deleg._instructions.append(
                    _ControlInstruction(
                        command_id,
                        target or "coordinator",
                        content,
                    )
                )
                if target == "all":
                    deleg._pending_retries.extend(
                        (worker_id, "") for worker_id in worker_ids
                    )
                elif target in worker_id_set:
                    deleg._pending_retries.append((target, ""))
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
                        "sessionId": deleg.session_id,
                        "commandId": command_id,
                        "target": target or "coordinator",
                        "message": message,
                    },
                    source="delegation",
                )
            elif command_type == "pause":
                deleg._pause_requested = True
                deleg._pause_command_ids.append(command_id)
            elif command_type == "resume":
                deleg._pause_requested = False
                deleg._resume_command_ids.append(command_id)
            elif command_type == "retry_agent":
                if target not in worker_id_set:
                    raise ValueError("agent_not_found")
                deleg._pending_retries.append((target, command_id))
            elif command_type == "reconverge":
                deleg._force_aggregate = True
                deleg._reconverge_command_ids.append(command_id)
            else:
                raise ValueError("unsupported_command")
        except ValueError as exc:
            _finish_control_command(
                command_id,
                status="failed",
                error=str(exc),
            )
        except Exception:  # noqa: BLE001
            _finish_control_command(
                command_id,
                status="failed",
                error="command_apply_failed",
            )


def _control_checkpoint(deleg: Delegation) -> bool:
    if not deleg.session_id:
        return not deleg._cancelled.is_set()
    _apply_control_commands(deleg)
    if deleg._cancelled.is_set():
        return False
    if not deleg._pause_requested:
        if deleg._pause_command_ids:
            _finish_command_ids(
                deleg._pause_command_ids,
                result={"status": "superseded_by_resume"},
            )
        if deleg._resume_command_ids:
            agent_sessions.set_session_status(deleg.session_id, "running")
            _finish_command_ids(
                deleg._resume_command_ids,
                result={"status": "running"},
            )
            event_bus.publish(
                "discussion.resumed",
                {"sessionId": deleg.session_id, "status": "running"},
                source="delegation",
            )
        return True

    session = agent_sessions.set_session_status(deleg.session_id, "paused")
    if session is None:
        for command_id in list(deleg._pause_command_ids):
            _finish_control_command(
                command_id,
                status="failed",
                error="session_not_found",
            )
        deleg._pause_command_ids.clear()
        return False
    _finish_command_ids(
        deleg._pause_command_ids,
        result={"status": "paused"},
    )
    event_bus.publish(
        "discussion.paused",
        {"sessionId": deleg.session_id, "status": "paused"},
        source="delegation",
    )
    while deleg._pause_requested and not deleg._cancelled.is_set():
        with deleg._control_condition:
            deleg._control_condition.wait(timeout=0.5)
        _apply_control_commands(deleg)
    if deleg._cancelled.is_set():
        return False
    agent_sessions.set_session_status(deleg.session_id, "running")
    _finish_command_ids(
        deleg._resume_command_ids,
        result={"status": "running"},
    )
    event_bus.publish(
        "discussion.resumed",
        {"sessionId": deleg.session_id, "status": "running"},
        source="delegation",
    )
    return True


# ---------- 编排主流程 ----------

def _run(deleg: Delegation) -> None:
    total_started = time.perf_counter()
    ev = deleg.events
    workers = deleg.workers
    wid_set = {w["id"] for w in workers}
    wid_to_member = {w["id"]: w for w in workers}

    try:
        try:
            default_cfg = resolve_model_config(deleg.mode)
        except Exception as e:  # noqa: BLE001
            if ev.on_error:
                ev.on_error(f"没有可用的模型配置：{e}")
            return

        # —— 1) 协调器拆解 ——
        plan = _make_plan(deleg, default_cfg, wid_set)
        if deleg._cancelled.is_set():
            return

        if not plan:
            # 兜底：给每个帮手派整委托的一份子工作。
            plan = [{"member": w["id"], "task": deleg.task} for w in workers]

        # —— 2) 依次执行，并在每个安全检查点优先消费用户控制 ——
        done: list[_Step] = []
        plan_index = 0
        while not deleg._cancelled.is_set():
            if not _control_checkpoint(deleg):
                break

            # 用户点名补充/重试的工作优先于自动计划与重新收敛。
            if deleg._pending_retries:
                member_id, command_id = deleg._pending_retries.pop(0)
                member = wid_to_member.get(member_id)
                if member is None:
                    _finish_control_command(
                        command_id,
                        status="failed",
                        error="agent_not_found",
                    )
                    continue
                previous = next(
                    (
                        candidate
                        for candidate in reversed(done)
                        if candidate.member_id == member_id
                    ),
                    None,
                )
                retry_task = previous.task if previous is not None else deleg.task
                step = _Step(member["id"], member["name"], retry_task)
                if command_id:
                    event_bus.publish(
                        "discussion.agent.retrying",
                        {
                            "sessionId": deleg.session_id,
                            "commandId": command_id,
                            "agentId": member_id,
                        },
                        source="delegation",
                    )
                completed_step = _execute(deleg, member, step, done)
                if completed_step is None:
                    _finish_control_command(
                        command_id,
                        status="cancelled",
                        error="session_cancelled",
                    )
                    continue
                done.append(completed_step)
                if command_id:
                    if completed_step.status == "completed":
                        _finish_control_command(
                            command_id,
                            result={
                                "agentId": member_id,
                                "status": completed_step.status,
                            },
                        )
                    else:
                        _finish_control_command(
                            command_id,
                            status="failed",
                            result={
                                "agentId": member_id,
                                "status": completed_step.status,
                            },
                            error="agent_retry_failed",
                        )
                continue

            if deleg._force_aggregate or plan_index >= len(plan):
                break

            item = plan[plan_index]
            plan_index += 1
            member = wid_to_member.get(item["member"])
            if member is None:
                continue
            step = _Step(member["id"], member["name"], item["task"])
            completed_step = _execute(deleg, member, step, done)
            if completed_step is not None:
                done.append(completed_step)

        # —— 3) 汇总交付 ——
        if not deleg._cancelled.is_set():
            if deleg._reconverge_command_ids:
                event_bus.publish(
                    "discussion.reconverging",
                    {
                        "sessionId": deleg.session_id,
                        "commandIds": list(deleg._reconverge_command_ids),
                    },
                    source="delegation",
                )
            _aggregate(deleg, done, default_cfg)
            latest_version = (
                agent_sessions.message_stats(deleg.session_id)["latestVersion"]
                if deleg.session_id
                else 0
            )
            _finish_command_ids(
                deleg._reconverge_command_ids,
                result={
                    "status": "completed",
                    "latestVersion": latest_version,
                },
            )
    except Exception as e:  # noqa: BLE001
        if ev.on_error:
            ev.on_error(f"委托分工出错：{e}")
    finally:
        if deleg.session_id:
            current = agent_sessions.get_session(deleg.session_id) or {}
            session_status = str(current.get("status") or "")
            if deleg._cancelled.is_set():
                agent_sessions.fail_active_session_commands(
                    deleg.session_id,
                    status="cancelled",
                    error="session_cancelled",
                )
            elif session_status == "failed":
                agent_sessions.fail_active_session_commands(
                    deleg.session_id,
                    status="failed",
                    error="delegation_failed",
                )
            elif session_status == "completed":
                agent_sessions.fail_active_session_commands(
                    deleg.session_id,
                    status="failed",
                    error="discussion_already_finished",
                )
        _emit_timing(ev, "委托分工总耗时", total_started)
        if ev.on_finished:
            ev.on_finished()


def _make_plan(deleg: Delegation, default_cfg: ModelConfig, wid_set: set[str]) -> Optional[list[dict]]:
    ev = deleg.events
    messages = [
        {
            "role": "system",
            "content": _orchestrator_system(
                deleg.workers,
                deleg.max_steps,
                deleg.prior_knowledge,
                deleg.session_id,
            ),
        },
        {"role": "user", "content": _orchestrator_user(deleg.task)},
    ]
    started = time.perf_counter()
    try:
        raw = complete_chat(
            messages,
            mode=deleg.mode,
            config=default_cfg,
            max_tokens=_PLAN_MAX_TOKENS,
            timeout=_PLAN_TIMEOUT,
            should_stop=deleg._cancelled.is_set,
        )
    except Exception as e:  # noqa: BLE001
        _emit_timing(ev, "任务拆解失败", started)
        _log.warning(f"拆解失败，将走兜底: {e}")
        if ev.on_moderator:
            ev.on_moderator("拆解委托失败，改为每位帮手各执行一份。")
        return None
    _emit_timing(ev, "任务拆解", started)

    plan = _parse_plan(raw, wid_set, deleg.max_steps)
    reason = _plan_reason(raw)
    if ev.on_moderator:
        if plan:
            ev.on_moderator(reason or "已拆解委托，开始分派执行。")
        else:
            ev.on_moderator("未能解析出有效计划，改为每位帮手各执行一份。")
    return plan


def _execute(
    deleg: Delegation,
    member: dict,
    step: _Step,
    done: list[_Step],
) -> Optional[_Step]:
    ev = deleg.events
    if ev.on_moderator:
        ev.on_moderator(f"指派「{member['name']}」：{step.task}")
    if ev.on_speaker_start:
        ev.on_speaker_start(member["id"], member["name"])

    def on_delta(text: str) -> None:
        if ev.on_delta:
            ev.on_delta(member["id"], text)

    parent_turn_id = ""
    active_turn_id = getattr(ev, "active_turn_id", None)
    if callable(active_turn_id):
        parent_turn_id = str(active_turn_id(member["id"]) or "")
    started = time.perf_counter()
    outcome = run_member_agent(
        member,
        system_prompt=_worker_system(
            member,
            deleg.task,
            deleg.prior_knowledge,
            deleg.session_id,
            deleg.workers,
        ),
        user_content=_worker_user(
            step,
            done,
            _instruction_context(deleg, target=str(member["id"])),
        ),
        parent_session_id=deleg.session_id,
        parent_turn_id=parent_turn_id,
        workspace_id=deleg.workspace_id,
        kind="delegation-agent",
        title=f"{deleg.task[:60]} · {member['name']}",
        client_submit_id=(
            f"delegation:{deleg.session_id}:{len(done) + 1}:{member['id']}"
            if deleg.session_id
            else ""
        ),
        mode=deleg.mode,
        max_tokens=_WORK_MAX_TOKENS,
        timeout=_WORK_TIMEOUT,
        on_delta=on_delta,
        should_stop=deleg._cancelled.is_set,
        registry=deleg._child_runs,
    )
    if outcome.status == "cancelled" and deleg._cancelled.is_set():
        return None
    if not outcome.ok:
        _emit_timing(ev, f"{member['name']} 执行失败", started)
        full = f"（{member['name']} 执行失败：{outcome.error or outcome.status}）"
        step.status = str(outcome.status or "failed")
        if ev.on_delta:
            ev.on_delta(member["id"], full)
    else:
        _emit_timing(ev, f"{member['name']} 执行", started)
        full = outcome.text
        step.status = "completed"

    step.result = full
    if ev.on_speaker_done:
        ev.on_speaker_done(member["id"], full)
    return step


def _aggregate(deleg: Delegation, done: list[_Step], default_cfg: ModelConfig) -> str:
    ev = deleg.events
    if not done:
        text = "（没有任何子任务被执行，无法汇总。）"
        if ev.on_summary:
            ev.on_summary(text)
        return text
    transcript = "\n\n".join(
        f"【{d.member_name}：{d.task}】\n{_clip_text(d.result, _MAX_AGGREGATE_RESULT_CHARS)}"
        for d in done
    )
    instruction_context = _instruction_context(deleg, target="coordinator")
    aggregate_input = "各帮手产出：\n" + transcript
    if instruction_context:
        aggregate_input += "\n\n" + instruction_context
    messages = [
        {
            "role": "system",
            "content": _aggregator_system(
                deleg.task,
                deleg.prior_knowledge,
                deleg.session_id,
            ),
        },
        {"role": "user", "content": aggregate_input},
    ]
    started = time.perf_counter()
    try:
        text = complete_chat(
            messages,
            mode=deleg.mode,
            config=default_cfg,
            max_tokens=_AGGREGATE_MAX_TOKENS,
            timeout=_WORK_TIMEOUT,
            should_stop=deleg._cancelled.is_set,
        )
    except Exception as e:  # noqa: BLE001
        _emit_timing(ev, "汇总失败", started)
        text = f"（汇总失败：{e}）"
    else:
        _emit_timing(ev, "汇总", started)
    if ev.on_summary:
        ev.on_summary(text)
    return text


def run_delegation(
    task: str,
    workers: list[dict],
    events: DiscussionEvents,
    *,
    max_steps: int = DEFAULT_MAX_STEPS,
    mode: str = "default",
    workspace_id: str = "",
    harness_spec: Optional[dict] = None,
) -> Delegation:
    """启动一次委托分工，立即返回 Delegation 句柄（可 cancel）；编排在后台线程跑。"""
    from .discussion_sessions import create_persisted_events

    persisted_events, session_id = create_persisted_events(
        topic=task,
        participants=workers,
        events=events,
        kind="delegation",
        workspace_id=workspace_id,
        harness_spec=harness_spec,
    )
    # 知识闭环:开场前检索历史决策卡,注入协调器/帮手/汇总的 system prompt。
    from . import decision_cards

    prior = decision_cards.build_prior_knowledge(task, exclude_session_id=session_id)
    deleg = Delegation(
        task=task.strip(),
        workers=list(workers),
        events=persisted_events,
        max_steps=max_steps,
        mode="default",
        session_id=session_id,
        workspace_id=str(workspace_id or ""),
        prior_knowledge=prior,
    )
    if session_id:
        from .agent_host import get_agent_host

        get_agent_host().register_runtime(
            session_id,
            cancel=deleg.cancel,
            control=deleg.notify_control,
        )
    threading.Thread(target=_run, args=(deleg,), daemon=True).start()
    return deleg

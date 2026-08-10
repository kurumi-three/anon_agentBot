"""多帮手协作编排（协调器调度版）。

一个委托，多个「能力帮手」（各有能力视角、可挂不同模型）短轮处理，由一个
**协调器 AI** 调度：看完整处理记录后决定下一个该谁补充、何时收敛出结果。

链路：
  用户写委托
    → 快速首轮：帮手按顺序各处理一轮，省掉初始协调器调度调用
    → 如仍未到上限，协调器看最近记录，输出结构化决策 {"next": <帮手id> | "summary", "reason"}
    → 被点到的帮手带着自己的能力说明 + 最近记录补充（流式）
    → 协调器判定已收敛 → 产出最终交付 → 结束

设计要点：
- 纯后台运行，所有产出通过 DiscussionEvents 回调推给 UI，绝不阻塞。
- 每个帮手作为 AgentTarget 由 AgentHost 启动独立子 Session；Provider 由 RuntimeAdapter 解析。
- 协调器决策走非流式 + JSON 解析，解析失败有兜底（round-robin），绝不卡死。
- 硬性封顶 max_turns，防止协调器一直不收敛烧 token。
- 可被 cancel()：UI 关窗或用户点停时，尽快停在下一个检查点。

底座对所有帮手一视同仁，这里不出现任何具体领域名词。
"""
from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from . import agent_sessions, event_bus, member_profiles, prompt_protocols
from . import members as members_store
from .agent_collaboration import ChildRunRegistry, run_member_agent
from .prompt_builder import build_delivery_system_prompt
from .provider_client import (
    ModelConfig,
    complete_chat,
    resolve_model_config,
    resolve_model_config_by_id,
)

from .log import get_logger

_log = get_logger("discussion")

# 协调器每轮决策的封顶；超过就强制收敛出总结，防止无限协作。
# 协作每轮至少一次协调器调用 + 一次帮手流式调用，默认不能太长。
DEFAULT_MAX_TURNS = 5
# 单个帮手处理 / 协调器决策的超时。
_SPEAK_TIMEOUT = 45.0
_MODERATE_TIMEOUT = 20.0

_MAX_PERSONA_CHARS = 180
_MODERATOR_RECENT_TURNS = 3
_SPEAKER_RECENT_TURNS = 4
_MODERATOR_TURN_CHARS = 320
_SPEAKER_TURN_CHARS = 520
_SUMMARY_TURN_CHARS = 700
_MODERATE_MAX_TOKENS = 96
_SPEAK_MAX_TOKENS = 220
_SUMMARY_MAX_TOKENS = 700


@dataclass
class DiscussionEvents:
    """UI 回调集合。任一为 None 表示忽略该事件。全部在后台线程里被调用，
    UI 侧需自己用信号转回主线程。"""

    on_moderator: Optional[Callable[[str], None]] = None          # 协调器旁白（决策理由）
    on_speaker_start: Optional[Callable[[str, str], None]] = None  # (member_id, name) 开始处理
    on_delta: Optional[Callable[[str, str], None]] = None          # (member_id, text) 流式片段
    on_speaker_done: Optional[Callable[[str, str], None]] = None   # (member_id, full_text)
    on_summary: Optional[Callable[[str], None]] = None             # 最终总结文本
    on_error: Optional[Callable[[str], None]] = None               # 出错信息
    on_timing: Optional[Callable[[str, float], None]] = None       # (阶段名, 秒)
    on_finished: Optional[Callable[[], None]] = None               # 整场协作结束（无论正常/取消）


@dataclass
class _Turn:
    speaker_id: str
    speaker_name: str
    text: str
    status: str = "completed"


@dataclass
class _Instruction:
    command_id: str
    target: str
    content: str


@dataclass
class Discussion:
    """一场多帮手协作的运行态。由 run_discussion 创建并驱动。"""

    topic: str
    participants: list[dict]                  # 选中的帮手（含结构化工作配置）
    events: DiscussionEvents
    max_turns: int = DEFAULT_MAX_TURNS
    mode: str = "default"
    moderator_provider_id: str = ""           # 协调器（调度+总结）单独挂的模型；空=用默认
    session_id: str = ""
    workspace_id: str = ""
    prior_knowledge: str = ""                 # 历史决策卡注入文本(空=无相关决策)
    _transcript: list[_Turn] = field(default_factory=list)
    _cancelled: threading.Event = field(default_factory=threading.Event)
    _child_runs: ChildRunRegistry = field(default_factory=ChildRunRegistry)
    _control_condition: threading.Condition = field(
        default_factory=threading.Condition,
        repr=False,
    )
    _instructions: list[_Instruction] = field(default_factory=list)
    _pending_speakers: list[tuple[str, str]] = field(default_factory=list)
    _pause_command_ids: list[str] = field(default_factory=list)
    _resume_command_ids: list[str] = field(default_factory=list)
    _reconverge_command_ids: list[str] = field(default_factory=list)
    _pause_requested: bool = False
    _force_summary: bool = False
    _moderate_next: bool = False

    def __post_init__(self) -> None:
        self.mode = "default"

    def cancel(self) -> None:
        self._cancelled.set()
        self._child_runs.cancel_all()
        with self._control_condition:
            self._control_condition.notify_all()

    def notify_control(self, _command: dict[str, Any]) -> dict:
        """Wake the next safe checkpoint after a durable command is queued."""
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


def _participants_roster(participants: list[dict]) -> str:
    lines = []
    for p in participants:
        summary = member_profiles.member_roster_summary(
            p,
            fallback="通用帮手，按目标和约束处理委托",
            limit=_MAX_PERSONA_CHARS,
        )
        lines.append(f'- {p["name"]}（id={p["id"]}）：{summary}')
    return "\n".join(lines)


def _transcript_text(
    transcript: list[_Turn],
    *,
    max_turns: int | None = None,
    max_chars_per_turn: int = _SPEAKER_TURN_CHARS,
) -> str:
    if not transcript:
        return "（还没有帮手处理）"
    turns = transcript[-max_turns:] if max_turns is not None else transcript
    omitted = len(transcript) - len(turns)
    parts = []
    if omitted > 0:
        parts.append(f"（前面 {omitted} 轮已省略，只保留最近关键上下文以加快响应。）")
    parts.extend(
        f"【{t.speaker_name}】\n{_clip_text(t.text, max_chars_per_turn)}"
        for t in turns
    )
    return "\n\n".join(parts)


def _instruction_context(disc: Discussion, *, target: str = "coordinator") -> str:
    relevant: list[_Instruction] = []
    for instruction in disc._instructions:
        if target == "coordinator":
            relevant.append(instruction)
        elif instruction.target in {"all", target}:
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
    return "用户在讨论中追加的要求：\n" + "\n".join(lines)




def _moderator_system(
    participants: list[dict],
    max_turns: int,
    prior: str = "",
    session_id: str = "",
) -> str:
    return prompt_protocols.build_coordinator_prompt(
        session_kind="discussion",
        session_id=session_id,
        objective=(
            "让多个能力帮手从不同视角快速处理同一张委托卡，"
            "避免重复，并尽早收敛成可交付结果。"
        ),
        roster=_participants_roster(participants),
        limits=f"最多 {max_turns} 轮，通常 3-5 轮内结束。",
        phase_rules=(
            "每轮只选择最能推进结果的 Agent。"
            "信息足够、开始重复或已经能交付时，立即选择 summary。"
        ),
        prior_knowledge=prior,
        response_contract=(
            '只输出 JSON，不要多余文字：'
            '{"next":"<帮手id 或 summary>","reason":"<18字以内>"}'
        ),
    )


def _moderator_user(
    topic: str,
    transcript: list[_Turn],
    turn_no: int,
    max_turns: int,
    instructions: str = "",
) -> str:
    instruction_block = f"\n\n{instructions}" if instructions else ""
    return (
        f"委托内容：{topic}\n\n"
        f"第 {turn_no}/{max_turns} 轮。\n\n"
        "最近处理记录：\n"
        f"{_transcript_text(transcript, max_turns=_MODERATOR_RECENT_TURNS, max_chars_per_turn=_MODERATOR_TURN_CHARS)}\n\n"
        "决定下一步。信息足够或快到上限就 summary。"
        f"{instruction_block}"
    )


def _speaker_system(
    member: dict,
    topic: str,
    participants: list[dict],
    prior: str = "",
    session_id: str = "",
) -> str:
    work_profile = member_profiles.member_work_prompt(
        member,
        fallback="按目标、上下文和约束处理委托",
        description_limit=_MAX_PERSONA_CHARS,
        instructions_limit=900,
        conditions_limit=300,
    )
    others = "、".join(p["name"] for p in participants if p["id"] != member["id"])
    return prompt_protocols.build_worker_prompt(
        session_kind="discussion",
        session_id=session_id,
        agent_name=str(member.get("name") or "能力帮手"),
        work_profile=work_profile,
        objective=topic,
        peers=others or "（暂无）",
        assignment="回应最近处理记录，从自己的能力角度给出一个明确推进点。",
        prior_knowledge=prior,
        output_contract=(
            "只输出本轮处理结果。必须简短：2-4 句，最多 120 字；"
            "不要复述记录，也不要替其它 Agent 完成其工作。"
        ),
    )


def _speaker_user(
    topic: str,
    transcript: list[_Turn],
    instructions: str = "",
) -> str:
    instruction_block = f"\n\n{instructions}" if instructions else ""
    return (
        "最近处理记录：\n"
        f"{_transcript_text(transcript, max_turns=_SPEAKER_RECENT_TURNS, max_chars_per_turn=_SPEAKER_TURN_CHARS)}\n\n"
        "现在轮到你。直接给本轮处理结果。"
        f"{instruction_block}"
    )


def _summary_system(
    topic: str,
    participants: list[dict],
    prior: str = "",
    session_id: str = "",
) -> str:
    _ = participants
    output_contract = (
        "用短小结构输出：结论、关键依据、风险/取舍、下一步。"
        "控制在 600 字以内，只采用处理记录中有依据的内容。"
    )
    if session_id or prior:
        return build_delivery_system_prompt(
            topic,
            "discussion",
            session_id=session_id,
            prior_knowledge=prior,
            output_contract=output_contract,
        )
    return (
        build_delivery_system_prompt(
            topic,
            "discussion",
        )
        + "\n\n"
        + output_contract
    )


# ---------- 决策解析 ----------

def _parse_decision(raw: str, participant_ids: set[str]) -> Optional[str]:
    """从协调器输出里解析出 next（帮手id 或 'summary'）。解析失败返回 None。"""
    if not raw:
        return None
    text = raw.strip()
    # 容错：可能裹在 ```json ... ``` 或夹带前后文字里，抠出第一个 {...}
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if m:
        try:
            obj = json.loads(m.group(0))
            nxt = obj.get("next")
            if isinstance(nxt, str):
                nxt = nxt.strip()
                if nxt == "summary" or nxt in participant_ids:
                    return nxt
        except json.JSONDecodeError:
            pass
    # 再兜底：纯文本里直接命中某个 id 或 summary
    if "summary" in text.lower():
        return "summary"
    for pid in participant_ids:
        if pid in text:
            return pid
    return None


def _emit_timing(ev: DiscussionEvents, label: str, started_at: float) -> None:
    if ev.on_timing:
        ev.on_timing(label, max(0.0, time.perf_counter() - started_at))


def _finish_control_command(
    command_id: str,
    *,
    status: str = "completed",
    result: Optional[dict[str, Any]] = None,
    error: str = "",
) -> None:
    if not command_id:
        return
    try:
        agent_sessions.update_session_command(
            command_id,
            status=status,
            result=result,
            error=error,
        )
    except Exception as exc:  # noqa: BLE001
        _log.warning(f"控制命令状态写入失败: {exc}")


def _finish_command_ids(
    command_ids: list[str],
    *,
    result: dict[str, Any],
) -> None:
    pending = list(command_ids)
    command_ids.clear()
    for command_id in pending:
        _finish_control_command(command_id, result=result)


def _apply_control_commands(disc: Discussion) -> None:
    if not disc.session_id:
        return
    try:
        commands = agent_sessions.claim_session_commands(disc.session_id)
    except Exception as exc:  # noqa: BLE001
        _log.warning(f"控制命令读取失败: {exc}")
        return
    participant_ids = {str(item.get("id") or "") for item in disc.participants}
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
                    disc.session_id,
                    role="user",
                    kind="instruction",
                    content=content,
                    agent_id=target,
                )
                if message is None:
                    raise RuntimeError("instruction_persistence_failed")
                disc._instructions.append(
                    _Instruction(command_id, target or "coordinator", content)
                )
                if target == "all":
                    disc._pending_speakers.extend(
                        (participant_id, "")
                        for participant_id in participant_ids
                    )
                elif target in participant_ids:
                    disc._pending_speakers.append((target, ""))
                else:
                    disc._moderate_next = True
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
                        "sessionId": disc.session_id,
                        "commandId": command_id,
                        "target": target or "coordinator",
                        "message": message,
                    },
                    source="discussion",
                )
            elif command_type == "pause":
                disc._pause_requested = True
                disc._pause_command_ids.append(command_id)
            elif command_type == "resume":
                disc._pause_requested = False
                disc._resume_command_ids.append(command_id)
            elif command_type == "retry_agent":
                if target not in participant_ids:
                    raise ValueError("agent_not_found")
                disc._pending_speakers.append((target, command_id))
            elif command_type == "reconverge":
                disc._force_summary = True
                disc._reconverge_command_ids.append(command_id)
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


def _control_checkpoint(disc: Discussion) -> bool:
    """Apply queued controls and cooperatively wait while the Session is paused."""
    if not disc.session_id:
        return not disc._cancelled.is_set()
    _apply_control_commands(disc)
    if disc._cancelled.is_set():
        return False

    if not disc._pause_requested:
        if disc._pause_command_ids:
            _finish_command_ids(
                disc._pause_command_ids,
                result={"status": "superseded_by_resume"},
            )
        if disc._resume_command_ids:
            agent_sessions.set_session_status(disc.session_id, "running")
            _finish_command_ids(
                disc._resume_command_ids,
                result={"status": "running"},
            )
            event_bus.publish(
                "discussion.resumed",
                {"sessionId": disc.session_id, "status": "running"},
                source="discussion",
            )
        return True

    session = agent_sessions.set_session_status(disc.session_id, "paused")
    if session is None:
        for command_id in list(disc._pause_command_ids):
            _finish_control_command(
                command_id,
                status="failed",
                error="session_not_found",
            )
        disc._pause_command_ids.clear()
        return False
    _finish_command_ids(
        disc._pause_command_ids,
        result={"status": "paused"},
    )
    event_bus.publish(
        "discussion.paused",
        {"sessionId": disc.session_id, "status": "paused"},
        source="discussion",
    )

    while disc._pause_requested and not disc._cancelled.is_set():
        with disc._control_condition:
            disc._control_condition.wait(timeout=0.5)
        _apply_control_commands(disc)

    if disc._cancelled.is_set():
        return False
    agent_sessions.set_session_status(disc.session_id, "running")
    _finish_command_ids(
        disc._resume_command_ids,
        result={"status": "running"},
    )
    event_bus.publish(
        "discussion.resumed",
        {"sessionId": disc.session_id, "status": "running"},
        source="discussion",
    )
    return True


# ---------- 编排主循环 ----------

def _run(disc: Discussion) -> None:
    total_started = time.perf_counter()
    ev = disc.events
    participants = disc.participants
    pid_to_member = {p["id"]: p for p in participants}
    # 默认配置只解析一次，给没挂模型的帮手共用。
    try:
        default_cfg = resolve_model_config(disc.mode)
    except Exception as e:  # noqa: BLE001
        if ev.on_error:
            ev.on_error(f"没有可用的模型配置：{e}")
        _emit_timing(ev, "协作总耗时", total_started)
        if ev.on_finished:
            ev.on_finished()
        return

    # 协调器（调度 + 总结）单独挂的模型；没指定 / 解析不到则回退默认。
    moderator_cfg = resolve_model_config_by_id(disc.moderator_provider_id) or default_cfg

    last_speaker: Optional[str] = None
    rr_index = 0  # round-robin 兜底游标
    warmup_order = [p["id"] for p in participants[: disc.max_turns]]
    turn_no = 1

    try:
        while not disc._cancelled.is_set():
            if not _control_checkpoint(disc):
                break

            # User-directed work is consumed before automatic convergence.
            if disc._pending_speakers:
                member_id, command_id = disc._pending_speakers.pop(0)
                member = pid_to_member.get(member_id)
                if member is None:
                    _finish_control_command(
                        command_id,
                        status="failed",
                        error="agent_not_found",
                    )
                    continue
                if command_id:
                    event_bus.publish(
                        "discussion.agent.retrying",
                        {
                            "sessionId": disc.session_id,
                            "commandId": command_id,
                            "agentId": member_id,
                        },
                        source="discussion",
                    )
                turn = _speak(disc, member)
                last_speaker = member_id
                if command_id:
                    if disc._cancelled.is_set() or turn is None:
                        _finish_control_command(
                            command_id,
                            status="cancelled",
                            error="session_cancelled",
                        )
                    elif turn.status == "completed":
                        _finish_control_command(
                            command_id,
                            result={
                                "agentId": member_id,
                                "status": turn.status,
                            },
                        )
                    else:
                        _finish_control_command(
                            command_id,
                            status="failed",
                            result={
                                "agentId": member_id,
                                "status": turn.status,
                            },
                            error="agent_retry_failed",
                        )
                continue

            if disc._force_summary or turn_no > disc.max_turns:
                break

            # —— 快速首轮 ——
            # 协作最慢的部分是“协调器决策 + 帮手处理”串行循环。
            # 初始阶段先让帮手按顺序各处理一轮，省掉不必要的协调器模型调用；
            # 基础结果齐了之后再交给协调器判断是否追加或收敛。
            if disc._moderate_next:
                disc._moderate_next = False
                decision = _moderate(disc, moderator_cfg, turn_no)
            elif turn_no <= len(warmup_order):
                decision = warmup_order[turn_no - 1]
                if turn_no == 1 and ev.on_moderator:
                    ev.on_moderator("快速首轮：先让帮手按顺序各处理一轮。")
            else:
                # —— 协调器决策 ——
                decision = _moderate(disc, moderator_cfg, turn_no)
                if disc._cancelled.is_set():
                    break

                if decision is None:
                    # 协调器决策不可用 → round-robin 兜底，避开刚处理过的人。
                    ordered = [p["id"] for p in participants]
                    if last_speaker in ordered and len(ordered) > 1:
                        start = (ordered.index(last_speaker) + 1) % len(ordered)
                        decision = ordered[start]
                    else:
                        decision = ordered[rr_index % len(ordered)]
                    rr_index += 1

            if decision == "summary":
                if not _control_checkpoint(disc):
                    break
                if disc._pending_speakers:
                    continue
                break

            member = pid_to_member.get(decision)
            if member is None:
                turn_no += 1
                continue
            # 决策理由已在 _moderate 里通过 on_moderator 推送，这里直接处理。
            _speak(disc, member)
            last_speaker = member["id"]
            turn_no += 1

        # —— 收敛总结 ——
        if not disc._cancelled.is_set():
            if disc._reconverge_command_ids:
                event_bus.publish(
                    "discussion.reconverging",
                    {
                        "sessionId": disc.session_id,
                        "commandIds": list(disc._reconverge_command_ids),
                    },
                    source="discussion",
                )
            _summarize(disc, moderator_cfg)
            latest_version = (
                agent_sessions.message_stats(disc.session_id)["latestVersion"]
                if disc.session_id
                else 0
            )
            _finish_command_ids(
                disc._reconverge_command_ids,
                result={
                    "status": "completed",
                    "latestVersion": latest_version,
                },
            )
    except Exception as e:  # noqa: BLE001
        if ev.on_error:
            ev.on_error(f"协作处理出错：{e}")
    finally:
        if disc.session_id:
            current = agent_sessions.get_session(disc.session_id) or {}
            session_status = str(current.get("status") or "")
            if disc._cancelled.is_set():
                agent_sessions.fail_active_session_commands(
                    disc.session_id,
                    status="cancelled",
                    error="session_cancelled",
                )
            elif session_status == "failed":
                agent_sessions.fail_active_session_commands(
                    disc.session_id,
                    status="failed",
                    error="discussion_failed",
                )
            elif session_status == "completed":
                agent_sessions.fail_active_session_commands(
                    disc.session_id,
                    status="failed",
                    error="discussion_already_finished",
                )
        _emit_timing(ev, "协作总耗时", total_started)
        if ev.on_finished:
            ev.on_finished()


def _moderate(disc: Discussion, default_cfg: ModelConfig, turn_no: int) -> Optional[str]:
    """协调器决策一轮。把理由通过 on_moderator 推给 UI，返回 next。"""
    ev = disc.events
    pid_set = {p["id"] for p in disc.participants}
    messages = [
        {
            "role": "system",
            "content": _moderator_system(
                disc.participants,
                disc.max_turns,
                disc.prior_knowledge,
                disc.session_id,
            ),
        },
        {
            "role": "user",
            "content": _moderator_user(
                disc.topic,
                disc._transcript,
                turn_no,
                disc.max_turns,
                _instruction_context(disc, target="coordinator"),
            ),
        },
    ]
    started = time.perf_counter()
    try:
        raw = complete_chat(
            messages,
            mode=disc.mode,
            config=default_cfg,
            max_tokens=_MODERATE_MAX_TOKENS,
            timeout=_MODERATE_TIMEOUT,
            should_stop=disc._cancelled.is_set,
        )
    except Exception as e:  # noqa: BLE001
        _emit_timing(ev, "协调器判断失败", started)
        _log.warning(f"协调器决策失败，将走兜底: {e}")
        return None
    _emit_timing(ev, "协调器判断", started)

    decision = _parse_decision(raw, pid_set)
    # 推送协调器旁白（理由），让用户看到调度过程。
    reason = _extract_reason(raw)
    if reason and ev.on_moderator:
        ev.on_moderator(reason)
    return decision


def _extract_reason(raw: str) -> str:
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


def _speak(disc: Discussion, member: dict) -> Optional[_Turn]:
    ev = disc.events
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
        system_prompt=_speaker_system(
            member,
            disc.topic,
            disc.participants,
            disc.prior_knowledge,
            disc.session_id,
        ),
        user_content=_speaker_user(
            disc.topic,
            disc._transcript,
            _instruction_context(disc, target=str(member["id"])),
        ),
        parent_session_id=disc.session_id,
        parent_turn_id=parent_turn_id,
        workspace_id=disc.workspace_id,
        kind="discussion-agent",
        title=f"{disc.topic[:60]} · {member['name']}",
        client_submit_id=(
            f"discussion:{disc.session_id}:{len(disc._transcript) + 1}:"
            f"{member['id']}"
            if disc.session_id
            else ""
        ),
        mode=disc.mode,
        max_tokens=_SPEAK_MAX_TOKENS,
        timeout=_SPEAK_TIMEOUT,
        on_delta=on_delta,
        should_stop=disc._cancelled.is_set,
        registry=disc._child_runs,
    )
    if outcome.status == "cancelled" and disc._cancelled.is_set():
        return None
    if not outcome.ok:
        _emit_timing(ev, f"{member['name']} 处理失败", started)
        full = f"（{member['name']} 处理失败：{outcome.error or outcome.status}）"
        if ev.on_delta:
            ev.on_delta(member["id"], full)
    else:
        _emit_timing(ev, f"{member['name']} 处理", started)
        full = outcome.text

    turn = _Turn(
        member["id"],
        member["name"],
        full,
        "completed" if outcome.ok else str(outcome.status or "failed"),
    )
    disc._transcript.append(turn)
    if ev.on_speaker_done:
        ev.on_speaker_done(member["id"], full)
    return turn


def _summarize(disc: Discussion, default_cfg: ModelConfig) -> str:
    ev = disc.events
    instruction_context = _instruction_context(disc, target="coordinator")
    summary_content = (
        "处理记录：\n"
        + _transcript_text(
            disc._transcript,
            max_turns=None,
            max_chars_per_turn=_SUMMARY_TURN_CHARS,
        )
    )
    if instruction_context:
        summary_content += "\n\n" + instruction_context
    messages = [
        {
            "role": "system",
            "content": _summary_system(
                disc.topic,
                disc.participants,
                disc.prior_knowledge,
                disc.session_id,
            ),
        },
        {
            "role": "user",
            "content": summary_content,
        },
    ]
    started = time.perf_counter()
    try:
        text = complete_chat(
            messages,
            mode=disc.mode,
            config=default_cfg,
            max_tokens=_SUMMARY_MAX_TOKENS,
            timeout=_SPEAK_TIMEOUT,
            should_stop=disc._cancelled.is_set,
        )
    except Exception as e:  # noqa: BLE001
        _emit_timing(ev, "总结失败", started)
        text = f"（生成总结失败：{e}）"
    else:
        _emit_timing(ev, "总结", started)
    if ev.on_summary:
        ev.on_summary(text)
    return text


def run_discussion(
    topic: str,
    participants: list[dict],
    events: DiscussionEvents,
    *,
    max_turns: int = DEFAULT_MAX_TURNS,
    mode: str = "default",
    moderator_provider_id: Optional[str] = None,
    workspace_id: str = "",
    kind: str = "discussion",
) -> Discussion:
    """启动一场多帮手协作，立即返回 Discussion 句柄（可 cancel）；编排在后台线程跑。

    moderator_provider_id 显式给定则用它当协调器模型；为 None 时读取保存的偏好
    （app-config.json 的 moderatorProviderId）；空字符串表示用默认模型。
    kind="casual"（桌宠自发闲聊）时会话正常入库演出，但收敛不落决策卡。
    """
    mod_id = moderator_provider_id if moderator_provider_id is not None else get_moderator_provider_id()
    from .discussion_sessions import create_persisted_events

    persisted_events, session_id = create_persisted_events(
        topic=topic,
        participants=participants,
        events=events,
        kind=kind,
        workspace_id=workspace_id,
    )
    # 知识闭环:开场前检索历史决策卡,注入协调器/帮手/总结的 system prompt。
    from . import decision_cards

    prior = decision_cards.build_prior_knowledge(topic, exclude_session_id=session_id)
    disc = Discussion(
        topic=topic.strip(),
        participants=list(participants),
        events=persisted_events,
        max_turns=max_turns,
        mode="default",
        moderator_provider_id=mod_id or "",
        session_id=session_id,
        workspace_id=str(workspace_id or ""),
        prior_knowledge=prior,
    )
    if session_id:
        from .agent_host import get_agent_host

        get_agent_host().register_runtime(
            session_id,
            cancel=disc.cancel,
            control=disc.notify_control,
        )
    threading.Thread(target=_run, args=(disc,), daemon=True).start()
    return disc


# ---------- 协调器模型偏好（存 app-config.json） ----------

def _app_config_path():
    from .config import get_personai_dir
    return get_personai_dir() / "app-config.json"


def get_moderator_provider_id() -> str:
    """读保存的协调器模型 providerId（空=用默认）。读不到返回空。"""
    try:
        data = json.loads(_app_config_path().read_text("utf-8"))
        if isinstance(data, dict):
            v = data.get("moderatorProviderId")
            if isinstance(v, str):
                return v
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        pass
    return ""


def set_moderator_provider_id(provider_id: str) -> None:
    """保存协调器模型 providerId，merge 写回 app-config.json（不动其它键）。"""
    from .config import atomic_write_json

    path = _app_config_path()
    try:
        data = json.loads(path.read_text("utf-8"))
        if not isinstance(data, dict):
            data = {}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        data = {}
    data["moderatorProviderId"] = (provider_id or "").strip()
    atomic_write_json(path, data)

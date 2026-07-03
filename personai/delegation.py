"""多 AI 任务委派编排（orchestrator 拆解 + worker 执行 + 汇总）。

与圆桌讨论（discussion.py）并列的另一种多 AI 范式——这是 OpenCove/Cowork 那类
产品真正的「multi-agent」做法：**分工干活**，而不是碰观点。

链路：
  用户抛任务
    → orchestrator AI 把任务拆成一串子任务，每个指派给一个 worker（成员）
    → 依次让被指派的 worker 带着「整体任务 + 它的子任务 + 已完成结果」执行（流式）
    → orchestrator 汇总所有 worker 的产出，给出最终交付物

与 discussion.py 共用 DiscussionEvents 回调接口，所以 UI 几乎零改动：
  - on_moderator     → orchestrator 的计划/步骤旁白
  - on_speaker_*      → 某个 worker 执行其子任务
  - on_summary        → 最终汇总交付物

设计要点（与讨论引擎一致）：
- 纯后台线程，所有产出走回调，绝不阻塞。
- 每个 worker 用各自的 ModelConfig（providerId 解析；空则用默认）。
- orchestrator 拆解走非流式 + JSON 解析，解析失败兜底成「每人一个子任务」。
- 硬性封顶 max_steps，防计划过长烧 token。可 cancel()。

底座对所有成员一视同仁，这里不出现任何具体领域名词。
"""
from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

from .discussion import DiscussionEvents  # 复用同一回调接口
from .provider_client import (
    ModelConfig,
    complete_chat,
    resolve_model_config,
    resolve_model_config_by_id,
    stream_chat,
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


@dataclass
class Delegation:
    """一次任务委派的运行态。由 run_delegation 创建并驱动。"""

    task: str
    workers: list[dict]                       # 选中的成员（dict: id/name/persona/providerId）
    events: DiscussionEvents
    max_steps: int = DEFAULT_MAX_STEPS
    mode: str = "work"
    _cancelled: threading.Event = field(default_factory=threading.Event)

    def cancel(self) -> None:
        self._cancelled.set()


# ---------- 提示词 ----------

def _clip_text(text: str, limit: int) -> str:
    value = " ".join((text or "").split())
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 3)] + "..."


def _workers_roster(workers: list[dict]) -> str:
    lines = []
    for w in workers:
        persona = _clip_text(w.get("persona") or "（通用，无特定专长）", _MAX_PERSONA_CHARS)
        lines.append(f'- {w["name"]}（id={w["id"]}）：{persona}')
    return "\n".join(lines)


def _orchestrator_system(workers: list[dict], max_steps: int) -> str:
    return (
        "你是任务编排者。目标：快速把任务拆成少量可执行步骤，并分配给合适成员。\n\n"
        "成员名单：\n"
        f"{_workers_roster(workers)}\n\n"
        f"规则：最多 {max_steps} 步；优先 2-4 步；每步只派给一名成员；"
        "子任务要具体、短、可直接执行；不必用上所有成员。\n"
        "只输出 JSON，不要多余文字：\n"
        '{"plan": [{"member": "<成员id>", "task": "<这一步要做什么，具体可执行>"}], '
        '"reason": "<20字以内>"}'
    )


def _orchestrator_user(task: str) -> str:
    return f"任务：{task}\n\n请把它拆成有序子任务并指派，只输出那个 JSON 对象。"


def _worker_system(member: dict, task: str) -> str:
    persona = _clip_text(member.get("persona") or "（通用执行者，按常识把事情做好）", _MAX_PERSONA_CHARS)
    return (
        f"你是「{member['name']}」。专长/角色：{persona}\n\n"
        f"团队当前在完成的整体任务：{task}\n\n"
        "现在轮到你执行分配给你的子任务。规则：\n"
        "- 只完成你这一步，不替别人做后续步骤。\n"
        "- 直接给可用产出，少解释过程。\n"
        "- 简洁聚焦，默认 300-600 字；代码/清单按必要长度输出。"
    )


def _worker_user(step: _Step, done: list[_Step]) -> str:
    if done:
        prior = "\n\n".join(
            f"【{d.member_name} 完成的「{d.task}」】\n{_clip_text(d.result, _MAX_PRIOR_RESULT_CHARS)}"
            for d in done
        )
        context = "前面已完成的步骤：\n" + prior + "\n\n"
    else:
        context = ""
    return context + f"你的子任务：{step.task}\n\n现在开始执行。"


def _aggregator_system(task: str) -> str:
    return (
        "你是任务编排者。现在把各成员产出整合成一份完整交付物。\n"
        f"整体任务：{task}\n\n"
        "要求：直接给最终结果，不复述过程；有冲突/缺口时做取舍并简短指出；结构清晰。"
    )


# ---------- 计划解析 ----------

def _parse_plan(raw: str, worker_ids: set[str], max_steps: int) -> Optional[list[dict]]:
    """从 orchestrator 输出解析出 plan（[{member, task}]）。失败返回 None。"""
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


def _worker_config(member: dict) -> Optional[ModelConfig]:
    return resolve_model_config_by_id(member.get("providerId"))


def _emit_timing(ev: DiscussionEvents, label: str, started_at: float) -> None:
    if ev.on_timing:
        ev.on_timing(label, max(0.0, time.perf_counter() - started_at))


# ---------- 编排主流程 ----------

def _run(deleg: Delegation) -> None:
    total_started = time.perf_counter()
    ev = deleg.events
    workers = deleg.workers
    wid_set = {w["id"] for w in workers}
    wid_to_member = {w["id"]: w for w in workers}

    try:
        default_cfg = resolve_model_config(deleg.mode)
    except Exception as e:  # noqa: BLE001
        if ev.on_error:
            ev.on_error(f"没有可用的模型配置：{e}")
        _emit_timing(ev, "委派总耗时", total_started)
        if ev.on_finished:
            ev.on_finished()
        return

    try:
        # —— 1) orchestrator 拆解 ——
        plan = _make_plan(deleg, default_cfg, wid_set)
        if deleg._cancelled.is_set():
            return

        if not plan:
            # 兜底：给每个 worker 派整任务的一份子工作。
            plan = [{"member": w["id"], "task": deleg.task} for w in workers]

        # —— 2) 依次执行 ——
        done: list[_Step] = []
        for item in plan:
            if deleg._cancelled.is_set():
                break
            member = wid_to_member.get(item["member"])
            if member is None:
                continue
            step = _Step(member["id"], member["name"], item["task"])
            _execute(deleg, member, step, done, default_cfg)
            done.append(step)

        # —— 3) 汇总交付 ——
        if not deleg._cancelled.is_set():
            _aggregate(deleg, done, default_cfg)
    except Exception as e:  # noqa: BLE001
        if ev.on_error:
            ev.on_error(f"任务委派出错：{e}")
    finally:
        _emit_timing(ev, "委派总耗时", total_started)
        if ev.on_finished:
            ev.on_finished()


def _make_plan(deleg: Delegation, default_cfg: ModelConfig, wid_set: set[str]) -> Optional[list[dict]]:
    ev = deleg.events
    messages = [
        {"role": "system", "content": _orchestrator_system(deleg.workers, deleg.max_steps)},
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
            ev.on_moderator("拆解任务失败，改为每位成员各执行一份。")
        return None
    _emit_timing(ev, "任务拆解", started)

    plan = _parse_plan(raw, wid_set, deleg.max_steps)
    reason = _plan_reason(raw)
    if ev.on_moderator:
        if plan:
            ev.on_moderator(reason or "已拆解任务，开始分派执行。")
        else:
            ev.on_moderator("未能解析出有效计划，改为每位成员各执行一份。")
    return plan


def _execute(
    deleg: Delegation,
    member: dict,
    step: _Step,
    done: list[_Step],
    default_cfg: ModelConfig,
) -> None:
    ev = deleg.events
    if ev.on_moderator:
        ev.on_moderator(f"指派「{member['name']}」：{step.task}")
    if ev.on_speaker_start:
        ev.on_speaker_start(member["id"], member["name"])

    cfg = _worker_config(member) or default_cfg
    messages = [
        {"role": "system", "content": _worker_system(member, deleg.task)},
        {"role": "user", "content": _worker_user(step, done)},
    ]

    def on_delta(text: str) -> None:
        if ev.on_delta:
            ev.on_delta(member["id"], text)

    started = time.perf_counter()
    try:
        full = stream_chat(
            messages,
            mode=deleg.mode,
            config=cfg,
            on_delta=on_delta,
            should_stop=deleg._cancelled.is_set,
            max_tokens=_WORK_MAX_TOKENS,
            timeout=_WORK_TIMEOUT,
        )
    except Exception as e:  # noqa: BLE001
        _emit_timing(ev, f"{member['name']} 执行失败", started)
        full = f"（{member['name']} 执行失败：{e}）"
        if ev.on_delta:
            ev.on_delta(member["id"], full)
    else:
        _emit_timing(ev, f"{member['name']} 执行", started)

    step.result = full
    if ev.on_speaker_done:
        ev.on_speaker_done(member["id"], full)


def _aggregate(deleg: Delegation, done: list[_Step], default_cfg: ModelConfig) -> None:
    ev = deleg.events
    if not done:
        if ev.on_summary:
            ev.on_summary("（没有任何子任务被执行，无法汇总。）")
        return
    transcript = "\n\n".join(
        f"【{d.member_name}：{d.task}】\n{_clip_text(d.result, _MAX_AGGREGATE_RESULT_CHARS)}"
        for d in done
    )
    messages = [
        {"role": "system", "content": _aggregator_system(deleg.task)},
        {"role": "user", "content": "各成员产出：\n" + transcript},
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


def run_delegation(
    task: str,
    workers: list[dict],
    events: DiscussionEvents,
    *,
    max_steps: int = DEFAULT_MAX_STEPS,
    mode: str = "work",
) -> Delegation:
    """启动一次任务委派，立即返回 Delegation 句柄（可 cancel）；编排在后台线程跑。"""
    deleg = Delegation(
        task=task.strip(),
        workers=list(workers),
        events=events,
        max_steps=max_steps,
        mode=mode,
    )
    threading.Thread(target=_run, args=(deleg,), daemon=True).start()
    return deleg

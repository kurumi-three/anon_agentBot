"""Synchronous single-level work delegated by a desktop Agent turn."""
from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

from personai.agent import artifacts, tool_context, tool_evidence
from personai.agent.runtime import RuntimeEvents, RuntimeLaunchError
from personai.common.redaction import redact_text
from personai.security.injection import mark_tainted, turn_tainted
from personai.tools.capabilities import ToolCapabilities
from personai.tools.policy_engine import PermissionOutcome
from personai.tools.types import ToolResult, ToolSpec


TOOLS = frozenset({"list_files", "read_file", "search_workspace", "web_search", "web_fetch",
                   "write_file", "edit_file", "run_command"})
DELEGATION_SECONDS = 600
DEFAULT_SUBAGENT_ROUNDS = 32
MAX_OUTPUT_TOKENS = 2048


@dataclass
class DelegationBudget:
    used_rounds: int = 0
    used_seconds: float = 0.0


@dataclass(frozen=True)
class Delegation:
    parent_session: str
    parent_turn: str
    workspace: str
    tools: dict[str, ToolSpec]
    stopped: Callable[[], bool]
    max_rounds: int
    tainted: bool
    deadline: float = float("inf")

    def refusal(self, call, spec, evaluate) -> str:
        if self.stopped():
            return "父任务已停止，或该工具超出本次委派范围。"
        from personai.agent import command_output
        current = tool_context.optional_current()
        child_session = current[0] if current else ""
        is_child_read = bool(child_session) and command_output.is_session_read_spec(spec, child_session)
        # Only the exact tool definitions in the parent's assembled table (or the
        # child's own session-bound output reader) qualify.
        if not is_child_read and self.tools.get(call.name) is not spec:
            return "父任务已停止，或该工具超出本次委派范围。"
        from personai.tools.file_sandbox import current_policy
        child_policy = current_policy()
        if self.tainted:
            mark_tainted()
        with tool_context.runtime_context(self.parent_session, self.parent_turn, should_stop=self.stopped):
            parent_policy = current_policy()
            if parent_policy['root'] != self.workspace or child_policy['root'] != self.workspace:
                return "父子工作区已经变化，请重新委派。"
            if is_child_read:
                return ""
            # Ask the normal engine in the live parent scope, without a user grant.
            decision = evaluate(call, spec)
            if decision.outcome != PermissionOutcome.ALLOW or decision.required_mode:
                return "父会话权限限制：" + (decision.message or decision.code)
        return ""


class Subagents:
    def __init__(self, host):
        self._host = host
        self._lock = threading.Lock()
        self._active: set[str] = set()

    def spec(self, request, plan, *, remaining_rounds: Callable[[], Optional[int]] | None = None,
             budget: DelegationBudget | None = None) -> ToolSpec:
        # The parent runtime retains usage across additional tool loops in the
        # same turn. A newly assembled tool table cannot reset this allowance.
        usage = budget if budget is not None else DelegationBudget()

        def record_step():
            usage.used_rounds += 1

        def run(args, stopped):
            task = args.get("task")
            if not isinstance(task, str) or not task.strip() or len(task) > 6000 or set(args) != {"task"}:
                return ToolResult(False, "", "请提供 1 至 6000 字符的子任务说明。")
            if tool_context.current() != (request.session_id, request.turn_id):
                return ToolResult(False, "", "委派工具所属轮次已改变。")
            with self._lock:
                if request.session_id in self._active:
                    return ToolResult(False, "", "本会话已有一个子任务正在运行。")
                self._active.add(request.session_id)
            started = time.monotonic()
            try:
                parent_cap = plan.max_rounds if plan.max_rounds is not None else DEFAULT_SUBAGENT_ROUNDS
                rem = remaining_rounds() if remaining_rounds is not None else None
                rounds = parent_cap - usage.used_rounds if rem is None else min(parent_cap - usage.used_rounds, rem)
                seconds = DELEGATION_SECONDS - usage.used_seconds
                if rounds <= 0 or seconds <= 0:
                    return ToolResult(False, "", "subagent_budget_exhausted: 本轮委派预算已用完，请根据已保存的子任务进度继续处理。")
                return self._run(request, plan, task.strip(), stopped,
                                 max_rounds=rounds, seconds=seconds, record_step=record_step)
            finally:
                usage.used_seconds += time.monotonic() - started
                with self._lock:
                    self._active.discard(request.session_id)

        return ToolSpec(
            name="spawn_subagent", display_name="委派子任务",
            description="把独立调研或批处理交给一个有独立上下文的子任务，同步等待并取得摘要及产物引用。"
                        "继承父任务剩余轮次，同轮委派累计最多运行 10 分钟。预算耗尽时返回已有进度和停止原因。"
                        "在 task 中给出所需路径、目标和验收标准。简单查询直接使用对应工具。",
            parameters={"type": "object", "properties": {"task": {"type": "string", "maxLength": 6000}},
                        "required": ["task"], "additionalProperties": False},
            capabilities=ToolCapabilities(), untrusted_output=True, remote_guest_allowed=False,
            handler=lambda args: run(args, lambda: False), cancellable_handler=run,
        )

    def _run(self, request, plan, task, stopped, *, max_rounds, seconds, record_step):
        parent = self._host.get_session(request.session_id)
        if not parent or parent.get("parent_session_id") or stopped():
            return ToolResult(False, "", "父任务已停止或不能继续委派。")
        deadline = time.monotonic() + seconds
        def expired():
            return stopped() or time.monotonic() >= deadline

        grant = Delegation(request.session_id, request.turn_id, request.workspace_root,
                           {s.name: s for s in plan.registry.list_specs() if s.name in TOOLS},
                           expired, max_rounds, turn_tainted(), deadline)
        done = threading.Event()
        child_tainted = threading.Event()
        partial_output = ""
        steps = 0

        def on_delta(text):
            nonlocal partial_output
            partial_output = (partial_output + text)[-2000:]

        def on_step_start():
            nonlocal steps
            steps += 1
            record_step()

        def finished(_status):
            if turn_tainted():
                child_tainted.set()
            done.set()

        try:
            child = self._host.start_agent(
                parent["agent_target_id"], content=task, title=task[:80],
                system_prompt="完成交给你的子任务，用简短摘要说明结果、证据和未完成事项。",
                workspace_id=parent["workspace_id"], kind="subagent", parent_session_id=request.session_id,
                parent_turn_id=request.turn_id, mode=request.mode, timeout=request.timeout,
                max_tokens=min(request.max_tokens or MAX_OUTPUT_TOKENS, MAX_OUTPUT_TOKENS),
                harness_spec={"runtimeKind": "chat_api", "approvalAvailable": False, "pauseOnToolBudget": True},
                events=RuntimeEvents(on_finished=finished, on_delta=on_delta, on_step_start=on_step_start),
                delegation=grant,
            )
        except RuntimeLaunchError as exc:
            return ToolResult(False, "", f"子任务启动失败（{exc.session_id} / {exc.turn_id}）：{redact_text(exc)}")

        sid, tid = child["sessionId"], child["turnId"]
        reason = ""
        stop_reason = ""
        try:
            while not done.wait(0.1):
                if expired():
                    stop_reason = "parent_cancelled" if stopped() else "time_budget_exhausted"
                    reason = "父任务已取消" if stopped() else "子任务时间预算已用完，已有进度和产物已保留。"
                    self._host.cancel_turn(tid)
                    break
            outcome = self._host.wait_for_turn(tid, timeout=0)
            if not outcome["ok"] and not stop_reason:
                if stopped():
                    stop_reason, reason = "parent_cancelled", "父任务已取消"
                elif time.monotonic() >= deadline:
                    stop_reason, reason = "time_budget_exhausted", "子任务时间预算已用完，已有进度和产物已保留。"
                else:
                    error = outcome.get("error", "")
                    stop_reason = next((code for code in ("tool_round_limit", "tool_context_limit", "tool_no_progress")
                                        if error.startswith(code + ":")), outcome["status"])
        finally:
            if not done.is_set() and not reason:
                self._host.cancel_turn(tid)
        if child_tainted.is_set():
            mark_tainted()
        receipts = artifacts.page(sid, limit=8)["items"]
        recent = tool_evidence.page(sid, limit=5)["items"]
        payload = {"sessionId": sid, "turnId": tid, "status": outcome["status"],
                   "stopReason": stop_reason or outcome["status"],
                   "summary": redact_text(reason or outcome["error"] or outcome["response"], limit=2000),
                   "progress": redact_text(outcome["response"] or partial_output, limit=2000),
                   "budget": {"maxRounds": max_rounds, "usedRounds": steps, "seconds": round(seconds, 2)},
                   "recentTools": [{"name": item["tool_name"], "status": item["status"],
                                    "summary": redact_text(item["result_summary"] or item["error"], limit=500)}
                                   for item in reversed(recent)],
                   "artifacts": [{"id": item["id"], "path": redact_text(item["path"], limit=240)}
                                 for item in receipts]}
        content = json.dumps(payload, ensure_ascii=False)
        ok = outcome["ok"] and not reason
        return ToolResult(ok, content, "" if ok else content)

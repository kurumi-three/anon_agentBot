"""Single-level child sessions scoped to the lifetime and budget of one parent turn."""
from __future__ import annotations

import json
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextvars import copy_context
from dataclasses import dataclass, field
from typing import Callable, Optional

from personai.agent import artifacts, tool_context, tool_evidence
from personai.agent.runtime import RuntimeEvents, RuntimeLaunchError
from personai.common.redaction import redact_text
from personai.providers.model_config import ModelConfig, is_non_chat_model, load_providers
from personai.security.injection import mark_tainted, turn_tainted
from personai.tools.capabilities import ToolCapabilities
from personai.tools.policy_engine import PermissionOutcome
from personai.tools.types import ToolResult, ToolSpec


TOOLS = frozenset({"list_files", "read_file", "search_workspace", "web_search", "web_fetch",
                   "write_file", "edit_file", "run_command"})
REVIEW_TOOLS = frozenset({"list_files", "read_file", "search_workspace", "web_search", "web_fetch"})
DELEGATION_SECONDS = 600
DEFAULT_SUBAGENT_ROUNDS = 32
MAX_OUTPUT_TOKENS = 2048


def _review_config(selector: str) -> ModelConfig:
    providers = [p for p in load_providers()
                 if p.id and p.enabled and p.base_url and p.model and not is_non_chat_model(p.model, p.name)]
    matches = [p for p in providers if p.id == selector]
    if not matches:
        key = selector.casefold()
        matches = [p for p in providers if key in (p.name.casefold(), p.model.casefold())]
    if len(matches) == 1:
        return matches[0].as_model_config()
    if matches:
        raise ValueError("审查模型名称匹配多个配置，请指定配置 ID：" + "、".join(p.id for p in matches))
    choices = "、".join(f"{p.name or p.model} ({p.id})" for p in providers)
    raise ValueError("找不到已启用的审查模型。可选配置：" + (choices or "无，请先在语言模型设置中配置。"))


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

    review_config: ModelConfig | None = field(default=None, repr=False, compare=False)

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


@dataclass
class _ReadBatch:
    executor: ThreadPoolExecutor
    cancel: threading.Event = field(default_factory=threading.Event)
    futures: list[Future] = field(default_factory=list)


class Subagents:
    def __init__(self, host):
        self._host = host
        self._lock = threading.Lock()
        self._active: set[str] = set()
        self._batches: dict[tuple[str, str], _ReadBatch] = {}

    def spec(self, request, plan, *, remaining_rounds: Callable[[], Optional[int]] | None = None,
             budget: DelegationBudget | None = None) -> ToolSpec:
        # The parent runtime retains usage across additional tool loops in the
        # same turn. A newly assembled tool table cannot reset this allowance.
        usage = budget if budget is not None else DelegationBudget()

        def record_step():
            usage.used_rounds += 1

        def run(args, stopped):
            if "tasks" in args or "collect" in args:
                key = (request.session_id, request.turn_id)
                if tool_context.current() != key:
                    return ToolResult(False, "", "委派工具所属轮次已改变。")
                if set(args) == {"collect"} and args["collect"] is True:
                    return self._collect(key, stopped)
                tasks = args.get("tasks")
                if (set(args) != {"tasks"} or not isinstance(tasks, list) or not 1 <= len(tasks) <= 3
                        or any(not isinstance(t, str) or not t.strip() or len(t) > 6000 for t in tasks)):
                    return ToolResult(False, "", "请传入 1 至 3 个只读 tasks，或单独传 collect=true 收取本轮结果。")
                return self._start_batch(request, plan, tasks, stopped, usage, remaining_rounds)
            task = args.get("task")
            if not isinstance(task, str) or not task.strip() or len(task) > 6000 or set(args) - {"task", "review_model"}:
                return ToolResult(False, "", "请提供 1 至 6000 字符的子任务说明。")
            review = None
            if "review_model" in args:
                selector = args["review_model"]
                if not isinstance(selector, str) or not selector.strip():
                    return ToolResult(False, "", "review_model 需要填写模型名、配置名称或配置 ID。")
                try:
                    review = _review_config(selector.strip())
                except (OSError, ValueError) as exc:
                    return ToolResult(False, "", str(exc))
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
                                 max_rounds=rounds, seconds=seconds, record_step=record_step, review=review)
            finally:
                usage.used_seconds += time.monotonic() - started
                with self._lock:
                    self._active.discard(request.session_id)

        return ToolSpec(
            name="spawn_subagent", display_name="委派子任务",
            description="把独立调研或批处理交给一个有独立上下文的子任务，同步等待并取得摘要及产物引用。"
                        "继承父任务剩余轮次，同轮委派累计最多运行 10 分钟。预算耗尽时返回已有进度和停止原因。"
                        "task 同步执行。用 tasks 数组在后台并行启动 1 至 3 个只读子任务，主任务可继续工作。"
                        "完成答复前，用 collect=true 等待并收取这批回执。三个参数 task、tasks、collect 只选其一。"
                        "用户点名审查模型时用 review_model 指定，向它提供待审文件或改动及原始要求。",
            parameters={"type": "object", "properties": {
                            "task": {"type": "string", "maxLength": 6000},
                            "tasks": {"type": "array", "items": {"type": "string", "maxLength": 6000},
                                      "minItems": 1, "maxItems": 3, "description": "需要并行执行的独立只读任务。"},
                            "collect": {"type": "boolean", "description": "传 true 等待并收取后台批次结果。"},
                            "review_model": {"type": "string", "description": "只读审查用的已启用语言模型配置 ID、配置名称或模型名。省略时按普通子任务委派。"},
                        },
                        "additionalProperties": False},
            capabilities=ToolCapabilities(), untrusted_output=True, remote_guest_allowed=False,
            handler=lambda args: run(args, lambda: False), cancellable_handler=run,
        )

    def _start_batch(self, request, plan, tasks, stopped, usage, remaining_rounds):
        key = (request.session_id, request.turn_id)
        count = len(tasks)
        with self._lock:
            if request.session_id in self._active:
                return ToolResult(False, "", "已有子任务在运行，请先收取上一批回执。")
            cap = plan.max_rounds if plan.max_rounds is not None else DEFAULT_SUBAGENT_ROUNDS
            rounds = cap - usage.used_rounds
            remaining = remaining_rounds() if remaining_rounds else None
            if remaining is not None:
                rounds = min(rounds, remaining)
            seconds = (DELEGATION_SECONDS - usage.used_seconds) / count
            if rounds < count or seconds <= 0 or stopped():
                return ToolResult(False, "", "subagent_budget_exhausted: 当前额度不足以启动这批任务。")
            batch = _ReadBatch(ThreadPoolExecutor(max_workers=count, thread_name_prefix="subagent-read"))
            self._active.add(key[0])
            self._batches[key] = batch

            def step():
                with self._lock:
                    usage.used_rounds += 1

            def work(task, allowance):
                started = time.monotonic()
                try:
                    result = self._run(request, plan, task.strip(), lambda: batch.cancel.is_set() or stopped(),
                                       max_rounds=allowance, seconds=seconds, record_step=step, read_only=True)
                    return result, turn_tainted()
                except Exception as exc:
                    return ToolResult(False, "", f"子任务执行失败（{type(exc).__name__}）。"), turn_tainted()
                finally:
                    with self._lock:
                        usage.used_seconds += time.monotonic() - started

            try:
                for index, task in enumerate(tasks):
                    allowance = rounds // count + int(index < rounds % count)
                    batch.futures.append(batch.executor.submit(copy_context().run, work, task, allowance))
            except Exception:
                batch.cancel.set()
                # Started workers acquire this lock while recording their final usage.
                # Leave the batch owned by this turn until collect or settlement.
                raise
        return ToolResult(True, f"已启动 {count} 个后台只读子任务。本轮结束前调用 collect=true 收取回执。")

    def _collect(self, key, stopped):
        with self._lock:
            batch = self._batches.get(key)
        if batch is None:
            return ToolResult(False, "", "本轮没有待收取的后台子任务。")
        while wait(batch.futures, timeout=0.1).not_done:
            if stopped():
                batch.cancel.set()
        try:
            receipts = []
            for index, future in enumerate(batch.futures):
                result, tainted = future.result()
                if tainted:
                    mark_tainted()
                try:
                    receipt = json.loads(result.content)
                except ValueError:
                    receipt = {"summary": result.error or result.content}
                receipts.append({"index": index + 1, "ok": result.ok, "receipt": receipt})
            # Partial results remain available when a sibling failed.
            return ToolResult(True, json.dumps(receipts, ensure_ascii=False))
        finally:
            self.close_batch(*key)

    def close_batch(self, session_id, turn_id):
        key = (session_id, turn_id)
        with self._lock:
            batch = self._batches.get(key)
            if batch is None:
                return
            batch.cancel.set()
        batch.executor.shutdown(wait=True)
        with self._lock:
            if self._batches.get(key) is batch:
                del self._batches[key]
                self._active.discard(session_id)

    def _run(self, request, plan, task, stopped, *, max_rounds, seconds, record_step,
             review: ModelConfig | None = None, read_only: bool = False):
        parent = self._host.get_session(request.session_id)
        if not parent or parent.get("parent_session_id") or stopped():
            return ToolResult(False, "", "父任务已停止或不能继续委派。")
        deadline = time.monotonic() + seconds
        def expired():
            return stopped() or time.monotonic() >= deadline

        allowed_tools = REVIEW_TOOLS if review or read_only else TOOLS
        grant = Delegation(request.session_id, request.turn_id, request.workspace_root,
                           {s.name: s for s in plan.registry.list_specs() if s.name in allowed_tools},
                           expired, max_rounds, turn_tainted(), deadline, review)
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

        prompt = "完成交给你的子任务，用简短摘要说明结果、证据和未完成事项。"
        spec = {"runtimeKind": "chat_api", "approvalAvailable": False, "pauseOnToolBudget": True}
        if read_only:
            prompt = "只读调查交给你的子任务，简要报告结论、证据以及未核实的部分。"
        if review:
            prompt = "独立审查交付内容，对照原始要求核对证据，报告具体问题、文件位置和未验证项。"
            spec["reviewModel"] = {"providerId": review.provider_id, "model": review.model}
        review_secrets = (review.api_key,) if review and review.api_key else ()
        try:
            child = self._host.start_agent(
                parent["agent_target_id"], content=task, title=task[:80],
                system_prompt=prompt,
                workspace_id=parent["workspace_id"], kind="subagent", parent_session_id=request.session_id,
                parent_turn_id=request.turn_id, mode=request.mode, timeout=request.timeout,
                max_tokens=min(request.max_tokens or MAX_OUTPUT_TOKENS, MAX_OUTPUT_TOKENS),
                harness_spec=spec,
                events=RuntimeEvents(on_finished=finished, on_delta=on_delta, on_step_start=on_step_start),
                delegation=grant,
            )
        except RuntimeLaunchError as exc:
            return ToolResult(False, "", f"子任务启动失败（{exc.session_id} / {exc.turn_id}）：{redact_text(exc, secrets=review_secrets)}")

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
                   "summary": redact_text(reason or outcome["error"] or outcome["response"], secrets=review_secrets, limit=2000),
                   "progress": redact_text(outcome["response"] or partial_output, secrets=review_secrets, limit=2000),
                   "budget": {"maxRounds": max_rounds, "usedRounds": steps, "seconds": round(seconds, 2)},
                   "recentTools": [{"name": item["tool_name"], "status": item["status"],
                                    "summary": redact_text(item["result_summary"] or item["error"], secrets=review_secrets, limit=500)}
                                   for item in reversed(recent)],
                   "artifacts": [{"id": item["id"], "path": redact_text(item["path"], secrets=review_secrets, limit=240)}
                                 for item in receipts]}
        if review:
            payload["reviewModel"] = spec["reviewModel"]
        content = json.dumps(payload, ensure_ascii=False)
        ok = outcome["ok"] and not reason
        return ToolResult(ok, content, "" if ok else content)

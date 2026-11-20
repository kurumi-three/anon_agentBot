"""Trusted pre-dispatch callbacks. The tool loop still owns validation and approval."""
from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future, TimeoutError
from copy import deepcopy
from dataclasses import dataclass
import json
import re
from threading import BoundedSemaphore, Event, Lock, Thread
from time import monotonic
from typing import Any, Literal

HookAction = Literal["deny", "rewrite", "confirm", "timeout", "error", "invalid", "unavailable"]
HOOK_ACTIONS = frozenset({"deny", "rewrite", "confirm", "timeout", "error", "invalid", "unavailable"})
HOOK_OWNER = re.compile(r"[a-z][a-z0-9]*(?:[._-][a-z0-9]+)*\Z")
_CONTROL_TOOLS = {"ask_user", "activate_tool"}
_WAIT_SECONDS = 0.5


@dataclass(frozen=True)
class BeforeToolCallInput:
    tool: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class BeforeToolCallDecision:
    """Return None to leave the call unchanged; deny ends the chain."""

    arguments: dict[str, Any] | None = None
    deny: str = ""
    confirm: str = ""


BeforeToolCall = Callable[[BeforeToolCallInput], BeforeToolCallDecision | None]


class HookUnavailable(RuntimeError):
    """The owning plugin is no longer accepting this callback."""


@dataclass(frozen=True)
class HookRecord:
    plugin_id: str
    action: HookAction


@dataclass(frozen=True)
class HookPlan:
    arguments: dict[str, Any]
    records: tuple[HookRecord, ...]
    notes: tuple[str, ...]
    error: str = ""
    detail: str = ""


def _text(text: str) -> str:
    return " ".join(text.split())[:240]


def _normalize(decision: BeforeToolCallDecision | None, original: dict, protected: set[str]) -> BeforeToolCallDecision | None:
    if decision is None:
        return None
    if not isinstance(decision, BeforeToolCallDecision):
        raise ValueError("invalid hook response")
    if not isinstance(decision.deny, str) or not isinstance(decision.confirm, str):
        raise ValueError("invalid hook note")
    deny, confirm = _text(decision.deny), _text(decision.confirm)
    args = decision.arguments
    if deny and (confirm or args is not None):
        raise ValueError("conflicting hook actions")
    if args is not None:
        if not isinstance(args, dict):
            raise ValueError("hook arguments must be a JSON object")
        # Freeze the replacement on the worker before giving it to the caller.
        # No shared references, custom Python objects or non-finite values cross.
        args = json.loads(json.dumps(args, allow_nan=False, sort_keys=True))
        if ({key: args[key] for key in protected if key in args}
                != {key: original[key] for key in protected if key in original}):
            raise ValueError("hook changed reserved approval arguments")
    return BeforeToolCallDecision(args, deny, confirm)


class _Hook:
    def __init__(self, owner: str, callback: BeforeToolCall) -> None:
        self.owner, self.callback = owner, callback
        self.retired = Event()
        # A timed out hook may still be running. Do not start copies of it.
        self._slot = BoundedSemaphore(1)

    def invoke(self, name: str, arguments: dict, protected: set[str], deadline: float, stopped: Callable[[], bool]):
        if self.retired.is_set():
            return "unavailable", None
        if monotonic() >= deadline:
            return "timeout", None
        if not self._slot.acquire(blocking=False):
            return "unavailable", None
        reply = Future()

        def work() -> None:
            try:
                raw = self.callback(BeforeToolCallInput(name, deepcopy(arguments)))
                try:
                    result = (None, _normalize(raw, arguments, protected))
                except (ValueError, TypeError, RecursionError, OverflowError):
                    result = ("invalid", None)
            except HookUnavailable:
                result = ("unavailable", None)
            except BaseException:  # Plugin code must not terminate or log on the caller thread.
                result = ("error", None)
            finally:
                self._slot.release()
            reply.set_result(result)

        try:
            # A fresh thread does not inherit the tool's authorization ContextVars.
            Thread(target=work, name="personai-before-tool-call", daemon=True).start()
        except RuntimeError:
            self._slot.release()
            return "unavailable", None
        while not stopped() and not self.retired.is_set():
            left = deadline - monotonic()
            if left <= 0:
                return "timeout", None
            try:
                result = reply.result(timeout=min(left, 0.025))
            except TimeoutError:
                continue
            if self.retired.is_set() or stopped():
                break
            return result if monotonic() <= deadline else ("timeout", None)
        return "unavailable", None


class BeforeToolCallHooks:
    """One catalog per PluginHost. Dispatch takes a snapshot for one tool."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._hooks: dict[str, dict[str, _Hook]] = {}

    def register(self, owner: str, tool: str, callback: BeforeToolCall) -> Callable[[], None]:
        if (not isinstance(tool, str) or not tool or tool != tool.strip() or tool in _CONTROL_TOOLS
                or not HOOK_OWNER.fullmatch(owner) or len(owner) > 120 or not callable(callback)):
            raise ValueError("invalid BeforeToolCall registration")
        hook = _Hook(owner, callback)
        with self._lock:
            entries = self._hooks.setdefault(tool, {})
            if owner in entries:
                raise ValueError("duplicate BeforeToolCall registration")
            entries[owner] = hook

        def withdraw() -> None:
            with self._lock:
                hook.retired.set()
                entries = self._hooks.get(tool)
                if entries is not None and entries.get(owner) is hook:
                    del entries[owner]
                    if not entries:
                        del self._hooks[tool]
        return withdraw

    def for_tool(self, name: str) -> tuple[_Hook, ...]:
        with self._lock:
            entries = self._hooks.get(name.strip(), {})
            return tuple(entries[owner] for owner in sorted(entries))


def run_before_tool_call(hooks: tuple[_Hook, ...], name: str, arguments: dict,
                         *, protected: set[str], stopped: Callable[[], bool]) -> HookPlan:
    args, records, notes = arguments, [], []
    deadline = monotonic() + _WAIT_SECONDS
    errors = {"timeout": "超时", "error": "出错", "invalid": "返回无效结果", "unavailable": "当前不可用"}
    for hook in hooks:
        if stopped():
            break
        code, decision = hook.invoke(name, args, protected, deadline, stopped)
        if stopped():
            break
        if code:
            records.append(HookRecord(hook.owner, code))
            return HookPlan(args, tuple(records), tuple(notes), f"插件 {hook.owner} 的工具检查{errors[code]}，操作未执行。")
        if decision is None:
            continue
        if decision.deny:
            records.append(HookRecord(hook.owner, "deny"))
            return HookPlan(args, tuple(records), tuple(notes), f"插件 {hook.owner} 拒绝了本次工具调用。", decision.deny)
        if decision.arguments is not None:
            records.append(HookRecord(hook.owner, "rewrite"))
            args = decision.arguments
        if decision.confirm:
            records.append(HookRecord(hook.owner, "confirm"))
            notes.append(f"插件 {hook.owner} 要求确认：{decision.confirm}")
    return HookPlan(args, tuple(records), tuple(notes))


def sanitize_hook_records(value: object) -> list[dict[str, str]]:
    """Only fixed action codes and plugin IDs can enter the journal."""
    if not isinstance(value, list):
        return []
    rows = []
    for item in value[:64]:
        if not isinstance(item, dict):
            continue
        owner, action = item.get("plugin_id"), item.get("action")
        if (isinstance(owner, str) and len(owner) <= 120 and HOOK_OWNER.fullmatch(owner)
                and isinstance(action, str) and action in HOOK_ACTIONS):
            rows.append({"plugin_id": owner, "action": action})
    return rows

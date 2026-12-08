"""Tool registry: register specs, export OpenAI schemas, execute by name."""
from __future__ import annotations

import json
import threading
import weakref
from typing import Any, Callable, Optional

from personai.common.log import get_logger
from .policy import PathSandboxError, sandbox_error_text
from .types import ToolCall, ToolResult, ToolSpec

_log = get_logger("tools.registry")


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec, *, replace: bool = False) -> None:
        name = str(spec.name or "").strip()
        if not name:
            raise ValueError("tool name is required")
        if name in self._tools and not replace:
            raise ValueError(f"tool already registered: {name}")
        from .capabilities import ToolCapabilities, file_tool
        from .file_sandbox import RESERVED
        if not isinstance(spec.capabilities, ToolCapabilities):
            raise ValueError(f'tool {name} must explicitly declare capabilities')
        spec.capabilities.validate()
        if type(spec.parallel_read) is not bool:
            raise ValueError(f'tool {name} has an invalid parallel_read flag')
        caps = spec.capabilities
        if spec.parallel_read and (
            caps.filesystem not in ('none', 'read') or caps.process or caps.desktop
            or any(not item.endswith('.read') for item in caps.data)
            or (caps.network and (caps.filesystem != 'none' or caps.data))
        ):
            raise ValueError(f'tool {name} cannot declare parallel reads with these capabilities')
        if file_tool(spec) != callable(spec.file_targets):
            raise ValueError(f'tool {name} must declare matching filesystem targets')
        properties = spec.parameters.get('properties', {}) if isinstance(spec.parameters, dict) else {}
        if RESERVED.intersection(properties):
            raise ValueError(f'tool {name} uses reserved permission parameters')
        # Keep the caller's spec object: approvals match it by identity
        # (approval.is_authorized), so it is never replaced with a copy here.
        if spec.untrusted_output is not None and type(spec.untrusted_output) is not bool:
            raise ValueError(f'tool {name} has an invalid untrusted_output flag')
        self._tools[name] = spec

    def output_untrusted(self, name: str) -> Optional[bool]:
        """Whether a registered tool's output is external content. The tool's own
        flag wins; an unset flag takes the built-in default name list."""
        spec = self.get(name)
        if spec is None:
            return None
        if spec.untrusted_output is not None:
            return spec.untrusted_output
        from personai.security.injection import UNTRUSTED_TOOLS
        return spec.name in UNTRUSTED_TOOLS

    def copy(self) -> "ToolRegistry":
        """A new registry with the same spec objects in the same order. The specs
        are shared, not copied: approvals match a spec by identity."""
        other = ToolRegistry()
        other._tools = dict(self._tools)
        return other

    def without(self, names) -> "ToolRegistry":
        """Like copy(), leaving out these names."""
        other = ToolRegistry()
        other._tools = {name: spec for name, spec in self._tools.items() if name not in names}
        return other

    def get(self, name: str) -> Optional[ToolSpec]:
        return self._tools.get(str(name or "").strip())

    def list_specs(self) -> list[ToolSpec]:
        return [self._tools[k] for k in sorted(self._tools)]

    def openai_tools(self) -> list[dict[str, Any]]:
        return [spec.openai_tool() for spec in self.list_specs()]

    def split_for_activation(self, activated) -> tuple[list[dict[str, Any]], list["ToolSpec"]]:
        """0015: full definitions for the model this turn, plus the catalogue.

        A deferred tool is sent in full only once its name is in ``activated``;
        until then it appears in the catalogue (name and summary) only. Tools
        that are not deferred are always sent in full, as before.
        """
        full, catalogue = [], []
        for spec in self.list_specs():
            if getattr(spec, "deferred", False) and spec.name not in activated:
                catalogue.append(spec)
            else:
                full.append(spec.openai_tool())
        return full, catalogue

    def validate_arguments(self, call: ToolCall) -> Optional[ToolResult]:
        """Check required top-level keys, not a replacement for schema validation.

        Optional domain preflight runs before approval; handlers still validate
        at execution. Missing data is not permission to guess.
        """
        spec = self.get(call.name)
        if spec is None:
            return None
        if not isinstance(call.arguments, dict):
            return ToolResult(ok=False, content="", error="Tool arguments must be an object; nothing executed.",
                              name=call.name, call_id=call.id)
        from .file_sandbox import RESERVED
        from .capabilities import file_tool
        if not file_tool(spec) and RESERVED.intersection(call.arguments):
            return ToolResult(False, '', '这个工具不支持文件权限参数', name=call.name, call_id=call.id)
        target = call.arguments.get('sandbox_permissions')
        reason = call.arguments.get('justification')
        if ('sandbox_permissions' in call.arguments and (not isinstance(target, str) or target not in ('workspace-write', 'danger-full-access'))
                or 'justification' in call.arguments and (not isinstance(reason, str) or not reason.strip() or len(reason) > 400)
                or 'justification' in call.arguments and target is None):
            return ToolResult(False, '', '权限参数无效；未执行操作', name=call.name, call_id=call.id)
        schema = spec.openai_tool()['function']['parameters']
        required = schema.get("required", [])
        if not isinstance(required, list):
            return None
        missing = [key for key in required if isinstance(key, str) and key not in call.arguments]
        if not missing:
            if spec.argument_error is not None:
                try:
                    args = {key: value for key, value in call.arguments.items() if key not in RESERVED}
                    error = spec.argument_error(args)
                    if not isinstance(error, str):
                        raise TypeError('Invalid preflight result')
                except Exception:
                    error = '工具参数预检失败；未申请授权，也未执行操作。'
                if error:
                    return ToolResult(False, '', error, name=call.name, call_id=call.id)
            return None
        return ToolResult(ok=False, content="", name=call.name, call_id=call.id,
                          error=json.dumps({"status": "needs_input", "missing": missing,
                              "message": "Nothing executed. Use existing context to fill required parameters. "
                                         "If unavailable, ask the user; do not invent values or approval."},
                              ensure_ascii=False))

    def execute(self, call: ToolCall, *, should_stop: Optional[Callable[[], bool]] = None) -> ToolResult:
        result = self._execute(call, should_stop=should_stop)
        # Every exit, including policy rejections and handler errors, carries the
        # tool's trust flag so as_tool_message treats success and error text alike.
        if result.untrusted is None:
            result.untrusted = self.output_untrusted(call.name)
        return result

    def _execute(self, call: ToolCall, *, should_stop: Optional[Callable[[], bool]] = None) -> ToolResult:
        name = str(call.name or "").strip()
        spec = self.get(name)
        if spec is None:
            return ToolResult(
                ok=False,
                content="",
                error=f"unknown tool: {name}",
                name=name,
                call_id=call.id,
            )
        invalid = self.validate_arguments(call)
        if invalid is not None:
            return invalid
        handler_executed = False
        try:
            from .file_sandbox import RESERVED
            from .policy_engine import get_policy_engine, PermissionOutcome
            from .approval import authorization_active, is_authorized, consume_authorization
            from personai.agent.tool_context import optional_current, recovery_refusal
            decision = get_policy_engine().evaluate(call, spec)
            if decision.outcome == PermissionOutcome.DENY:
                return decision.rejection(call)
            if authorization_active() and not is_authorized(spec, decision):
                return ToolResult(False, '', '操作、工具或会话权限已变化，原授权不再适用；操作没有执行',
                                  name=name, call_id=call.id)
            # Unbound direct calls are trusted library calls, as before. Every
            # managed turn needs the runtime's exact authorization snapshot.
            if (decision.outcome == PermissionOutcome.ASK and optional_current() is not None
                    and not is_authorized(spec, decision)):
                return decision.rejection(call)
            args = {key: value for key, value in call.arguments.items() if key not in RESERVED}
            if should_stop and should_stop():
                return ToolResult(ok=False, content="", error="Cancelled before execution",
                                  name=name, call_id=call.id)
            if authorization_active() and not consume_authorization(spec, decision):
                return ToolResult(False, '', '本次操作授权已失效或已使用，操作没有执行',
                                  name=name, call_id=call.id)
            refusal = recovery_refusal(call, spec)
            if refusal:
                return ToolResult(False, '', refusal, name=name, call_id=call.id)
            handler_executed = True
            result = (spec.cancellable_handler(args, should_stop or (lambda: False))
                      if spec.cancellable_handler else spec.handler(args))
        except Exception as exc:  # noqa: BLE001
            from .ask_user import QuestionTimedOut
            if isinstance(exc, QuestionTimedOut):
                raise
            if isinstance(exc, PathSandboxError):
                # 沙箱拒绝是预期结果，不是工具坏了：不打 warning 刷日志，
                # 但要给模型可执行的下一步，否则它只会向用户复述错误。
                return ToolResult(
                    ok=False,
                    content="",
                    error=sandbox_error_text(exc),
                    handler_executed=handler_executed,
                    name=name,
                    call_id=call.id,
                )
            _log.warning("tool %s failed: %s", name, exc)
            return ToolResult(
                ok=False,
                content="",
                error=f"{type(exc).__name__}: {exc}",
                handler_executed=handler_executed,
                name=name,
                call_id=call.id,
            )
        if not isinstance(result, ToolResult):
            return ToolResult(
                ok=True,
                content=str(result),
                handler_executed=handler_executed,
                name=name,
                call_id=call.id,
            )
        result.handler_executed = handler_executed
        # ensure identity fields
        if not result.name:
            result.name = name
        if not result.call_id:
            result.call_id = call.id
        return result


_default_registry: Optional[ToolRegistry] = None
_registry_revision = 0


_models: Optional[Callable[[], Any]] = None


def set_tool_models(models: Callable[[], Any]) -> None:
    """Model resolver for tools that call a model (skill review, project study).

    Set by the application assembly; tools call it per use, so a stopped model
    plugin refuses the call. Tools fail closed while it is unset.
    """
    global _models
    _models = models


def tool_models() -> Any:
    if _models is None:
        raise RuntimeError('工具的模型服务尚未装配')
    return _models()


class _Contribution:
    """One start of one plugin's tools. A new start is a new object, so tools
    from an earlier start never count as live again (decision 0014 step 0)."""

    __slots__ = ('owner', 'register', 'live')

    def __init__(self, owner: str, register: Callable[[ToolRegistry], None]) -> None:
        self.owner, self.register, self.live = owner, register, True


# Tool contributions from running first-party plugins (decision 0013): owner ->
# the current start, whose builder registers that plugin's tools into a
# registry being built. Builders, not spec objects, so each rebuild reads
# current settings.
_contributions: dict[str, _Contribution] = {}
# id(spec) -> (start that registered it, weak reference) for every contributed
# spec. A turn may still hold a spec after its plugin stopped, or after it
# stopped and started again; contributed_owner() lets the policy engine refuse
# it. Weak, so rebuilt tables do not accumulate; the reference also makes the
# id check exact.
_contributed_specs: dict[int, tuple[_Contribution, "weakref.ref[ToolSpec]"]] = {}
_contributions_lock = threading.Lock()


def contribute_tools(owner: str, register: Callable[[ToolRegistry], None]) -> Callable[[], None]:
    """Add a plugin's tools to the default table until the returned function is
    called (on plugin stop). The table is rebuilt on either change. Each call
    is a new start: tools registered under an earlier start stay refused."""
    if not owner or not callable(register):
        raise ValueError('工具贡献需要所属插件和注册函数')
    start = _Contribution(owner, register)
    with _contributions_lock:
        if owner in _contributions:
            raise ValueError(f'插件 {owner} 已登记工具')
        _contributions[owner] = start
    invalidate_default_registry()

    def withdraw() -> None:
        with _contributions_lock:
            start.live = False
            if _contributions.get(owner) is start:
                del _contributions[owner]
        invalidate_default_registry()
    return withdraw


def contributed_owner(spec: ToolSpec) -> tuple[str, bool]:
    """(owning plugin, registered by its current start) for a contributed spec
    object; ("", True) for anything else."""
    with _contributions_lock:
        entry = _contributed_specs.get(id(spec))
        if entry is None or entry[1]() is not spec:
            return '', True
        return entry[0].owner, entry[0].live


def _register_contributions(reg: ToolRegistry) -> None:
    with _contributions_lock:
        starts = list(_contributions.values())
    for start in starts:
        part = ToolRegistry()
        try:
            start.register(part)
        except Exception:  # noqa: BLE001 - one plugin's tools must not break the table
            _log.warning("插件 %s 的工具注册失败", start.owner, exc_info=True)
            continue
        accepted = []
        with _contributions_lock:
            if not start.live:
                continue  # withdrawn meanwhile
            for key in [k for k, (_s, ref) in _contributed_specs.items() if ref() is None]:
                del _contributed_specs[key]
            for spec in part._tools.values():
                entry = _contributed_specs.get(id(spec))
                if entry is not None and entry[1]() is spec and entry[0] is not start:
                    # A builder handing back an object from an earlier start:
                    # it stays bound to that start and is not offered again.
                    _log.warning("插件 %s 复用了上一次启动的工具对象 %s，已忽略", start.owner, spec.name)
                    continue
                _contributed_specs[id(spec)] = (start, weakref.ref(spec))
                accepted.append(spec)
        for spec in accepted:
            reg.register(spec, replace=True)


def get_default_registry() -> ToolRegistry:
    """Process-wide registry with builtin tools (lazy)."""
    global _default_registry
    if _default_registry is None:
        revision = _registry_revision
        from .builtin import register_builtin_tools

        reg = ToolRegistry()
        register_builtin_tools(reg)
        # Gal 的游戏窗口工具由插件 builtin.gal 提供（0013），见 _register_contributions。
        from .documents import register_document_tool
        register_document_tool(reg)
        from .file_edit import register_file_edit_tools
        register_file_edit_tools(reg)
        try:
            import importlib

            importlib.import_module("personai.tools.command").maybe_register_command_tool(reg)
        except Exception:  # noqa: BLE001
            _log.warning("命令工具注册失败", exc_info=True)
        try:
            from .web import maybe_register_web_tools

            maybe_register_web_tools(reg)
        except Exception:  # noqa: BLE001
            _log.warning("webAccess 工具注册失败", exc_info=True)
        try:
            from .learn_skill import maybe_register_learn_skill_tool

            maybe_register_learn_skill_tool(reg)
        except Exception:  # noqa: BLE001
            _log.warning("learnSkill 工具注册失败", exc_info=True)
        try:
            from .schedule import maybe_register_schedule_tools

            maybe_register_schedule_tools(reg)
        except Exception:  # noqa: BLE001
            _log.warning("schedule 工具注册失败", exc_info=True)
        # First-party plugins (decision 0013), before third-party ones.
        _register_contributions(reg)
        try:
            from ..plugins.manager import get_plugin_manager
            get_plugin_manager().register_tools(reg)
        except Exception:  # Plugin state must not break builtin capabilities.
            _log.warning("插件工具加载失败", exc_info=True)
        # A setting/plugin changed while construction was in flight. Return
        # this snapshot but do not cache it over the invalidation; handlers
        # independently check permission again immediately before execution.
        if revision == _registry_revision:
            _default_registry = reg
        return reg
    return _default_registry


def invalidate_default_registry() -> None:
    """丢弃进程级工具表，下次 get_default_registry() 按最新配置重建。

    各 maybe_register_* 只在构建时读配置，所以改完 app-config 必须调它，
    刚开启的工具才会在下一轮对话里出现（反之刚关闭的立即消失）。
    """
    global _default_registry, _registry_revision
    _registry_revision += 1
    _default_registry = None


def reset_default_registry_for_tests() -> None:
    invalidate_default_registry()

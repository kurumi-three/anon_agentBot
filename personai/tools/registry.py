"""Tool registry: register specs, export OpenAI schemas, execute by name."""
from __future__ import annotations

import json
from typing import Any, Callable, Optional

from ..log import get_logger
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
        self._tools[name] = spec

    def get(self, name: str) -> Optional[ToolSpec]:
        return self._tools.get(str(name or "").strip())

    def list_specs(self) -> list[ToolSpec]:
        return [self._tools[k] for k in sorted(self._tools)]

    def openai_tools(self) -> list[dict[str, Any]]:
        return [spec.openai_tool() for spec in self.list_specs()]

    def validate_arguments(self, call: ToolCall) -> Optional[ToolResult]:
        """Check required top-level keys, not a replacement for schema validation.

        Handlers still own domain validation. Missing data is not permission to
        guess; the model can obtain it from context or ask the user next turn.
        """
        spec = self.get(call.name)
        if spec is None:
            return None
        if not isinstance(call.arguments, dict):
            return ToolResult(ok=False, content="", error="Tool arguments must be an object; nothing executed.",
                              name=call.name, call_id=call.id)
        schema = spec.parameters if isinstance(spec.parameters, dict) else {}
        required = schema.get("required", [])
        if not isinstance(required, list):
            return None
        missing = [key for key in required if isinstance(key, str) and key not in call.arguments]
        if not missing:
            return None
        return ToolResult(ok=False, content="", name=call.name, call_id=call.id,
                          error=json.dumps({"status": "needs_input", "missing": missing,
                              "message": "Nothing executed. Use existing context to fill required parameters. "
                                         "If unavailable, ask the user; do not invent values or approval."},
                              ensure_ascii=False))

    def execute(self, call: ToolCall, *, should_stop: Optional[Callable[[], bool]] = None) -> ToolResult:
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
        try:
            args = call.arguments if isinstance(call.arguments, dict) else {}
            if should_stop and should_stop():
                return ToolResult(ok=False, content="", error="Cancelled before execution",
                                  name=name, call_id=call.id)
            result = (spec.cancellable_handler(args, should_stop or (lambda: False))
                      if spec.cancellable_handler else spec.handler(args))
        except Exception as exc:  # noqa: BLE001
            _log.warning("tool %s failed: %s", name, exc)
            return ToolResult(
                ok=False,
                content="",
                error=f"{type(exc).__name__}: {exc}",
                name=name,
                call_id=call.id,
            )
        if not isinstance(result, ToolResult):
            return ToolResult(
                ok=True,
                content=str(result),
                name=name,
                call_id=call.id,
            )
        # ensure identity fields
        if not result.name:
            result.name = name
        if not result.call_id:
            result.call_id = call.id
        return result


_default_registry: Optional[ToolRegistry] = None
_registry_revision = 0


def get_default_registry() -> ToolRegistry:
    """Process-wide registry with builtin tools (lazy)."""
    global _default_registry
    if _default_registry is None:
        revision = _registry_revision
        from .builtin import register_builtin_tools

        reg = ToolRegistry()
        register_builtin_tools(reg)
        from .documents import register_document_tool
        register_document_tool(reg)
        try:
            from ..selfedit.tool import maybe_register_selfedit_tool

            maybe_register_selfedit_tool(reg)
        except Exception:  # noqa: BLE001 — selfedit 不可用不拖垮基础工具
            _log.warning("selfedit 工具注册失败", exc_info=True)
        try:
            from ..automation.tools import maybe_register_uiautomation_tools

            maybe_register_uiautomation_tools(reg)
        except Exception:  # noqa: BLE001
            _log.warning("uiAutomation 工具注册失败", exc_info=True)
        try:
            from .web import maybe_register_web_tools

            maybe_register_web_tools(reg)
        except Exception:  # noqa: BLE001
            _log.warning("webAccess 工具注册失败", exc_info=True)
        try:
            from .self_config import maybe_register_self_config_tool

            maybe_register_self_config_tool(reg)
        except Exception:  # noqa: BLE001
            _log.warning("selfConfig 工具注册失败", exc_info=True)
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

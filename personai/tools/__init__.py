"""PersonAI tool calling package (function calling).

Phase 1: read-only builtins + loop for Agent chat_api runtime.
Phase 2: chat_panel reuses the same loop.
"""
from __future__ import annotations

from .loop import run_tool_loop
from .policy import ToolsConfig, is_tools_enabled_for_target, load_tools_config
from .registry import ToolRegistry, get_default_registry, reset_default_registry_for_tests
from .types import ChatCompletionResult, ToolCall, ToolResult, ToolSpec

__all__ = [
    "ChatCompletionResult",
    "ToolCall",
    "ToolResult",
    "ToolSpec",
    "ToolRegistry",
    "ToolsConfig",
    "get_default_registry",
    "reset_default_registry_for_tests",
    "load_tools_config",
    "is_tools_enabled_for_target",
    "run_tool_loop",
]

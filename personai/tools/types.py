"""Tool calling types for PersonAI function-calling loop."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Optional


@dataclass(frozen=True)
class ToolCall:
    """One model-requested tool invocation (OpenAI-compatible)."""

    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    arguments_raw: str = ""


@dataclass
class ToolResult:
    """Outcome of executing one tool call."""

    ok: bool
    content: str
    error: str = ""
    name: str = ""
    call_id: str = ""
    # Structured output supplied by local handlers, never parsed from model prose.
    artifacts: list[dict[str, Any]] = field(default_factory=list)

    def as_tool_message(self) -> dict[str, str]:
        """OpenAI-style tool role message."""
        body = self.content if self.ok else (self.error or self.content or "tool failed")
        msg: dict[str, str] = {
            "role": "tool",
            "content": body,
        }
        if self.call_id:
            msg["tool_call_id"] = self.call_id
        if self.name:
            msg["name"] = self.name
        return msg


@dataclass(frozen=True)
class ToolSpec:
    """Registered tool: schema for the model + local handler."""

    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[[dict[str, Any]], ToolResult]
    requires_confirmation: bool = False
    risk: str = "low"
    # Opt-in cooperative cancellation; existing builtin handlers stay unchanged.
    cancellable_handler: Optional[Callable[[dict[str, Any], Callable[[], bool]], ToolResult]] = None

    def openai_tool(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters
                or {"type": "object", "properties": {}, "additionalProperties": False},
            },
        }


@dataclass
class ChatCompletionResult:
    """Normalized non-stream completion that may include tool_calls."""

    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str = ""
    raw_message: dict[str, Any] = field(default_factory=dict)

    @property
    def has_tool_calls(self) -> bool:
        return bool(self.tool_calls)

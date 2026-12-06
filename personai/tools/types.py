"""Tool calling types for PersonAI function-calling loop."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Optional
from .capabilities import ToolCapabilities, FileTargets, file_tool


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
    # Local execution fact, never part of the model transcript.
    handler_executed: bool = False
    # Stamped by the registry from ToolSpec.untrusted_output. None when the
    # result did not come through a registry (the name list is used instead).
    untrusted: Optional[bool] = None
    command_output_ref: str = ""

    def as_tool_message(self) -> dict[str, str]:
        """OpenAI-style tool role message."""
        body = self.content if self.ok else (self.error or self.content or "tool failed")
        # 工具输出进提示词的唯一收口：外部内容（网页/文件/屏幕/记忆/插件）在这里
        # 被包进 <untrusted> 块并扫一遍注入话术，成功结果与错误文本同样处理，
        # 见 personai/security/injection.py。
        from personai.security.injection import wrap_tool_output

        msg: dict[str, str] = {
            "role": "tool",
            "content": wrap_tool_output(self.name, body, untrusted=self.untrusted),
        }
        if self.command_output_ref:
            msg["_command_output_ref"] = self.command_output_ref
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
    # 强确认：语音确认时要跟念一串随机数字，而不只是回答「可以」。
    # 只给「一开口就收不回来」的动作开：开能力、控界面、装插件。
    strong_confirmation: bool = False
    # Opt-in cooperative cancellation; existing builtin handlers stay unchanged.
    cancellable_handler: Optional[Callable[[dict[str, Any], Callable[[], bool]], ToolResult]] = None
    # 可选：按本次参数生成确认弹窗正文。确认弹窗只展示 message，
    # 需要让用户看清「这次到底授权什么」（例如具体目录路径）时用它。
    confirmation_message: Optional[Callable[[dict[str, Any]], str]] = None
    # Pure domain preflight, before any approval. Empty text means valid.
    argument_error: Optional[Callable[[dict[str, Any]], str]] = None

    # None means undeclared; registration fails closed. Pure tools explicitly use ToolCapabilities().
    capabilities: Optional[ToolCapabilities] = None
    file_targets: Optional[FileTargets] = None
    # Output (success text and error text alike) is external content: wrapped in
    # <untrusted> and scanned for injection before it reaches the model. None
    # takes the built-in default from personai.security.injection.UNTRUSTED_TOOLS
    # at registration; dynamically registered tools (plugins) set it explicitly.
    untrusted_output: Optional[bool] = None
    # Name shown to the user on confirmation cards. Empty means the tool name.
    # Dynamic tools set it so the card never shows a generated identifier.
    display_name: str = ""
    # 0015: a deferred tool is listed by name and summary each turn, and its
    # full definition is sent only after the model activates it. Off by default,
    # so existing tools are unchanged.
    deferred: bool = False
    scoped_write_approval: bool = False
    # Host trust for local use does not grant access to remote guests.
    remote_guest_allowed: bool = True
    # Trusted host declaration: the handler supports concurrent independent reads.
    # Plugin manifests and model arguments cannot opt tools into this contract.
    parallel_read: bool = False

    def summary_line(self) -> str:
        """One line for the deferred-tool catalogue: name and the first sentence."""
        text = " ".join(str(self.description or "").split())
        for stop in ("。", "；", ". "):
            head, sep, _ = text.partition(stop)
            if sep:
                text = head
                break
        return f"{self.name}：{text[:80]}".rstrip("：")

    def openai_tool(self) -> dict[str, Any]:
        from copy import deepcopy
        # Legacy sandbox permission fields stay accepted by ToolRegistry, but
        # are deliberately not advertised: the host now asks on the original
        # call, so the model never needs to manufacture a permission retry.
        parameters = deepcopy(self.parameters) or {"type": "object", "properties": {}, "additionalProperties": False}
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": parameters,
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

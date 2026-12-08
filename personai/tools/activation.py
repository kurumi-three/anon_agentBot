"""0015 step 2: activate a deferred tool so its full definition is sent next turn.

The catalogue lists deferred tools by name and one-line summary. A model that
needs one calls ``activate_tool``; the result is that tool's full definition,
and from the next round the definition is sent with the request. Activation is
pure bookkeeping: it reads the registry, writes nothing, and never grants a
capability (the tool still goes through policy and approval when called).
"""
from __future__ import annotations

from difflib import get_close_matches
import json
from typing import Any

from .capabilities import ToolCapabilities
from .types import ToolResult, ToolSpec

ACTIVATE_TOOL = "activate_tool"


def activate_tool_spec(registry_getter) -> ToolSpec:
    """The built-in activation tool. ``registry_getter()`` returns the registry
    that holds the deferred tools for this round."""

    def handler(args: dict[str, Any]) -> ToolResult:
        name = str(args.get("name") or "").strip()
        registry = registry_getter()
        spec = registry.get(name) if registry is not None else None
        if spec is None:
            names = [item.name for item in registry.list_specs()] if registry is not None else []
            matches = get_close_matches(name, names, n=3, cutoff=0.65)
            hint = "名称相近的工具有 " + "、".join(matches) + "。" if matches else "请从当前工具目录里选择。"
            return ToolResult(False, "", f"当前没有名为 {name!r} 的工具。{hint}")
        if not spec.deferred:
            return ToolResult(True, f"{name} 已可直接调用。")
        definition = spec.openai_tool()["function"]
        body = json.dumps(definition, ensure_ascii=False)
        return ToolResult(True, f"已激活 {name}，下一轮起可直接调用。定义：{body}")

    return ToolSpec(
        capabilities=ToolCapabilities(),
        name=ACTIVATE_TOOL,
        description=(
            "激活工具目录里列出的一个工具，使其完整定义在之后的轮次可用。"
            "只在确实需要该工具时调用；参数 name 必须是目录里的工具名。"
        ),
        parameters={
            "type": "object",
            "properties": {"name": {"type": "string", "description": "目录里的工具名"}},
            "required": ["name"],
            "additionalProperties": False,
        },
        handler=handler,
    )

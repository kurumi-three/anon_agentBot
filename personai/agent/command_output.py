"""Session-owned command output and its bounded projections for model requests."""
from __future__ import annotations

import re

from personai.agent import sessions, tool_context
from personai.agent.tool_evidence import _argument_secrets, redact_text
from personai.security.injection import wrap_tool_output
from personai.tools.capabilities import ToolCapabilities
from personai.tools.types import ToolResult, ToolSpec

COMMAND = "run_command"
READ_TOOL = "read_command_output"
REF_KEY = "_command_output_ref"
_MIN_RECORD_CHARS = 1000
_MAX_RECORD_CHARS = 48000  # Captures up to 48k chars of command/file/web/plugin output.
WEB_FETCH_INLINE_CHARS = 10_000
_PAGE_CHARS = 1200
_NON_RETAINED_TOOLS = frozenset({READ_TOOL, "ask_user", "show_widget", "present", "activate_tool"})


def retained_output(event: dict, *, secrets: tuple[str, ...] = ()) -> str:
    name = str(event.get("name") or "").strip()
    if (not name or name in _NON_RETAINED_TOOLS or event.get("executed") is not True
            or event.get("status") not in {"completed", "failed"}):
        return ""
    body = event.get("error") or event.get("resultSummary") or ""
    if not isinstance(body, str) or len(body) <= _MIN_RECORD_CHARS:
        return ""
    return redact_text(body, secrets=secrets + _argument_secrets(event.get("arguments")),
                       limit=_MAX_RECORD_CHARS, preserve_lines=True)


def read(session_id: str, execution_id: str) -> str | None:
    with sessions._connect() as conn:
        row = conn.execute("""SELECT o.output FROM agent_command_outputs o
            JOIN agent_tool_executions e ON e.id=o.execution_id
            WHERE e.session_id=? AND e.id=? AND e.turn_id IS NOT NULL""",
            (session_id, execution_id)).fetchone()
    return row[0] if row else None


def available(session_id: str) -> bool:
    with sessions._connect() as conn:
        return conn.execute("""SELECT 1 FROM agent_command_outputs o
            JOIN agent_tool_executions e ON e.id=o.execution_id
            WHERE e.session_id=? AND e.turn_id IS NOT NULL LIMIT 1""", (session_id,)).fetchone() is not None


def excerpt(output: str, ref: str, *, tool_name: str = COMMAND) -> str:
    name = str(tool_name or COMMAND).strip() or COMMAND
    preview = output[:180] + "\n[…中间省略…]\n" + output[-480:]
    label = "命令" if name == COMMAND else f"工具 {name} "
    return (wrap_tool_output(name, preview, untrusted=True)
            + f"\n[{label}已经执行；输出已缩短。用 {READ_TOOL}(execution_id={ref!r}, offset=0) 回读已保存的输出。]")


def bounded_excerpt(output: str, ref: str, *, tool_name: str = "web_fetch", max_chars: int = WEB_FETCH_INLINE_CHARS) -> str:
    """Head-preserving projection for oversized web pages before window pressure hits."""
    name = str(tool_name or "web_fetch").strip() or "web_fetch"
    if len(output) <= max_chars:
        return wrap_tool_output(name, output, untrusted=True)
    shown = output[:max_chars]
    split = shown.rfind("\n", int(max_chars * 0.8))
    if split > 0:
        shown = shown[:split]
    offset = len(shown)
    return (
        wrap_tool_output(name, shown, untrusted=True)
        + f"\n[网页正文已保存 {len(output)} 字符，当前仅展示前 {offset} 字符以避免拉慢后续推理。"
          f"如需继续阅读后续内容，调用 {READ_TOOL}(execution_id={ref!r}, offset={offset})。]"
    )


def spec(session_id: str) -> ToolSpec:
    def handler(args):
        ref = args.get("execution_id")
        offset = args.get("offset", 0)
        if not isinstance(ref, str) or not re.fullmatch(r"tool-[0-9a-f]{32}", ref) or type(offset) is not int or offset < 0:
            return ToolResult(False, "", "工具输出引用或字符偏移无效。")
        current, _ = tool_context.current()
        output = read(session_id, ref) if current == session_id else None
        if output is None:
            return ToolResult(False, "", "本会话没有可读取的这段工具输出。")
        if offset >= len(output):
            return ToolResult(False, "", f"偏移 {offset} 已超出输出总长（{len(output)} 字符）。")
        end = min(offset + _PAGE_CHARS, len(output))
        more = f"下一段 offset={end}" if end < len(output) else "已到结尾"
        return ToolResult(True, f"字符 {offset}–{end} / {len(output)}；{more}\n{output[offset:end]}")

    handler._personai_output_session = session_id  # type: ignore[attr-defined]
    return ToolSpec(
        name=READ_TOOL, display_name="回读工具输出",
        description="按执行引用回读本会话保存的命令或长工具输出（如命令、读文件、网页抓取结果）。返回一段脱敏文本，不会再次运行原工具。",
        parameters={"type": "object", "properties": {"execution_id": {"type": "string"},
                    "offset": {"type": "integer", "minimum": 0}},
                    "required": ["execution_id"], "additionalProperties": False},
        capabilities=ToolCapabilities(), handler=handler, untrusted_output=True,
    )


def is_session_read_spec(spec: ToolSpec | None, session_id: str) -> bool:
    """True only for the host-built read_command_output spec bound to `session_id`."""
    return (
        spec is not None
        and spec.name == READ_TOOL
        and spec.capabilities == ToolCapabilities()
        and getattr(spec.handler, "_personai_output_session", None) == session_id
    )

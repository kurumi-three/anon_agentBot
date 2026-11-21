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
_MAX_RECORD_CHARS = 34000  # Command runner captures up to 32k, plus headers and hints.
_PAGE_CHARS = 1200


def retained_output(event: dict, *, secrets: tuple[str, ...]) -> str:
    if (event.get("name") != COMMAND or event.get("executed") is not True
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


def excerpt(output: str, ref: str) -> str:
    preview = output[:180] + "\n[…中间省略…]\n" + output[-480:]
    return (wrap_tool_output(COMMAND, preview, untrusted=True)
            + f"\n[命令已经执行；输出已缩短。用 {READ_TOOL}(execution_id={ref!r}, offset=0) 回读已保存的输出。]")


def spec(session_id: str) -> ToolSpec:
    def handler(args):
        ref = args.get("execution_id")
        offset = args.get("offset", 0)
        if not isinstance(ref, str) or not re.fullmatch(r"tool-[0-9a-f]{32}", ref) or type(offset) is not int or offset < 0:
            return ToolResult(False, "", "命令输出引用或字符偏移无效。")
        current, _ = tool_context.current()
        output = read(session_id, ref) if current == session_id else None
        if output is None or offset >= len(output):
            return ToolResult(False, "", "本会话没有可读取的这段命令输出。")
        end = min(offset + _PAGE_CHARS, len(output))
        more = f"下一段 offset={end}" if end < len(output) else "已到结尾"
        return ToolResult(True, f"字符 {offset}–{end} / {len(output)}；{more}\n{output[offset:end]}")

    return ToolSpec(
        name=READ_TOOL, display_name="回读命令输出",
        description="按执行引用回读本会话保存的命令输出。返回一段脱敏文本，不会再次运行命令。",
        parameters={"type": "object", "properties": {"execution_id": {"type": "string"},
                    "offset": {"type": "integer", "minimum": 0}},
                    "required": ["execution_id"], "additionalProperties": False},
        capabilities=ToolCapabilities(), handler=handler, untrusted_output=True,
    )

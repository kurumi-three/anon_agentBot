"""Turn-scoped tool to declare workspace files as final deliverables (DSH-style)."""
from __future__ import annotations

from typing import Any, Callable

from .capabilities import ToolCapabilities
from .types import ToolResult, ToolSpec

PRESENT_TOOL = "present"
MAX_PRESENT_FILES = 8
MAX_DESCRIPTION_CHARS = 240


def present_spec(resolve_receipt: Callable[[str, str], tuple[dict[str, Any] | None, str]]) -> ToolSpec:
    def argument_error(args: dict[str, Any]) -> str:
        if set(args) != {"files"}:
            return "只接受 files 数组参数。"
        files = args.get("files")
        if not isinstance(files, list) or not 1 <= len(files) <= MAX_PRESENT_FILES:
            return f"files 必须是包含 1 到 {MAX_PRESENT_FILES} 个文件条目的数组。"
        for item in files:
            if not isinstance(item, dict) or not set(item).issubset({"path", "description"}):
                return "每个条目只能包含 path 和可选的 description。"
            path = item.get("path")
            if not isinstance(path, str) or not path.strip():
                return "每个文件条目都必须提供非空 path。"
            desc = item.get("description")
            if desc is not None and (not isinstance(desc, str) or len(desc.strip()) > MAX_DESCRIPTION_CHARS):
                return f"description 必须是最多 {MAX_DESCRIPTION_CHARS} 字的字符串。"
        return ""

    def handle(args: dict[str, Any]) -> ToolResult:
        receipts: list[dict[str, Any]] = []
        lines: list[str] = []
        seen: set[str] = set()
        for entry in args["files"]:
            raw_path = str(entry["path"]).strip()
            desc = str(entry.get("description") or "").strip()
            receipt, err = resolve_receipt(raw_path, desc)
            if receipt is None:
                return ToolResult(False, "", err or f"无法交付文件：{raw_path}")
            rel = str(receipt.get("path") or raw_path)
            if rel in seen:
                continue
            seen.add(rel)
            receipts.append(receipt)
            lines.append(f"已登记交付文件：{rel}" + (f"（{desc}）" if desc else ""))
        return ToolResult(True, "\n".join(lines), artifacts=receipts)

    return ToolSpec(
        name=PRESENT_TOOL,
        display_name="交付文件",
        description=(
            "将工作区中已存在的普通文件声明为本轮最终交付物卡片（供用户一键预览、用默认应用打开或在资源管理器中显示）。"
            "当用户要求生成、编写或导出一份文件（包括通过 write_file、edit_file 或 PowerShell 命令生成的文件）作为产出时，"
            "必须在写入完成且给出最终回复前调用 present；仅在文字回复中提及文件名不能替代此调用。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "files": {
                    "type": "array",
                    "description": f"要交付的文件列表（最多 {MAX_PRESENT_FILES} 个）",
                    "items": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string", "description": "工作区相对路径或工作区内绝对路径"},
                            "description": {"type": "string", "description": "可选的一句话用途说明"},
                        },
                        "required": ["path"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["files"],
            "additionalProperties": False,
        },
        handler=handle,
        argument_error=argument_error,
        capabilities=ToolCapabilities(),
        untrusted_output=False,
        remote_guest_allowed=False,
    )

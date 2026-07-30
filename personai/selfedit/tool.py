"""模型可见的 propose_code_change 工具。

默认不注册(tools.selfEdit.enabled 缺省 false):关着的时候模型连工具
schema 都看不到。开着时模型也只能「发起提案」,应用与否永远归用户。
"""
from __future__ import annotations

from typing import Any

from ..log import get_logger
from ..tools.policy import load_selfedit_config
from ..tools.types import ToolResult, ToolSpec

_log = get_logger("selfedit.tool")


def _handle_propose(args: dict[str, Any]) -> ToolResult:
    # 每次执行都重查配置:注册后被用户关掉也立即失效
    cfg = load_selfedit_config()
    if not cfg.enabled:
        return ToolResult(ok=False, content="", error="自改代码功能已关闭")
    task = str(args.get("task") or "").strip()
    if not task:
        return ToolResult(ok=False, content="", error="task 不能为空")

    from .service import propose_code_change

    record = propose_code_change(task, config=cfg)
    status = record.get("status")
    if status == "pending":
        content = (
            f"已生成待审改动 {record['id']}:{record['filesChanged']} 个文件,"
            f"+{record['insertions']}/-{record['deletions']}。\n{record.get('stat', '')}\n"
            "改动不会自动生效:请用户在项目目录运行 "
            f"`python -m personai.selfedit show {record['id']}` 审查,"
            f"确认后 `python -m personai.selfedit apply {record['id']}`。"
        )
        return ToolResult(ok=True, content=content)
    if status == "empty":
        summary = str(record.get("summary") or "").strip()
        return ToolResult(ok=True, content=f"编码代理认为无需改动。{summary}".strip())
    return ToolResult(ok=False, content="", error=str(record.get("error") or "提案失败"))


def maybe_register_selfedit_tool(registry: Any) -> None:
    """仅当 tools.selfEdit.enabled 时注册;默认关闭、零暴露。"""
    try:
        if not load_selfedit_config().enabled:
            return
    except Exception:  # noqa: BLE001 — 配置损坏视同关闭
        return
    registry.register(
        ToolSpec(
            name="propose_code_change",
            description=(
                "发起一次对 personAi 项目自身代码的修改提案。系统会在隔离的 git worktree 里"
                "调用外部编码代理完成修改,产出 diff 供用户人工审查;改动绝不会自动生效。"
                "仅当用户明确要求修改/修复本项目代码时使用。task 要具体:改什么、达到什么行为。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "task": {
                        "type": "string",
                        "description": "要完成的代码修改任务,中文,具体明确(涉及的文件/行为/验收标准)",
                    }
                },
                "required": ["task"],
            },
            handler=_handle_propose,
            requires_confirmation=True,
            risk="high",
        ),
        replace=True,
    )

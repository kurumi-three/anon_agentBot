"""多帮手协作的共享事件定义和工具函数。

这些定义由 task_execution 使用（delegation / discussion 两套旧引擎已删），
抽到独立模块避免循环依赖。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Optional

from personai.agent import sessions as agent_sessions
from personai.common.log import get_logger

_log = get_logger("collaboration_events")


@dataclass
class DiscussionEvents:
    """多帮手协作的 UI 回调集合。

    任一为 None 表示忽略该事件。全部在后台线程里被调用，
    UI 侧需自己用信号转回主线程。

    字段名保持 "Discussion" 前缀是历史原因（最早在 discussion.py 定义），
    现在由 task_execution 顺序引擎使用；名字沿用旧协作模式的叫法。
    """

    on_moderator: Optional[Callable[[str], None]] = None          # 协调器旁白（决策理由）
    on_speaker_start: Optional[Callable[[str, str], None]] = None  # (member_id, name) 开始处理
    on_delta: Optional[Callable[[str, str], None]] = None          # (member_id, text) 流式片段
    on_speaker_done: Optional[Callable[[str, str], None]] = None   # (member_id, full_text)
    on_summary: Optional[Callable[[str], None]] = None             # 最终总结文本
    on_error: Optional[Callable[[str], None]] = None               # 出错信息
    on_timing: Optional[Callable[[str, float], None]] = None       # (阶段名, 秒)
    on_finished: Optional[Callable[[], None]] = None               # 整场协作结束（无论正常/取消）


def _finish_control_command(
    command_id: str,
    *,
    status: str = "completed",
    result: Optional[dict[str, Any]] = None,
    error: str = "",
) -> None:
    """标记一个控制命令为完成/失败。用于 session 控制命令的生命周期管理。"""
    if not command_id:
        return
    try:
        agent_sessions.update_session_command(
            command_id,
            status=status,
            result=result,
            error=error,
        )
    except Exception as exc:  # noqa: BLE001
        _log.warning(f"控制命令状态写入失败: {exc}")


def _finish_command_ids(
    command_ids: list[str],
    *,
    result: Optional[dict[str, Any]] = None,
    status: str = "completed",
    error: str = "",
) -> None:
    """批量完成控制命令（清空列表）。"""
    pending = list(command_ids)
    command_ids.clear()
    for command_id in pending:
        _finish_control_command(command_id, status=status, result=result, error=error)

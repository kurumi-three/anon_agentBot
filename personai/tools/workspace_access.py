"""Retired global workspace expansion. A session owns exactly one fixed root."""
from .types import ToolResult


def tool_request_workspace_access(args):
    return ToolResult(False, '', '全局目录扩权已停用。请新建目标项目会话；真实拒绝后按提示申请单次升格。')


def tool_remove_workspace_access(args):
    return ToolResult(False, '', '全局目录扩权已停用。请在当前会话的权限控件中调整策略。')


def maybe_register_workspace_access_tools(registry):
    """No model-visible global configuration tool."""
    return None

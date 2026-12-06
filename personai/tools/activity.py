"""Activity tool contract; the Agent runtime supplies the scoped reader."""
from personai.tools.capabilities import ToolCapabilities
from personai.tools.types import ToolResult, ToolSpec


def _unbound_activity(_args: dict) -> ToolResult:
    return ToolResult(False, "", error="活动查询尚未绑定运行会话")


def recent_activity_spec(handler=None) -> ToolSpec:
    return ToolSpec(
        name="get_recent_activity",
        description="查询你在当前后端实际做过和正在做的事，包括本人任务进度、最新回复、B站视频足迹、观察随笔和日记。"
                    "当主人问你刚才做了什么、今天看了哪些视频、有什么感想或之前任务进展时按需查询。"
                    "可按日期或关键词筛选，返回保存的记录与来源可用性。",
        parameters={"type": "object", "properties": {
            "source": {"type": "string", "enum": ["all", "tasks", "bilibili", "journal"], "default": "all"},
            "query": {"type": "string", "maxLength": 160, "description": "可选的标题、BV号或内容关键词"},
            "date": {"type": "string", "description": "today、yesterday 或 YYYY-MM-DD；省略则查询近期记录"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 8,
                      "description": "每类最多返回的记录数"},
        }, "additionalProperties": False},
        handler=handler or _unbound_activity,
        capabilities=ToolCapabilities(data=("system.read", "memory.read", "learning.read")),
        untrusted_output=True,
        # Registered for the restricted owner too. The handler checks the live
        # host identity; remote_safe also excludes these capabilities for guests.
        remote_guest_allowed=True,
    )

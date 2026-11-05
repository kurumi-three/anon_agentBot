"""One desktop assistant identity, independent of legacy helper members."""
from __future__ import annotations

from personai.prompts.role_loader import load_default_role

ASSISTANT_ID = "pet"
ASSISTANT_TARGET_ID = "agent-target-personai-pet"


def assistant_identity() -> dict:
    """Use the same role as chat; identity never depends on the model provider."""
    try:
        role = load_default_role()
        name, role_id = role.card.name, role.card.id
    except (OSError, ValueError, KeyError, TypeError):
        name, role_id = "桌宠", ""
    return {
        "id": ASSISTANT_ID,
        "name": name,
        "roleId": role_id,
        "targetId": ASSISTANT_TARGET_ID,
        "description": "你的桌宠助手，负责执行委托、调用工具和整理交付。",
        "tint": "#d9a94b",
    }


def build_task_prompt(objective: str) -> str:
    from personai.prompts.prompt_builder import build_system_prompt

    return build_system_prompt(user_message=objective) + "\n\n" + task_clause()


def task_clause() -> str:
    return (
        "[桌宠委托执行约定]\n"
        "你以当前桌宠身份负责本次委托，与日常聊天使用同一身份和记忆。"
        "根据任务需要理解要求、使用可用工具、检查结果并交付；简单任务直接完成。"
        "能力来自实际提供的工具和上下文，不需要扮演其他帮手或虚构团队讨论。"
        "遵守工具权限和确认流程；只有真实执行过的操作才能报告为已完成。"
        "清楚区分已完成、未验证和受阻的部分，交付时给出证据或结果。"
        "执行结束不等于独立验收通过。"
    )

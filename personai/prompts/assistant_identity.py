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
    """Planning uses the same brief Harness identity as task execution."""
    from personai.prompts.prompt_builder import build_prompt_parts

    stable, dynamic = build_prompt_parts(user_message=objective, harness=True)
    return "\n\n".join(part for part in (stable, dynamic) if part)

"""系统提示词组装。

两层：
  1) build_role_system_prompt(role)   —— 把角色卡渲染成人设提示词（领域无关）。
  2) build_system_prompt(mode, user_message) —— 顶层组合：角色人设 + 本轮命中的
     pack 的 knowledge/skill。对话链路调这个。

移植并扩展自 Electron 原型的 lib/prompt-builder.ts。
"""
from __future__ import annotations

from typing import Optional

from . import context_provider, knowledge_loader, memory, pack_loader
from .role_loader import LoadedRole, load_role_by_mode

from .log import get_logger

_log = get_logger("prompt_builder")


def build_role_system_prompt(role: LoadedRole, model_info: Optional[str] = None) -> str:
    """角色卡 → 人设系统提示词。"""
    card = role.card
    personality = "\n".join(f"- {item}" for item in card.personality)
    abilities = "\n".join(f"- {item}" for item in card.abilities)
    rules = "\n".join(f"- {item}" for item in card.rules)

    lines = [
        "你必须始终保持当前角色身份，不要退回通用助手口吻。",
        "你可以轻微吐槽，但技术准确性永远优先于人格表现。",
        "",
        f"当前使用的模型：{model_info}" if model_info else "",
        "",
        f"角色名称：{card.name}",
        f"角色类型：{card.archetype}",
        f"角色定位：{card.positioning}",
        f"语气：{card.tone}",
        "",
        "人格特征：",
        personality,
        "",
        "能力范围：",
        abilities,
        "",
        "硬性规则：",
        rules,
        "",
        "可读角色提示词：",
        role.prompt,
        "",
        "如果信息不足，先问最关键的问题。不要编造用户没有提供的项目结构、文件、日志或运行结果。",
    ]
    return "\n".join(line for line in lines if line != "")


def build_system_prompt(
    mode: str = "default",
    user_message: str = "",
    *,
    model_info: Optional[str] = None,
) -> str:
    """顶层：角色人设 + 本轮命中的 pack 上下文，拼成最终 system 提示词。

    任一环节失败（角色文件缺失、packs 读取异常）都不应阻塞对话——
    缺角色时退回最小中性提示词，缺 pack 时只是不注入领域上下文。
    """
    try:
        role = load_role_by_mode(mode)
        base = build_role_system_prompt(role, model_info)
    except Exception as e:  # noqa: BLE001
        _log.warning(f"角色加载失败，使用中性提示词: {e}")
        base = (
            "你是用户的个人 AI 助手，本地优先、务实可靠。"
            "技术与事实准确性优先于表现。"
            "信息不足时先问关键问题，不要编造未提供的内容。"
        )

    try:
        packs_section = pack_loader.build_relevant_pack_prompt(user_message)
    except Exception as e:  # noqa: BLE001
        _log.warning(f"pack 注入失败，跳过: {e}")
        packs_section = ""

    try:
        knowledge_section = knowledge_loader.build_relevant_knowledge_prompt(user_message)
    except Exception as e:  # noqa: BLE001
        _log.warning(f"knowledge 注入失败，跳过: {e}")
        knowledge_section = ""

    context_section = context_provider.build_context_section()

    try:
        memory_section = memory.build_memory_section(mode)
    except Exception as e:  # noqa: BLE001
        _log.warning(f"记忆注入失败，跳过: {e}")
        memory_section = ""

    # 顺序：角色 → 记忆 → 当前上下文 → 本地 knowledge 笔记 → 命中 pack
    sections = [
        base,
        memory_section,
        context_section,
        knowledge_section,
        packs_section,
    ]
    return "\n\n".join(s for s in sections if s)

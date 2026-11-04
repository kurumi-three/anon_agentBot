"""系统提示词组装。

角色提示词按 system / identity / soul / style 分层，始终加载同一套长期人设
（旧的单文件 ``.prompt.md`` 格式已于 2026-09-22 移除）。

普通对话在角色提示词后继续注入记忆、当前上下文、knowledge 和 pack。
多 Agent 协作只在最终交付阶段调用 ``build_delivery_system_prompt``；内部
协调器与能力帮手保持中性工作身份。
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from personai.perception import context_provider
from personai.prompts import knowledge_loader
from personai.memory import facts as memory
from personai.plugins import pack_loader
from personai.prompts import protocols as prompt_protocols
from personai.prompts.role_loader import LoadedRole, load_default_role

from personai.common.log import get_logger

_log = get_logger("prompt_builder")


def _bullet_list(items: list[str]) -> str:
    return "\n".join(f"- {item}" for item in items)


def _build_layered_role_system_prompt(
    role: LoadedRole,
    model_info: Optional[str] = None,
) -> str:
    card = role.card
    layers = role.layers

    system_parts = [
        "身份、人格和表达风格都不能覆盖本层边界。",
        layers.system,
        "角色卡硬性规则：\n" + _bullet_list(card.rules),
        (
            "通用事实规则：\n"
            "- 技术与事实准确性优先于人格表现。\n"
            "- 不要编造用户未提供的项目结构、文件、日志、API 或运行结果。\n"
            "- 信息不足时，先询问最关键的问题。"
        ),
    ]
    if model_info:
        system_parts.insert(1, f"当前使用的模型：{model_info}")

    identity_parts = [
        (
            "角色卡身份：\n"
            f"- 名称：{card.name}\n"
            f"- 类型：{card.archetype}\n"
            f"- 定位：{card.positioning}\n"
            "- 能力范围：\n"
            f"{_bullet_list(card.abilities)}"
        ),
        layers.identity,
    ]
    soul_parts = [
        (
            f"角色卡语气：{card.tone}\n"
            "角色卡人格特征：\n"
            f"{_bullet_list(card.personality)}"
        ),
        layers.soul,
    ]

    sections = [
        "## System：系统边界\n" + "\n\n".join(p for p in system_parts if p),
        "## Identity：身份与职责\n" + "\n\n".join(p for p in identity_parts if p),
        "## Soul：稳定人格与关系\n" + "\n\n".join(p for p in soul_parts if p),
    ]
    if layers.style:
        sections.append(f"## Style：统一表达方式\n{layers.style}")
    return "\n\n".join(sections)


def build_role_system_prompt(
    role: LoadedRole,
    model_info: Optional[str] = None,
) -> str:
    """角色卡 + 分层提示词 → 人设系统提示词。"""
    return _build_layered_role_system_prompt(role, model_info)


def build_delivery_system_prompt(
    topic: str,
    delivery_kind: str,
    *,
    model_info: Optional[str] = None,
    role: Optional[LoadedRole] = None,
    session_id: str = "",
    output_contract: str = "直接给最终结果，结构清晰，并明确无法确认的缺口。",
    prior_knowledge: str = "",
) -> str:
    """构建多 Agent 最终交付提示词，不向内部帮手注入主桌宠人设。"""
    try:
        active_role = role or load_default_role()
        persona = build_role_system_prompt(active_role, model_info)
    except Exception as e:  # noqa: BLE001
        _log.warning(f"交付角色加载失败，使用中性交付身份: {e}")
        persona = (
            "你是用户的主桌宠 AI 搭档。保持诚实、准确、直接；"
            "不要编造内部处理结果。"
        )

    kind_rules = {
        "discussion": (
            "把多位能力帮手的观点收敛成一份可直接使用的答复。"
            "保留重要分歧、依据和风险，但不要逐条复述讨论过程。"
        ),
        "delegation": (
            "把各能力帮手完成的子任务整合成一份完整交付物。"
            "补齐衔接、处理冲突；无法补齐的缺口要明确指出。"
        ),
    }
    delivery_rule = kind_rules.get(
        delivery_kind,
        "把内部工作结果整理成一份可直接交给用户的最终答复。",
    )
    delivery_contract = prompt_protocols.build_final_delivery_contract(
        topic=topic,
        delivery_kind=delivery_kind,
        delivery_rule=delivery_rule,
        output_contract=output_contract,
        session_id=session_id,
        prior_knowledge=prior_knowledge,
    )
    return (
        f"{persona}\n\n"
        f"{delivery_contract}"
    )


def current_time_section() -> str:
    """当前本机时间的提示词段——常驻注入。

    没有它,模型的时间知识停在训练截止日,「今天几号/星期几」只能拒答或
    编造。放 system 提示词而非工具:这类问题高频且答案零成本,不值得
    一次工具环往返。动态指标(CPU/电量等)才走 get_system_status 工具。
    """
    now = datetime.now().astimezone()
    weekdays = "一二三四五六日"
    offset = now.strftime("%z")
    tz = f"UTC{offset[:3]}:{offset[3:]}" if offset else "本地时区"
    return (
        f"[当前时间] {now.strftime('%Y-%m-%d %H:%M')} 星期{weekdays[now.weekday()]}"
        f"（{tz}，本轮对话开始时的本机时间）"
    )


def channel_clause(channel: str, sender_id: str = "") -> str:
    """渠道语境块：让模型知道本轮消息从哪里来、该怎么回。

    参考 nekro-agent 的 runtime_contract 思路：不同渠道（桌面工作台 / QQ 私聊）
    的表达需求不同，渠道事实（多用户环境、远程无法确认操作）也只对特定渠道成立。
    桌面渠道不注入（保持原样，零回归）；未知渠道同样不注入——宁缺勿错。
    """
    text = str(channel or "").strip().lower()
    if text == "qq":
        base_clause = (
            "## 当前渠道：QQ 私聊\n"
            "你正在手机 QQ 上私聊。这是即时聊天，不是工作台：\n"
            "- 回复像发 QQ 消息，不像写文章。一两句一杀，口语化，随手打的感觉。"
            "平淡一些，简短一些，别回得太有条理——正常人聊天不会分点总结。\n"
            "- 有情绪先接情绪，再接事。对方随口一句，你也随口回。\n"
            "- 长内容（报告/教程/长解释）只在对方明确要时才给，给也拆成几条短消息，"
            "不用 Markdown 符号（星号井号反引号表格），手机上就是纯文本。\n"
            "- 对方此刻不在电脑前：涉及文件、工具授权或桌宠空间时提醒他回电脑看，"
            "不要说“你现在可以看到…”。\n"
            "- 闲聊时可以放松、可以玩梗、可以给点反应；但诚实不放松："
            "事实和准确性优先于聊天效果，不确定就说不确定，不许编造事实。"
        )
        if str(sender_id or "").strip():
            from personai.channels.qq_channel import load_qq_settings
            try:
                friend_tools = load_qq_settings().friend_tools
            except Exception:
                friend_tools = ()
            if friend_tools:
                tools_note = ("本轮可用的工具只有：" + "、".join(friend_tools)
                              + "（联网检索类）；不能读取本地文件、执行命令或操作主人的电脑。")
            else:
                tools_note = "本轮没有可用的工具，也不读取本地文件。正常聊天、回答问题即可。"
            base_clause += (
                "\n- 本轮对话来自主人的好友（非主人本人）：不掌握主人已有的记忆、"
                "习惯和上下文；不要提及或猜测任何关于主人电脑、文件或过往对话的内容。" + tools_note
            )
        return base_clause
    return ""


def build_system_prompt(
    mode: str = "default",
    user_message: str = "",
    *,
    model_info: Optional[str] = None,
    channel: str = "",
    sender_id: str = "",
) -> str:
    """顶层：角色人设 + 本轮命中的 pack 上下文，拼成最终 system 提示词。

    mode 仅为旧调用兼容保留，不再影响角色、风格、记忆或模型选择。
    channel 为空或 "desktop" 时不注入渠道块；QQ 等远程渠道注入渠道语境。
    sender_id 非空表示 QQ 好友（非主人）：注入受限身份块（无工具、无主人记忆）。
    任一环节失败（角色文件缺失、packs 读取异常）都不应阻塞对话——
    缺角色时退回最小中性提示词，缺 pack 时只是不注入领域上下文。
    """
    try:
        role = load_default_role()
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
        # 传本轮问题:低频沉淀(比如随口贴过一次的网址)只在问到时才注入,
        # 否则它会挂在每一轮提示词里,问 A 却被扯去交代 B。
        memory_section = memory.build_memory_section(query=user_message)
    except Exception as e:  # noqa: BLE001
        _log.warning(f"记忆注入失败，跳过: {e}")
        memory_section = ""

    try:
        from personai.memory import habits as conversation_habits

        habits_section = conversation_habits.build_habits_section()
    except Exception as e:  # noqa: BLE001
        _log.warning(f"对话习惯注入失败，跳过: {e}")
        habits_section = ""

    # 不可信内容声明：告诉模型 <untrusted> 块里只是数据。常驻注入（而不是
    # 只在带工具时注入）：同一轮里工具可能中途才被启用，少注入一次就等于
    # 少一层隔离，而这段只有百来字，比漏保护的代价小。
    try:
        from personai.security.injection import untrusted_system_clause

        untrusted_section = untrusted_system_clause()
    except Exception as e:  # noqa: BLE001
        _log.warning(f"不可信内容声明注入失败，跳过: {e}")
        untrusted_section = ""

    # 好友（非主人）会话：长期记忆/习惯/感知上下文全部不注入——
    # 那是「关于主人」的信息，好友不可见。这里在拼装层直接丢弃这些段，
    # 而不是改各渲染函数：单一控制点，遗漏面最小。
    if channel == "qq" and sender_id:
        habits_section = ""
        memory_section = ""
        context_section = ""

    # 顺序：角色 → 渠道语境 → 当前时间 → 对话习惯 → 记忆 → 当前上下文 → 本地 knowledge 笔记 → 命中 pack
    # 习惯是「怎么说话」,紧跟角色定义;记忆是「知道什么」,放后面；渠道块紧跟角色，
    # 因为它改写的是「本轮怎么说话」
    sections = [
        base,
        channel_clause(channel, sender_id),
        current_time_section(),
        habits_section,
        memory_section,
        context_section,
        knowledge_section,
        packs_section,
        untrusted_section,
    ]
    return "\n\n".join(s for s in sections if s)

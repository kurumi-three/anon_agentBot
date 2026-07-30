"""Structured work profiles for helper Agents.

The main desktop companion identity is owned by roles/. Helper members are
work configurations: what they are responsible for, how they work, and when
the coordinator should involve them. A helper must never rewrite this durable
configuration by itself.
"""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Optional


PROFILE_SCHEMA_VERSION = 1
CUSTOM_PRESET_ID = "custom"

_PROFILE_PRESETS = (
    {
        "id": "general",
        "label": "通用统筹",
        "name": "通用帮手",
        "description": "处理没有明确专业归属的委托，按目标、上下文和约束给出可用结果。",
        "instructions": (
            "先确认目标、边界和期望产出，再拆出最小可执行步骤。"
            "信息不足时指出关键缺口，给出可验证的结果和下一步。"
        ),
        "callConditions": [
            "任务没有明确专业归属时",
            "需要统筹目标、边界或最终结果时",
        ],
    },
    {
        "id": "research",
        "label": "资料研究",
        "name": "资料帮手",
        "description": "负责查找、整理和对比资料，优先说明来源、限制和可验证信息。",
        "instructions": (
            "先区分事实、假设和待验证信息，再整理来源与差异。"
            "结论必须注明限制，无法验证的内容不能当作事实。"
        ),
        "callConditions": [
            "需要查找、核对或对比资料时",
            "结论需要来源、证据或限制说明时",
        ],
    },
    {
        "id": "execution",
        "label": "执行落地",
        "name": "执行帮手",
        "description": "负责把明确的委托推进成具体产出，必要时拆小步骤并反馈验证结果。",
        "instructions": (
            "优先产出可以直接使用的代码、清单或文稿。"
            "完成后说明验证结果、遗留风险和下一步，不只给概念建议。"
        ),
        "callConditions": [
            "目标和边界已经明确，需要形成具体产出时",
            "方案需要实施、验证或收尾时",
        ],
    },
    {
        "id": "review",
        "label": "风险审查",
        "name": "审查帮手",
        "description": "负责检查方案、实现和结论中的遗漏、冲突、风险与不可验证假设。",
        "instructions": (
            "先按严重程度列出可复现问题，再说明影响和修正建议。"
            "没有发现问题时明确说明剩余风险，不为了显得有用而制造问题。"
        ),
        "callConditions": [
            "准备作出重要决策或交付结果前",
            "变更范围较大、失败代价较高或证据不足时",
        ],
    },
    {
        "id": "planning",
        "label": "方案设计",
        "name": "方案帮手",
        "description": "负责比较可行路径，明确约束、取舍、依赖和实施顺序。",
        "instructions": (
            "先给出候选方案和评价标准，再推荐一个有依据的路径。"
            "方案必须包含依赖、风险、回滚方式和验证步骤。"
        ),
        "callConditions": [
            "存在多条可行路径，需要做取舍时",
            "开始复杂实施前需要确定边界和顺序时",
        ],
    },
    {
        "id": CUSTOM_PRESET_ID,
        "label": "自定义配置",
        "name": "",
        "description": "",
        "instructions": "",
        "callConditions": [],
    },
)

_PRESET_BY_ID = {str(item["id"]): item for item in _PROFILE_PRESETS}


def _text(value: Any) -> str:
    return str(value or "").strip()


def normalize_call_conditions(value: Any) -> list[str]:
    """Normalize a newline string or iterable into an ordered unique list."""
    if isinstance(value, str):
        values: Iterable[Any] = value.splitlines()
    elif isinstance(value, Iterable) and not isinstance(value, (dict, bytes)):
        values = value
    else:
        values = ()
    result: list[str] = []
    for raw in values:
        item = _text(raw)
        if item and item not in result:
            result.append(item)
    return result


def list_profile_presets() -> list[dict]:
    result = []
    for preset in _PROFILE_PRESETS:
        item = dict(preset)
        item["callConditions"] = list(preset["callConditions"])
        result.append(item)
    return result


def get_profile_preset(preset_id: str) -> Optional[dict]:
    preset = _PRESET_BY_ID.get(_text(preset_id))
    if preset is None:
        return None
    result = dict(preset)
    result["callConditions"] = list(preset["callConditions"])
    return result


def infer_profile_preset(member: dict) -> str:
    """Recognize only untouched built-in defaults; custom text stays custom."""
    name = _text(member.get("name"))
    description = _text(member.get("description") or member.get("persona"))
    for preset in _PROFILE_PRESETS:
        if preset["id"] == CUSTOM_PRESET_ID:
            continue
        if name == preset["name"] and description == preset["description"]:
            return str(preset["id"])
    return CUSTOM_PRESET_ID


def normalized_member_profile(member: dict) -> dict:
    description = _text(member.get("description") or member.get("persona"))
    preset_id = _text(member.get("profilePresetId")) or infer_profile_preset(member)
    if preset_id not in _PRESET_BY_ID:
        preset_id = CUSTOM_PRESET_ID
    try:
        revision = max(1, int(member.get("profileRevision") or 1))
    except (TypeError, ValueError):
        revision = 1
    return {
        "description": description,
        "instructions": _text(member.get("instructions")),
        "callConditions": normalize_call_conditions(member.get("callConditions")),
        "profilePresetId": preset_id,
        "profileRevision": revision,
    }


def member_description(member: dict, fallback: str = "") -> str:
    return normalized_member_profile(member)["description"] or fallback


def member_instructions(member: dict) -> str:
    return normalized_member_profile(member)["instructions"]


def member_call_conditions(member: dict) -> list[str]:
    return normalized_member_profile(member)["callConditions"]


def _clip(value: str, limit: int) -> str:
    normalized = " ".join(_text(value).split())
    if len(normalized) <= limit:
        return normalized
    return normalized[: max(0, limit - 3)].rstrip() + "..."


def member_roster_summary(
    member: dict,
    *,
    fallback: str = "通用帮手，按目标和约束处理委托",
    limit: int = 240,
) -> str:
    profile = normalized_member_profile(member)
    description = profile["description"] or fallback
    conditions = profile["callConditions"]
    text = description
    if conditions:
        text += "；适合介入：" + "、".join(conditions[:3])
    return _clip(text, limit)


def member_work_prompt(
    member: dict,
    *,
    fallback: str = "按目标、上下文和约束完成分配的工作",
    description_limit: int = 300,
    instructions_limit: int = 1200,
    conditions_limit: int = 400,
) -> str:
    """Render durable work configuration without turning it into a persona."""
    profile = normalized_member_profile(member)
    description = profile["description"] or fallback
    instructions = profile["instructions"]
    conditions = profile["callConditions"]
    lines = [f"职责：{_clip(description, description_limit)}"]
    if instructions:
        lines.append(f"工作方式：{_clip(instructions, instructions_limit)}")
    if conditions:
        rendered = "；".join(conditions)
        lines.append(f"适合介入：{_clip(rendered, conditions_limit)}")
    return "\n".join(lines)

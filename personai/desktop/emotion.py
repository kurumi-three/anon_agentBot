"""情绪标记:LLM 结构化输出 → Live2D 表情。

约定:模型每次回复的开头输出一个 [情绪] 标记(词表受限),
chat_panel 在流式过程中把标记剥掉并发信号,live2d_pet 把情绪映射成表情。
词表刻意收窄——LLM 对小词表的遵循率远高于自由发挥。

表情映射默认按 14酱 模型的表情 ID 写;模型没有对应表情时安全 no-op。
可在 app-config.json 里用 "companionEmotionMap": {"开心": "表情ID", ...} 覆盖。
"""
from __future__ import annotations

import re
from typing import Optional

from personai.config import load_app_config

# 情绪词表 → 14酱 表情 ID。"平静" 映射 None = 清除情绪表情回默认脸。
_DEFAULT_EMOTION_MAP: dict[str, Optional[str]] = {
    "开心": "笑嘻",
    "生气": "组合1 生气",
    "喜欢": "组合2 爱心",
    "害羞": "脸红",
    "难过": "眼泪1",
    "惊讶": "颤抖嘴",
    "无奈": "流汗",
    "得意": "比耶",
    "疲惫": "黑眼圈",
    "调皮": "吐舌嘴",
    "平静": None,
}

EMOTIONS: tuple[str, ...] = tuple(_DEFAULT_EMOTION_MAP.keys())

# 开头的 [情绪] / 【情绪】 标记;词最长 4 字,防止把正文方括号误当标记。
_TAG_RE = re.compile(r"^\s*[\[【]([^\[\]【】\s]{1,4})[\]】]\s*")


def emotion_instruction() -> str:
    """拼进 system 提示词的表情控制指令。"""
    vocab = "、".join(EMOTIONS)
    return (
        "【表情控制】你的每次回复必须以一个情绪标记开头,格式为[情绪],"
        f"情绪只能从下列词中选一个:{vocab}。\n"
        "标记后直接写正文,不要解释标记,正文中不要再出现情绪标记。\n"
        "示例:[开心]今天也顺利跑通了!"
    )


def parse_leading_emotion(text: str) -> tuple[Optional[str], str]:
    """剥掉开头的情绪标记。

    返回 (情绪词或 None, 去掉标记后的正文)。
    标记词不在词表内也照样剥掉(模型偶尔造词,别把标记漏进气泡),但情绪返回 None。
    """
    if not text:
        return None, text
    m = _TAG_RE.match(text)
    if not m:
        return None, text
    word = m.group(1)
    cleaned = text[m.end():]
    return (word if word in _DEFAULT_EMOTION_MAP else None), cleaned


def expression_for(emotion: str) -> Optional[str]:
    """情绪词 → 表情 ID。支持 app-config 覆盖;未知情绪或"平静"返回 None。"""
    try:
        override = load_app_config().get("companionEmotionMap")
        if isinstance(override, dict) and emotion in override:
            value = override[emotion]
            return str(value) if value else None
    except Exception:  # noqa: BLE001
        pass
    return _DEFAULT_EMOTION_MAP.get(emotion)

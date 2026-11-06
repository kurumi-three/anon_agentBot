"""旧情绪标记的显示兼容与情绪词表。

新回复直接输出正文；旧回复或模型意外返回的已知标记在显示时剥除。
方括号正文、代码和 Markdown 链接保持原样。
情绪对应哪个表情由 live2d_profile 按当前模型推断；app-config.json 的
companionEmotionMap 仍可指定表情名，但只对确实有该表情的模型生效。
"""
from __future__ import annotations

import re
from typing import Optional

from personai.config import load_app_config

# "平静" = 清除情绪表情回默认脸。
EMOTIONS: tuple[str, ...] = ("开心", "生气", "喜欢", "害羞", "难过", "惊讶",
                             "无奈", "得意", "疲惫", "调皮", "平静")

# Only known legacy labels are presentation metadata. Bracketed prose is content.
_EMOTION_TAGS = tuple(tag for word in EMOTIONS for tag in (f"[{word}]", f"【{word}】"))
_VOCAB = "|".join(re.escape(word) for word in EMOTIONS)
_TAG_RE = re.compile(r"^\s*(?:\[(" + _VOCAB + r")\](?!\s*[(:\[])|【(" + _VOCAB + r")】)\s*")


def emotion_prefix_pending(text: str) -> bool:
    """Wait for a legacy prefix, including a closing bracket's link lookahead."""
    head = text.strip()
    return any(tag.startswith(head) for tag in _EMOTION_TAGS)


def parse_leading_emotion(text: str) -> tuple[Optional[str], str]:
    """返回已知旧情绪标记及正文；保留普通方括号文本和 Markdown 链接。"""
    match = _TAG_RE.match(text)
    if not match:
        return None, text
    return match.group(1) or match.group(2), text[match.end():]


def configured_expression(emotion: str) -> Optional[str]:
    """app-config 里为该情绪写的表情名。

    返回 None 表示没有配置（交给模型档案）；空串表示明确配置为不切表情。
    读配置失败按未配置处理，情绪表情是可选展示，不能因此打断对话。
    """
    try:
        override = load_app_config().get("companionEmotionMap")
    except Exception:  # noqa: BLE001
        return None
    if isinstance(override, dict) and emotion in override:
        value = override[emotion]
        return str(value) if value else ""
    return None

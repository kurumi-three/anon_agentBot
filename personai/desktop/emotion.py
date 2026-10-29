"""旧情绪标记的显示兼容与 Live2D 表情映射。

新回复直接输出正文；旧回复或模型意外返回的已知标记在显示时剥除。
方括号正文、代码和 Markdown 链接保持原样。
表情映射可用 app-config.json 的 companionEmotionMap 覆盖。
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

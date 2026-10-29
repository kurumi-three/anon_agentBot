"""视觉模型的探测式兜底。

单独成模块是为了能被 `provider_client` 与测试分别导入，不用为了一个
「名字像不像多模态」的判断把整个 provider 客户端拖进单元测试。
"""
from __future__ import annotations

from typing import Optional

# 模型名字带这些标记的才当成能收图片的模型。只用于「用户什么都没配」时的
# 探测式兜底，不参与显式配置的解析。
VISION_MODEL_HINTS = ("vision", "-vl", "-vl-", "_vl", "multimodal")


def looks_like_vision_model(model: str) -> bool:
    name = str(model or "").strip().lower()
    return bool(name) and any(hint in name for hint in VISION_MODEL_HINTS)


def pick_vision_candidate(providers: list) -> Optional[object]:
    """在 provider 列表里挑出唯一的视觉模型条目。

    这是兜底而不是猜测：只有恰好命中一条时才用（否则用户后面看到「模型看不到
    图片」会不知道到底有没有配）；一条都不命中或命中多条都返回 None，让调用方
    明确降级，不去碰运气。
    """
    candidates = [
        provider for provider in (providers or [])
        if looks_like_vision_model(getattr(provider, "model", ""))
        and getattr(provider, "base_url", "")
        and getattr(provider, "id", "")
    ]
    return candidates[0] if len(candidates) == 1 else None

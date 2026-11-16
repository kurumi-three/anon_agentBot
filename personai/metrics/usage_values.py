"""Pure token parsing, text estimates and pricing rules; no I/O or UI imports."""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping, Optional

@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    reasoning_tokens: int = 0
    estimated: bool = False
    cache_reported: bool = False


def nonnegative_int(value: Any) -> int:
    try:
        number = int(value or 0)
    except (TypeError, ValueError, OverflowError):
        return 0
    return max(0, number)


def parse_usage(raw: Any) -> Optional[Usage]:
    """把各家端点的 usage 字段归一化；没有可用数字时返回 None。

    - OpenAI 系：prompt_tokens / completion_tokens，缓存在
      prompt_tokens_details.cached_tokens，推理在 completion_tokens_details.reasoning_tokens
    - DeepSeek：缓存命中另给 prompt_cache_hit_tokens
    - Kimi 等：顶层 cached_tokens
    - Anthropic 风格中转：input_tokens / output_tokens（input 不含缓存读）

    推理 token 已包含在 completion_tokens 里（OpenAI/DeepSeek 口径），只单列展示，不重复计费。
    """
    if not isinstance(raw, Mapping):
        return None
    prompt = raw.get("prompt_tokens")
    completion = raw.get("completion_tokens")
    anthropic_style = prompt is None and completion is None
    if anthropic_style:
        prompt, completion = raw.get("input_tokens"), raw.get("output_tokens")
    if prompt is None and completion is None:
        return None
    prompt_details = raw.get("prompt_tokens_details")
    completion_details = raw.get("completion_tokens_details")
    cached = 0
    if isinstance(prompt_details, Mapping):
        cached = nonnegative_int(prompt_details.get("cached_tokens"))
    cached = cached or nonnegative_int(raw.get("prompt_cache_hit_tokens")) or nonnegative_int(raw.get("cached_tokens"))
    prompt_count = nonnegative_int(prompt)
    if anthropic_style:
        cache_read = nonnegative_int(raw.get("cache_read_input_tokens"))
        cached = cached or cache_read
        prompt_count += cache_read + nonnegative_int(raw.get("cache_creation_input_tokens"))
    cache_fields = [raw.get('prompt_cache_hit_tokens'), raw.get('cached_tokens'), raw.get('cache_read_input_tokens')]
    if isinstance(prompt_details, Mapping):
        cache_fields.append(prompt_details.get('cached_tokens'))
    def valid_counter(value):
        try:
            return not isinstance(value, bool) and math.isfinite(float(value)) and float(value) >= 0
        except (TypeError, ValueError, OverflowError):
            return False
    cache_reported = any(valid_counter(value) for value in cache_fields)
    reasoning = 0
    if isinstance(completion_details, Mapping):
        reasoning = nonnegative_int(completion_details.get("reasoning_tokens"))
    return Usage(
        prompt_tokens=prompt_count,
        completion_tokens=nonnegative_int(completion),
        cached_tokens=min(cached, prompt_count),
        reasoning_tokens=reasoning, cache_reported=cache_reported,
    )


def _is_cjk(char: str) -> bool:
    code = ord(char)
    return (
        0x3040 <= code <= 0x30FF      # 日文假名
        or 0x3400 <= code <= 0x9FFF   # CJK 统一表意文字（含扩展 A）
        or 0xAC00 <= code <= 0xD7AF   # 韩文
        or 0xF900 <= code <= 0xFAFF
        or 0xFF00 <= code <= 0xFFEF   # 全角标点
    )


def estimate_text_tokens(text: str) -> int:
    """粗估 token 数：中日韩字符约 0.6、其它字符约 0.3（DeepSeek 文档给的换算）。

    只用于服务端没回传 usage 的兜底，记录会标成估算，仪表盘单独提示。
    """
    if not text:
        return 0
    cjk = sum(1 for char in text if _is_cjk(char))
    other = len(text) - cjk
    return max(1, round(cjk * 0.6 + other * 0.3))


def estimate_messages_tokens(messages: Any) -> int:
    """估算一组 chat messages 的输入 token；图片等非文本部分不计。"""
    total = 0
    for message in messages or []:
        if not isinstance(message, Mapping):
            continue
        content = message.get("content")
        if isinstance(content, str):
            total += estimate_text_tokens(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, Mapping) and isinstance(part.get("text"), str):
                    total += estimate_text_tokens(part["text"])
        for call in message.get("tool_calls") or []:
            if isinstance(call, Mapping):
                fn = call.get("function")
                if isinstance(fn, Mapping):
                    total += estimate_text_tokens(str(fn.get("arguments") or ""))
        total += 4  # 每条消息的角色/分隔开销
    return total


def normalize_pricing(raw: Any) -> Optional[dict[str, float]]:
    """校验单价配置；输入、输出都没填时视为未定价。缓存命中价缺省按输入价算。"""
    if not isinstance(raw, Mapping):
        return None

    def price(key: str) -> Optional[float]:
        value = raw.get(key)
        if value in (None, ""):
            return None
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return number if math.isfinite(number) and number >= 0 else None

    input_price, output_price = price("input"), price("output")
    if input_price is None and output_price is None:
        return None
    cached_price = price("cachedInput")
    return {
        "input": input_price or 0.0,
        "output": output_price or 0.0,
        "cachedInput": cached_price if cached_price is not None else (input_price or 0.0),
    }


# A provider's markup or discount on list prices: a relay's "0.5 倍". Out of
# this range is a typo, not a price.
PRICE_RATE_MIN, PRICE_RATE_MAX = 0.001, 100.0


def price_rate_value(raw: Any) -> Optional[float]:
    """A provider's rate on list prices; None when unset or invalid (= 1)."""
    if raw in (None, "") or isinstance(raw, bool):
        return None
    try:
        rate = float(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    return rate if math.isfinite(rate) and PRICE_RATE_MIN <= rate <= PRICE_RATE_MAX else None


def cost_of(row: Mapping[str, Any], pricing: Optional[Mapping[str, float]]) -> Optional[float]:
    """单条记录的花费（元）；未定价返回 None。"""
    if not pricing:
        return None
    prompt = nonnegative_int(row["prompt_tokens"])
    cached = min(nonnegative_int(row["cached_tokens"]), prompt)
    completion = nonnegative_int(row["completion_tokens"])
    return (
        (prompt - cached) * pricing["input"]
        + cached * pricing["cachedInput"]
        + completion * pricing["output"]
    ) / 1_000_000



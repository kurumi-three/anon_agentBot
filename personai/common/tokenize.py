"""Shared lightweight tokenizer: ASCII words + Chinese character bigrams (stdlib only).

Used by both episodic memory FTS indexing (`personai.memory.store`) and offline
study material search (`personai.learning.study_index`), so core memory never
depends on the optional learning/study domain.
"""
from __future__ import annotations

import re

_ASCII_RE = re.compile(r"[a-z0-9][a-z0-9+#.\-]*")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")

# Common question bigrams that carry no topic signal; dropped on the query side only.
_QUERY_STOP_BIGRAMS = frozenset(
    {
        "什么", "怎么", "怎样", "如何", "为什", "么是", "是什", "哪些", "哪个",
        "可以", "能不", "不能", "请问", "帮我", "一下", "这个", "那个", "的话",
        "有没", "没有", "是不", "不是", "还是", "或者", "以及", "关于", "对于",
        "告诉", "解释", "讲讲", "说说", "看看", "查查", "找找", "一个", "一道",
        "这道", "那道", "题目", "问题",
    }
)


def tokenize(text: str, *, for_query: bool = False) -> list[str]:
    """ASCII 词（≥2 字符或纯数字）+ 中文二字滑窗；单个汉字块保留原字。"""
    lowered = str(text or "").lower()
    tokens: list[str] = []
    for m in _ASCII_RE.finditer(lowered):
        word = m.group().strip(".-")
        if len(word) >= 2 or word.isdigit():
            tokens.append(word)
    for block in _CJK_RE.findall(lowered):
        if len(block) == 1:
            tokens.append(block)
            continue
        for i in range(len(block) - 1):
            bigram = block[i : i + 2]
            if for_query and bigram in _QUERY_STOP_BIGRAMS:
                continue
            tokens.append(bigram)
    if for_query:
        seen: dict[str, None] = {}
        for t in tokens:
            seen.setdefault(t, None)
        return list(seen)
    return tokens

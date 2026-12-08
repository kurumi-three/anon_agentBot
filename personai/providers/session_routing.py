"""Deterministic choice among the user's configured chat and fallback models."""
from __future__ import annotations

import hashlib
import json

from personai.providers.budget import measure


def configuration_signature(candidates) -> str:
    fields = ('provider_id', 'base_url', 'model', 'protocol', 'context_window', 'max_tokens',
              'supports_tools', 'supports_images', 'coding_model', 'reasoning_effort', 'thinking_mode')
    data = [[getattr(model, key, None) for key in fields] for model in candidates]
    return hashlib.sha256(json.dumps(data, ensure_ascii=False).encode()).hexdigest()


def choose(candidates, previous, signature, messages, *, coding, max_tokens, tools=None, resting):
    ready = [model for model in candidates if not resting(model.provider_id)] or candidates
    primary = ready[0]
    eligible = [model for model in ready if not getattr(primary, 'supports_tools', True)
                or getattr(model, 'supports_tools', True)]
    selected, reason = primary, '默认配置'
    if previous.get('signature') == signature:
        for model in eligible:
            if model.provider_id == previous.get('provider_id'):
                selected, reason = model, '沿用会话模型'
                break
    if coding:
        for model in eligible:
            if getattr(model, 'coding_model', False):
                selected, reason = model, '明确编程用途'
                break

    model = window_choice(selected, eligible, messages, tools, max_tokens)
    return model, reason if model is selected else '当前输入需要更大窗口'


def window_choice(selected, candidates, messages, tools, max_tokens):
    def budget(model):
        output = max_tokens if max_tokens is not None else getattr(model, 'max_tokens', None)
        return measure(messages, tools, context_window=getattr(model, 'context_window', None),
                       max_tokens=output, protocol=getattr(model, 'protocol', 'openai'))

    report = budget(selected)
    if report.input_budget is not None and report.total_tokens >= report.input_budget:
        for model in candidates:
            candidate = budget(model)
            if candidate.input_budget is not None and candidate.total_tokens < candidate.input_budget:
                return model
    return selected

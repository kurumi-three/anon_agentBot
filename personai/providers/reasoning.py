"""Model reasoning capabilities and wire parameters, without network discovery."""
from __future__ import annotations

import re
from dataclasses import replace
from typing import Literal

ReasoningEffort = Literal['default', 'off', 'enabled', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max']
_LABELS = {'default': '模型默认', 'off': '关闭', 'enabled': '开启', 'minimal': '极低',
           'low': '低', 'medium': '中', 'high': '高', 'xhigh': '超高', 'max': '最高'}


def validate_effort(value: str) -> str:
    if not isinstance(value, str) or value not in _LABELS:
        raise ValueError('不支持的思考强度')
    return value


def _family(protocol: str, model: str) -> str:
    name = model.lower().rsplit('/', 1)[-1]
    if protocol == 'openai' and name.startswith(('deepseek-v4', 'deepseek-flash')):
        return 'deepseek'
    if protocol in ('openai', 'openai-responses'):
        if re.match(r'^(o[134](?:-mini)?|gpt-5(?:\.\d+)?)(?:-|$)', name):
            if 'chat' not in name and 'pro' not in name and name not in ('o1-preview', 'o1-mini'):
                return 'openai'
        if re.match(r'^gpt-6(?:\.\d+)?(?:-|$)', name):
            return 'openai'
    if protocol == 'anthropic':
        if re.match(r'^claude-(?:opus|sonnet)-4-6(?:-|$)', name):
            return 'anthropic-adaptive'
        if re.match(r'^claude-(?:3-7-sonnet|(?:opus|sonnet|haiku)-4(?:-[15])?)(?:-|$)', name):
            return 'anthropic-budget'
    return ''


def capabilities(protocol: str, model: str) -> dict:
    family = _family(protocol, model)
    levels: tuple[str, ...] = ()
    if family == 'deepseek':
        levels = ('off', 'enabled', 'low', 'high', 'max')
    elif family == 'openai':
        levels = ('low', 'medium', 'high')
        name = model.lower().rsplit('/', 1)[-1]
        if re.match(r'^gpt-5\.[1-5](?:-|$)', name) and 'codex' not in name:
            levels = ('off', *levels)
        if re.match(r'^gpt-5\.[2-5](?:-|$)', name):
            levels = (*levels, 'xhigh')
    elif family == 'anthropic-adaptive':
        levels = ('off', 'low', 'medium', 'high')
        if 'opus' in model.lower():
            levels = (*levels, 'max')
    elif family == 'anthropic-budget':
        levels = ('off', 'enabled')
    return {'options': [{'value': value, 'label': _LABELS[value]} for value in ('default', *levels)]}


def supports(protocol: str, model: str, effort: str) -> bool:
    return any(option['value'] == effort for option in capabilities(protocol, model)['options'])


def configured_effort(config) -> str:
    effort = getattr(config, 'reasoning_effort', 'default')
    if effort != 'default':
        return validate_effort(effort)
    # Legacy thinkingMode only affected DeepSeek requests. Keep that scope.
    if _family(config.protocol, config.model) == 'deepseek':
        return {'enabled': 'enabled', 'disabled': 'off'}.get(getattr(config, 'thinking_mode', 'default'), 'default')
    return 'default'


def with_session_effort(config, effort: str):
    """Copy the per-turn configuration; unsupported overrides use model defaults."""
    validate_effort(effort)
    if effort == 'default' or not supports(config.protocol, config.model, effort):
        return config
    return replace(config, reasoning_effort=effort, thinking_mode='default')


def apply_parameters(payload: dict, config, output_limit: int | None) -> None:
    family = _family(config.protocol, config.model)
    effort = configured_effort(config)
    if effort != 'default' and not supports(config.protocol, config.model, effort):
        raise ValueError('当前模型不支持已配置的思考强度，请在模型设置中选择“模型默认”')
    if family == 'openai' and config.protocol == 'openai':
        # Reasoning models use a completion cap that includes hidden reasoning.
        if 'max_tokens' in payload:
            payload['max_completion_tokens'] = payload.pop('max_tokens')
        payload.pop('temperature', None)
    if effort == 'default':
        return
    if family == 'deepseek':
        payload['thinking'] = {'type': 'disabled' if effort == 'off' else 'enabled'}
        if effort not in ('off', 'enabled'):
            payload['reasoning_effort'] = effort
    elif family == 'openai':
        value = 'none' if effort == 'off' else effort
        if config.protocol == 'openai-responses':
            payload['reasoning'] = {'effort': value}
        else:
            payload['reasoning_effort'] = value
    elif effort == 'off':
        payload['thinking'] = {'type': 'disabled'}
    elif family == 'anthropic-adaptive':
        if payload.get('tool_choice', {}).get('type') in ('any', 'tool'):
            raise ValueError('当前模型启用思考时不支持强制工具选择，请使用 auto 工具选择')
        payload['thinking'] = {'type': 'adaptive'}
        payload['output_config'] = {'effort': effort}
    elif family == 'anthropic-budget':
        if payload.get('tool_choice', {}).get('type') in ('any', 'tool'):
            raise ValueError('当前模型启用思考时不支持强制工具选择，请使用 auto 工具选择')
        if output_limit is not None and output_limit <= 1024:
            raise ValueError('当前模型开启思考需要最大输出 token 大于 1024')
        budget = min(4096, max(1024, (output_limit or 4096) // 2))
        payload['thinking'] = {'type': 'enabled', 'budget_tokens': budget}

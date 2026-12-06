"""Session-scoped reasoning preferences shared by desktop and HTTP entry points."""
from personai.agent import sessions
from personai.agent.targets import get_target
from personai.providers.model_config import resolve_model_config, resolve_model_config_by_id
from personai.providers.reasoning import capabilities, configured_effort, supports, validate_effort


def snapshot(session_id: str = '') -> dict:
    session = sessions.get_session(session_id) if session_id else None
    if session_id and session is None:
        raise ValueError('会话不存在')
    target = get_target(str((session or {}).get('agent_target_id') or '')) if session else None
    provider_id = str((target or {}).get('providerId') or '')
    config = resolve_model_config_by_id(provider_id) if provider_id else resolve_model_config()
    if config is None:
        raise ValueError('会话模型配置不可用')
    editable = not session or (session.get('runtime_kind') in ('', 'chat_api')
                              and session.get('kind') in ('chat', 'agent', 'task')
                              and not session.get('parent_session_id'))
    effort = str((session or {}).get('reasoning_effort') or 'default')
    options = capabilities(config.protocol, config.model)['options'] if editable else []
    compatible = supports(config.protocol, config.model, effort)
    return {'sessionId': session_id, 'revision': int((session or {}).get('reasoning_revision') or 0),
            'effort': effort, 'effectiveEffort': configured_effort(config) if effort == 'default' or not compatible else effort,
            'model': config.model, 'options': options, 'editable': editable,
            'notice': '' if compatible else '当前模型不支持会话保存的档位，本轮使用模型默认配置。'}


def read(session_id: str = '') -> dict:
    try:
        return {'ok': True, 'preference': snapshot(session_id)}
    except (ValueError, RuntimeError, OSError) as exc:
        return {'ok': False, 'error': str(exc)}


def save(session_id: str, effort: str, revision: int) -> dict:
    try:
        validate_effort(effort)
        current = snapshot(session_id)
        if not session_id or not current['editable']:
            raise ValueError('当前会话不支持调整思考强度')
        if not any(option['value'] == effort for option in current['options']):
            raise ValueError('当前模型不支持此思考强度，请重新读取')
        sessions.set_reasoning_effort(session_id, effort, revision)
        return read(session_id)
    except (ValueError, RuntimeError, OSError) as exc:
        result = read(session_id)
        return {**result, 'ok': False, 'error': str(exc)}

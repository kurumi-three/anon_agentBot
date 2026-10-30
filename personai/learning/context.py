"""Bind learning tools to the actual Host session; models cannot choose a scope."""
from contextlib import contextmanager
from contextvars import ContextVar
import json

from personai.agent import sessions
from personai.agent.tool_evidence import redact_text
from personai.common.log import get_logger
from . import store

_context = ContextVar('learning_context', default=None)
_log = get_logger('learning')


@contextmanager
def runtime_context(session_id, turn_id, profile=None, *, should_stop=lambda: False):
    value = None
    try:
        session = sessions.get_session(session_id)
        turn = sessions.get_turn(turn_id)
        if session and turn and turn['session_id'] == session_id:
            saved = (sessions.get_harness_spec(session_id) or {}).get('conversation')
            actual = saved if isinstance(saved, dict) else (profile or {})
            channel = actual.get('channel')
            workspace = str(session.get('workspace_id') or '')
            if channel == 'qq':
                sender = str(actual.get('senderId') or '')
                if sender:
                    # 好友会话：学习记录也隔离到好友自己的命名空间
                    scope = ('qq', f'qq-friend:{sender}')
                else:
                    scope = ('qq', workspace if workspace.startswith('qq:') else 'session:' + session_id)
            elif channel in {'desktop', 'pet'}:
                scope = ('desktop', workspace)
            else:
                scope = ('task', workspace or 'session:' + session_id)
            value = {'session_id': session_id, 'turn_id': turn_id, 'scope': scope, 'should_stop': should_stop}
    except Exception:
        _log.debug('无法绑定学习记录范围', exc_info=True)
    token = _context.set(value)
    try:
        yield
    finally:
        _context.reset(token)


def current():
    context = _context.get()
    if context is None:
        raise ValueError('学习工具需要有效的桌宠或任务会话')
    if context['should_stop']():
        raise ValueError('本轮已取消，未更改学习记录')
    return context


def source():
    context = current()
    turn = sessions.get_turn(context['turn_id'])
    if not turn or turn['session_id'] != context['session_id'] or turn['status'] in ('completed', 'cancelled', 'failed'):
        raise ValueError('来源会话已经结束，请在新一轮对话中记录')
    messages = sessions.list_turn_messages(context['turn_id'])
    user = next((str(m.get('content') or '') for m in reversed(messages) if m.get('role') == 'user'), '')
    if not user.strip():
        raise ValueError('缺少真实用户输入，未记录学习状态')
    return {'kind': 'conversation', 'session_id': context['session_id'], 'turn_id': context['turn_id'],
            'user_text': redact_text(user, limit=6000)}


def answer_source():
    result = source()
    messages = sessions.list_turn_messages(result['turn_id'])
    message = next((m for m in reversed(messages) if m.get('role') == 'user'), None)
    if not message or len(str(message.get('content') or '')) > 6000:
        raise ValueError('作答最多 6000 字，请分成更短的评估题后重试')
    result['message_created_at'] = message['created_at']
    return result


def summary(detail):
    """Bound the model-facing result; full history stays in the management page."""
    return {key: detail[key] for key in ('id', 'title', 'goal', 'revision', 'current_node', 'next_node')} | {
        'nodes': [{key: node[key] for key in ('id', 'title', 'status')} for node in detail['nodes']],
        'open_mistakes': [{key: item[key] for key in ('id', 'node_id', 'topic', 'misunderstanding', 'correction', 'follow_up')}
                         for item in detail['misconceptions'] if item['status'] == 'open'][:8],
        'assessments': [{k: a[k] for k in ('id', 'node_id', 'status', 'verdict', 'revision')} for a in detail.get('assessments', [])[:60]],
    }


def context_for_turn(query):
    context = _context.get()
    if context is None:
        return ''
    try:
        from .assessments import session_pending
        from . import workflow
        routing = workflow.manifest()
        pending = session_pending(context['scope'], context['session_id'])
        subjects = store.list_subjects(context['scope'])
        matches = [item for item in subjects if item['title'] in query]
        if not workflow.active(query, routing, subject_match=bool(matches), has_subjects=bool(subjects), pending=bool(pending)):
            return ''
        selected = matches[0] if len(matches) == 1 else subjects[0] if len(subjects) == 1 else None
        if selected is None and len(pending) == 1:
            selected = next((s for s in subjects if s['id'] == pending[0]['subject_id']), None)
        if selected:
            detail = store.get_subject(selected['id'], context['scope'])
            node = detail['next_node']
            payload = {'subject_id': detail['id'], 'title': detail['title'], 'revision': detail['revision'],
                       'goal': detail['goal'][:300], 'next_node': {k: node[k] for k in ('id', 'title', 'status')} if node else None,
                       'open_mistakes': [{k: m[k][:180] for k in ('topic', 'misunderstanding', 'follow_up')}
                                        for m in detail['misconceptions'] if m['status'] == 'open'][:3]}
            payload['pending_assessments'] = [{k: a[k] for k in ('id', 'node_id', 'status', 'revision')}
                for a in detail.get('assessments', []) if a['status'] in ('awaiting_answer', 'awaiting_review')][:5]
        else:
            payload = {'subjects': [{'id': s['id'], 'title': s['title']} for s in subjects[:20]],
                       'selection_required': len(subjects) > 1}
        return workflow.compose(query, payload, data=routing, pending=bool(pending))
    except Exception:
        _log.warning('学习进度读取失败，本轮未注入学习记录', exc_info=True)
        return ''

"""Bind model tool calls to the Host-owned session and turn."""
from contextlib import contextmanager
from contextvars import ContextVar
from personai.agent import sessions

_current = ContextVar('host_tool_context', default=None)


@contextmanager
def runtime_context(session_id, turn_id, *, should_stop=lambda: False):
    token = _current.set((session_id, turn_id, should_stop))
    try:
        yield
    finally:
        _current.reset(token)


def optional_current():
    return _current.get()


def current():
    value = _current.get()
    if value is None or value[2]():
        raise ValueError('没有有效运行会话，或本轮已取消')
    sid, tid, _ = value
    turn = sessions.get_turn(tid)
    if not turn or turn['session_id'] != sid or turn['status'] in ('completed', 'failed', 'cancelled', 'interrupted'):
        raise ValueError('工具所属轮次已经结束')
    return sid, tid

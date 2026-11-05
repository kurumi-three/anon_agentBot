"""Bind model tool calls to the Host-owned session and turn."""
from contextlib import contextmanager
from contextvars import ContextVar
from personai.agent import sessions

_current = ContextVar('host_tool_context', default=None)
_transient = ContextVar('host_tool_transient_state', default=None)


@contextmanager
def runtime_context(session_id, turn_id, *, should_stop=lambda: False):
    token = _current.set((session_id, turn_id, should_stop))
    state_token = _transient.set({})
    try:
        yield
    finally:
        _transient.reset(state_token)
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


def transient_state(namespace: str) -> dict:
    """Return tool-owned state discarded when this runtime invocation ends."""
    current()
    state = _transient.get()
    if state is None:
        raise ValueError('没有有效工具运行上下文')
    return state.setdefault(namespace, {})

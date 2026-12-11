"""Bind model tool calls to the Host-owned session and turn."""
from contextlib import contextmanager
from contextvars import ContextVar
from personai.agent import sessions

_current = ContextVar('host_tool_context', default=None)
_delegation = ContextVar('host_delegation', default=None)
_transient = ContextVar('host_tool_transient_state', default=None)


@contextmanager
def runtime_context(session_id, turn_id, *, should_stop=lambda: False, delegation=None):
    token = _current.set((session_id, turn_id, should_stop))
    delegation_token = _delegation.set(delegation)
    state_token = _transient.set({})
    try:
        yield
    finally:
        _delegation.reset(delegation_token)
        _transient.reset(state_token)
        _current.reset(token)


def current_delegation():
    return _delegation.get()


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


@contextmanager
def capture_file_change(path, root, original, written, *, syntax=None):
    from personai.agent.file_change_store import capture
    session_id, turn_id = current()
    with sessions._write_lock, sessions._connect() as conn:
        with capture(conn, session_id, turn_id, path, root, original, written, syntax=syntax):
            yield


def transient_state(namespace: str) -> dict:
    """Return tool-owned state discarded when this runtime invocation ends."""
    current()
    state = _transient.get()
    if state is None:
        raise ValueError('没有有效工具运行上下文')
    return state.setdefault(namespace, {})


def recovery_refusal(call, spec) -> str:
    """Prevent exact side-effect replay in an automatically continued attempt."""
    bound = optional_current()
    if bound is None:
        return ''
    caps = spec.capabilities
    if not (caps.filesystem in ('write', 'read-write') or caps.process or caps.desktop
            or any(not value.endswith('.read') for value in caps.data)):
        return ''
    state = transient_state('startup-recovery')
    grant = current_delegation()
    source_session, source_turn = (grant.parent_session, grant.parent_turn) if grant else bound[:2]
    if 'fingerprints' not in state:
        turn = sessions.get_turn(source_turn) or {}
        fingerprints = set()
        automatic = ('startup-continuation:', 'goal-continuation:')
        recovered = str(turn.get('client_submit_id') or '').startswith('startup-continuation:')
        if str(turn.get('client_submit_id') or '').startswith(automatic):
            source = turn.get('retry_of_turn_id')
            visited = set()
            with sessions._connect() as conn:
                while source and source not in visited:
                    visited.add(source)
                    fingerprints.update(row[0] for row in conn.execute(
                        """SELECT f.fingerprint FROM agent_tool_fingerprints f
                           JOIN agent_tool_executions e ON e.id=f.execution_id
                           WHERE e.turn_id=? AND e.session_id=? AND e.executed IS NOT 0""",
                        (source, source_session)))
                    previous = sessions.get_turn(source) or {}
                    recovered = recovered or str(previous.get('client_submit_id') or '').startswith('startup-continuation:')
                    source = previous.get('retry_of_turn_id')
        state['fingerprints'] = fingerprints if recovered else set()
    from personai.tools.call_fingerprint import fingerprint
    if fingerprint(call) in state['fingerprints']:
        return '此操作在恢复前已经执行。请使用已有回执核对当前状态，并继续剩余工作；本次重复操作未执行。'
    return ''

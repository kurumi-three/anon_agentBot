"""Closed approval outcomes and execution-scoped authorization bindings."""
from dataclasses import dataclass, field
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from threading import Lock

_environment = ContextVar('tool_approval_environment', default='unknown')
_authorized = ContextVar('tool_authorized_call', default=None)
_remembered_write = ContextVar('tool_remembered_write', default=None)
UNAVAILABLE = '当前运行环境不能接收人工确认，操作没有执行。这是环境限制，修改参数或重复调用无效；请在支持确认的桌面会话操作，或预先配置该任务允许的具体能力。'


def availability():
    return _environment.get()


def bind_environment(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        available = kwargs.get('approval_available')
        if available is None:
            available = _environment.get() != 'unavailable' and callable(kwargs.get('request_approval'))
        token = _environment.set('interactive' if available and callable(kwargs.get('request_approval')) else 'unavailable')
        try:
            return fn(*args, **kwargs)
        finally:
            _environment.reset(token)
    return wrapped


@dataclass(frozen=True)
class ApprovalTarget:
    call_id: str
    fingerprint: str
    spec: object
    scope: tuple[str, str]

    @classmethod
    def capture(cls, call, spec):
        from .policy_engine import operation_fingerprint
        from personai.agent.tool_context import optional_current, current
        return cls(call.id, operation_fingerprint(call), spec,
                   current() if optional_current() is not None else ())

    def matches(self, call, spec):
        try:
            other = self.capture(call, spec)
            return (self.spec is other.spec and self.call_id == other.call_id
                    and self.fingerprint == other.fingerprint and self.scope == other.scope)
        except Exception:
            return False


@dataclass
class _ExecutionAuthorization:
    spec: object
    key: tuple
    used: bool = False
    lock: object = field(default_factory=Lock)


@contextmanager
def authorized_call(spec, decision):
    """Bind the pre-approval snapshot, never re-fingerprint a possibly edited call."""
    token = _authorized.set(_ExecutionAuthorization(spec, decision.authorization_key()))
    try:
        yield
    finally:
        _authorized.reset(token)


def authorization_active():
    return _authorized.get() is not None


def is_authorized(spec, decision):
    saved = _authorized.get()
    return (saved is not None and not saved.used and saved.spec is spec
            and saved.key == decision.authorization_key())


def consume_authorization(spec, decision):
    saved = _authorized.get()
    if saved is None:
        return False
    with saved.lock:
        if not is_authorized(spec, decision):
            return False
        saved.used = True
        return True


@contextmanager
def authorized_rule(permission):
    """Limit a workspace-write override to the exact rule and operation inspected."""
    token = _remembered_write.set(permission)
    try:
        yield
    finally:
        _remembered_write.reset(token)


def saved_rule_authorization():
    return _remembered_write.get()


def file_rule(session_id, root, directory, tool):
    from personai.agent.file_permissions import approval_rule
    return approval_rule(session_id, root, directory, tool)


def remember_write(permission, tool, *, workspace, stopped):
    from personai.agent.file_permissions import remember_approval
    remember_approval(permission.scope, permission.policy_root, permission.policy_revision,
                      permission.rule_directory, tool, workspace=workspace, stopped=stopped)


@dataclass(frozen=True)
class Approval:
    outcome: str
    content: str = ''
    remember: str = ''

    @property
    def decision(self):
        return {'allowed-once': 'approve', 'cancelled': 'cancel', 'revised': 'revise'}.get(self.outcome, 'reject')


def request(interaction, answerer, *, policy='ask', allow_unbound=False):
    """One dispatcher for file and tool confirmations.

    Managed turns always use durable approval audit and closed outcomes. The
    explicitly enabled library path retains the existing `revise` response;
    it does not grant access to a managed session.
    """
    from personai.agent.tool_context import current, optional_current
    from personai.agent.file_permissions import audit
    from personai.providers.provider_transport import RequestCancelled, RequestDeadlineExceeded
    scope = None
    try:
        if optional_current() is not None:
            scope = current()
        elif not allow_unbound:
            return Approval('unavailable', '审批没有有效的运行轮次')
        if scope is not None:
            audit(*scope, 'approval/asked', {'id': interaction.get('interactionId'), 'policy': policy})
        if policy == 'never':
            result = Approval('rejected', '本会话策略禁止请求授权；操作没有执行')
        elif policy != 'ask' or availability() == 'unavailable' or not callable(answerer):
            result = Approval('unavailable', UNAVAILABLE)
        else:
            raw = answerer(interaction)
            value = raw.get('decision') if isinstance(raw, dict) else None
            if scope is None:
                value = str(value or '').strip().lower()
            content = str(raw.get('content') or '') if isinstance(raw, dict) else ''
            if value == 'approve':
                result = Approval('allowed-once', content)
            elif (scope is not None and interaction.get('approvalScope')
                  and value in ('approve_session', 'approve_workspace')):
                result = Approval('allowed-once', content, value)
            elif value in ('reject', 'cancel'):
                result = Approval('cancelled' if value == 'cancel' else 'rejected', content)
            elif scope is None and value == 'revise':
                result = Approval('revised', content)
            else:
                result = Approval('unavailable', '审批返回值不合法')
        if scope is not None:
            if current() != scope:
                return Approval('unavailable', '审批所属会话已变化，操作没有执行')
            audit(*scope, 'approval/decided', {'id': interaction.get('interactionId'), 'outcome': result.outcome})
        elif optional_current() is not None:
            return Approval('unavailable', '审批所属会话已变化，操作没有执行')
        return result
    except (RequestCancelled, RequestDeadlineExceeded):
        raise
    except Exception:
        return Approval('unavailable', '审批未能完成，操作没有执行')

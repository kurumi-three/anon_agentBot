"""Per-call application file boundary and exact, once-only escalation.

No OS isolation is claimed. Providers/registries keep no mutable policy.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
import hashlib
import json
from pathlib import Path

_override = ContextVar('file_policy_override', default=None)
RESERVED = {'sandbox_permissions', 'justification'}
RANK = {'read-only': 0, 'workspace-write': 1, 'danger-full-access': 2}


def current_policy():
    from personai.agent.tool_context import optional_current, current
    from personai.agent.file_permissions import ensure
    if optional_current() is None:
        return None
    sid, _ = current()
    policy = ensure(sid)
    override = _override.get()
    if override is not None:
        policy = {**policy, 'mode': override}
    root = Path(policy['root'])
    if not root.is_dir() or root.resolve(strict=True) != root:
        raise ValueError('sandbox runner failure: 会话工作区不存在或路径已被重定向')
    return policy


def current_session_id():
    """The session of the running tool call (raises when there is none)."""
    from personai.agent.tool_context import current
    return current()[0]


def capture_file_change(path, root, original, written, *, syntax=None):
    from personai.agent.tool_context import capture_file_change as capture
    return capture(path, root, original, written, syntax=syntax)


def session_policy(session_id):
    """A session's saved file policy by id, or None (0021: turn assembly asks
    before any tool context is bound)."""
    from personai.agent.file_permissions import get
    return get(session_id)


def receipt_for_written_file(path, *, config=None):
    """A delivery receipt for a file a tool has just written (0019)."""
    from personai.agent.artifacts import receipt_for_written_file as receipt
    return receipt(path, config=config)


def apply(config):
    policy = current_policy()
    if policy is None:
        return config
    root = Path(policy['root'])
    # A config already bound to this session and narrowed to the workspace (a
    # write target, 0022) keeps that narrowing: applying again must not widen it.
    narrowed = config.workspace_root.resolve() == root and config.read_scope == 'workspace' and getattr(
        config, 'session_bound', False)
    return replace(config, workspace_root=root,
        allowed_paths=config.allowed_paths if config.workspace_root.resolve() == root else [],
        extra_roots=config.extra_roots if narrowed else (),
        read_scope='workspace' if narrowed else SESSION_READ_SCOPE,
        danger_full_access=policy['mode'] == 'danger-full-access', session_bound=True)


def for_writing(config):
    """Write targets stay in the session workspace (plus the session's own scratch dir in workspace-write mode) unless danger-full-access is active."""
    applied = apply(config)
    if applied.danger_full_access:
        return applied
    extra: tuple[Path, ...] = ()
    policy = current_policy()
    if policy is not None and policy.get('mode') == 'workspace-write':
        from personai.common.scratch import ensure_session_scratch_dir
        scratch_dir = ensure_session_scratch_dir(current_session_id())
        if scratch_dir is not None:
            extra = (scratch_dir,)
    return replace(applied, read_scope='workspace', extra_roots=extra)


# Decision 0022: as in DeepSeek Harness, a session reads anywhere on this
# computer at every permission level; writes stay inside its project (the
# policy engine narrows write targets to the workspace). Credentials, device
# paths and PersonAI's own data stay refused for reads too.
SESSION_READ_SCOPE = 'anywhere'


def fingerprint(call):
    payload = {'name': call.name, 'arguments': {key: value for key, value in call.arguments.items() if key not in RESERVED}}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def record_denial(call, required):
    from personai.agent.tool_context import current
    from personai.agent import sessions
    sid, tid = current()
    with sessions._write_lock, sessions._connect() as conn:
        conn.execute("INSERT OR IGNORE INTO agent_file_denials(session_id,turn_id,fingerprint,required_mode,state) VALUES(?,?,?,?,'pending')", (sid, tid, fingerprint(call), required))


def consume_denial(call, requested):
    from personai.agent.tool_context import current
    from personai.agent import sessions
    sid, tid = current()
    with sessions._write_lock, sessions._connect() as conn:
        cursor = conn.execute("UPDATE agent_file_denials SET state='used' WHERE session_id=? AND turn_id=? AND fingerprint=? AND required_mode=? AND state='pending'",
            (sid, tid, fingerprint(call), requested))
    return cursor.rowcount == 1


def is_escalated():
    return _override.get() is not None


@contextmanager
def one_call(mode):
    token = _override.set(mode)
    try:
        yield
    finally:
        _override.reset(token)


def failure(call, text, kind='runner-failure'):
    from .types import ToolResult
    return ToolResult(False, '', f'[sandbox: {kind}] {text}', name=call.name, call_id=call.id)


def import_paths(args, cfg):
    """Resolve every source and the real destination before an import can run."""
    import stat
    from personai.learning import study_ingest
    from personai.agent.artifacts import safe_local_path
    from .policy import resolve_in_workspace, PathSandboxError
    raw = str(args.get('path') or '').strip().strip('"').strip("'")
    target = resolve_in_workspace(raw, cfg)
    files = study_ingest._collect(target)
    for source in files:
        resolve_in_workspace(str(source), cfg)
    relative = '/'.join(('study',
        study_ingest._safe_dir_name(args.get('collection') or study_ingest.DEFAULT_COLLECTION),
        study_ingest._safe_dir_name(args.get('subject'))))
    destination = safe_local_path(cfg.workspace_root, relative, cfg)
    # Re-imports may replace notes; never follow existing output aliases.
    if destination.exists():
        for existing in destination.rglob('*'):
            safe_local_path(cfg.workspace_root, existing.relative_to(cfg.workspace_root).as_posix(), cfg)
            info = existing.lstat()
            if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
                raise PathSandboxError('导入目标含硬链接，操作未执行')
    return target, files, cfg.workspace_root / 'study'



def prepare_escalation(call, spec):
    """Validate/consume the previous exact denial before invoking an answerer.

    The caller passes the spec it is about to execute; looking it up here in
    the default registry would also pull every tool module into this one.
    """
    target = call.arguments.get('sandbox_permissions')
    reason = call.arguments.get('justification')
    if reason is not None and target is None:
        return failure(call, 'justification 必须与 sandbox_permissions 一起提供', 'invalid-request'), None
    if target is None:
        return None, None
    from .capabilities import file_tool
    if not file_tool(spec) or target not in ('workspace-write', 'danger-full-access'):
        return failure(call, '这个工具或权限模式不支持升格', 'invalid-request'), None
    try:
        policy = current_policy()
        if policy is None:
            raise ValueError('没有有效会话')
        if target == policy['mode']:
            return None, None
        if RANK[target] < RANK[policy['mode']]:
            raise ValueError('不能请求比当前更窄的执行模式')
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 400:
            raise ValueError('升格必须提供一句简短理由')
        if target == 'danger-full-access' and not policy['fullAccessAvailable']:
            raise ValueError('部署配置未开启完全访问')
        if not consume_denial(call, target):
            raise ValueError('只能在同一轮真实拒绝后，对完全相同的工具和参数升格一次，且使用最窄模式')
        return None, {**policy, 'requestedMode': target, 'reason': reason.strip()}
    except Exception as exc:
        return failure(call, str(exc), 'invalid-request'), None


def availability():
    """返回 (ok, reason, policy)。ok=False 表示本轮所有文件工具都会被拒绝执行。

    提示词需要先知道这件事，否则会一边说「你能读工作区文件」、一边在
    runtime_snapshot 里说「文件工具不可用」，模型只能自己编一个理由。
    policy 一并返回，调用方不必再查一次（ensure 是一次 DB 读）。
    """
    try:
        policy = current_policy()
    except (ValueError, OSError) as exc:
        return False, str(exc), None
    return True, '', policy


def runtime_snapshot():
    ok, reason, policy = availability()
    if not ok:
        return {'role': 'user', 'content': '[PersonAI 文件权限快照] 文件工具不可用：' + reason + '。普通对话仍可继续。'}
    if policy is None:
        return None
    escalation_modes = ([mode for mode in ('workspace-write', 'danger-full-access')
        if RANK[mode] > RANK[policy['mode']] and (mode != 'danger-full-access' or policy['fullAccessAvailable'])]
        if policy['approval'] == 'ask' else [])
    from .approval import availability as approval_availability
    attended = approval_availability()
    if attended == 'unavailable':
        escalation_modes = []
    return {'role': 'user', 'content': '[PersonAI 文件权限快照] ' + json.dumps({
        'root': policy['root'], 'mode': policy['mode'], 'approval': policy['approval'],
        'approvalAvailability': attended,
        'revision': policy['revision'], 'readScope': SESSION_READ_SCOPE,
        'networkTools': 'blocked' if policy['network_blocked'] else 'configured', 'enforcement': 'partial/application',
        'escalationModes': escalation_modes}, ensure_ascii=False) +
        '\n读文件、列目录、搜索可以用绝对路径访问这台电脑上的其他目录，不用申请权限；'
        '凭据文件（密钥、.ssh、.env 等）与 PersonAI 自己的数据目录不能读。相对路径从本会话工作区算起。'
        '文件写入取决于 mode（workspace-write 写本工作区，danger-full-access 可跨目录写）；专用记忆和学习记录仍走独立的范围及确认规则。'
        '完全文件访问仍拒绝凭据文件与 PersonAI 数据目录，不会关闭本会话联网工具。'
        '用户明确要求且已有工具支持时先直接调用；需要更高文件权限时，运行时会针对原调用直接发起审批。'
        '不要添加 sandbox_permissions 或 justification，也不要为了触发审批重复调用。'
        '审批不可用属于运行环境限制，不能通过修改参数、口头点头或重试绕过。'}


def runtime_capability_snapshot():
    """Remote/narrow registries get policy state without any local path details."""
    from .approval import availability as approval_availability
    try:
        policy = current_policy()
    except (ValueError, OSError):
        return {'role': 'user', 'content': '[PersonAI 工具权限快照] 当前会话无法读取有效权限策略；联网工具不可用。不要请求文件升格，也不要猜测本地目录。'}
    if policy is None:
        return None
    return {'role': 'user', 'content': '[PersonAI 工具权限快照] ' + json.dumps({
        'networkTools': 'blocked' if policy['network_blocked'] else 'configured',
        'approval': policy['approval'], 'approvalAvailability': approval_availability(),
    }, ensure_ascii=False) + '\n联网工具仍受全局开关和域名规则限制。审批不可用时操作不会执行，修改参数或重试不能解除限制。'}

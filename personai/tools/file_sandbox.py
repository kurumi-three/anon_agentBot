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
FILE_TOOLS = {'list_files': 'read', 'read_file': 'read', 'search_workspace': 'read',
              'search_study': 'read', 'import_study_material': 'write', 'save_document': 'write'}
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


def apply(config):
    policy = current_policy()
    if policy is None:
        return config
    return replace(config, workspace_root=Path(policy['root']), allowed_paths=[], extra_roots=(),
        read_scope='anywhere',
        danger_full_access=policy['mode'] == 'danger-full-access')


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


def check(call):
    """Return a preflight failure, or None. No handler runs on denial/failure."""
    if call.name not in FILE_TOOLS:
        return None
    try:
        policy = current_policy()
        if policy is None:
            return None  # Non-Agent callers retain the existing explicit config contract.
        from .policy import load_tools_config, locate_workspace_path, PathSandboxError
        cfg = apply(load_tools_config())
        path = ('deliverables/' + str(call.arguments.get('filename') or '')) if call.name == 'save_document' else (
            'study' if call.name == 'search_study' else call.arguments.get('path', '.'))
        try:
            if call.name == 'import_study_material':
                import_paths(call.arguments, cfg)
            else:
                # Read scope does not grant writes beyond the session root.
                target_cfg = (replace(cfg, read_scope='workspace')
                    if FILE_TOOLS[call.name] == 'write' and not cfg.danger_full_access else cfg)
                locate_workspace_path(path, target_cfg)
        except PathSandboxError as exc:
            if 'escapes workspace root' not in str(exc) and 'outside allowedPaths' not in str(exc):
                return failure(call, str(exc), 'hard-denial')
            required = 'danger-full-access'
        else:
            required = 'workspace-write' if FILE_TOOLS[call.name] == 'write' and policy['mode'] == 'read-only' else ''
        if not required:
            return None
        record_denial(call, required)
        available = policy['approval'] == 'ask' and (required != 'danger-full-access' or policy['fullAccessAvailable'])
        guidance = (f' 同一轮次直接原样重试一次，附 sandbox_permissions="{required}" 和一句 justification；系统会发起审批，不要先在正文另问一次。'
            if available else ' 当前策略不允许升格；请说明限制。')
        reason = ('当前只读允许读取文件，但本次操作需要写入权限。'
            if required == 'workspace-write' else '本次操作需要写入会话工作区之外的目录。')
        return failure(call, f'file access denied under {policy["mode"]} mode。' + reason + guidance, 'denial')
    except Exception as exc:
        return failure(call, str(exc))


def prepare_escalation(call):
    """Validate/consume the previous exact denial before invoking an answerer."""
    target = call.arguments.get('sandbox_permissions')
    reason = call.arguments.get('justification')
    if reason is not None and target is None:
        return failure(call, 'justification 必须与 sandbox_permissions 一起提供', 'invalid-request'), None
    if target is None:
        return None, None
    if call.name not in FILE_TOOLS or target not in ('workspace-write', 'danger-full-access'):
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
    return {'role': 'user', 'content': '[PersonAI 文件权限快照] ' + json.dumps({
        'root': policy['root'], 'mode': policy['mode'], 'approval': policy['approval'],
        'revision': policy['revision'], 'readScope': 'anywhere', 'enforcement': 'partial/application',
        'escalationModes': escalation_modes}, ensure_ascii=False) +
        '\n读取、列目录和搜索支持工作区外的本地绝对路径，无需升格或新建会话；相对路径仍从 root 解析。'
        '只读限制写入，不限制普通本地文件的读取；read-only 和 workspace-write 仍过滤敏感文件和禁止目录。'
        '读取其他目录不会改变会话工作区或写入权限。按用户给出的路径正常调用工具，完成后汇总实际结果。'
        '对于用户明确要求且已有工具支持的操作，先直接调用，不要在正文索要「点头」后才尝试。只在真实拒绝且返回升格指引后直接原样重试，由系统审批；escalationModes 为空时不得承诺可申请升格。已有会话写入根不能由模型调整，用户口头答应也不会改变策略。缺少编辑工具或工具不支持该文件时，说明能力限制并提供改动方案，不要把它说成「开权限就能写」。'}

"""Durable, per-session file policy. UI setters are separate from one-call approval.

This is application enforcement, not an operating-system sandbox. Outbound tools
have a separate durable restriction; model transport and scoped stores do not
become isolated merely by selecting a filesystem mode.
"""
from __future__ import annotations

import json
from pathlib import Path
from personai.agent import sessions
from personai.common import event_bus

MODES = ('read-only', 'workspace-write', 'danger-full-access')
PRESETS = {
    'read-only': ('read-only', 'ask'),
    'workspace-write': ('workspace-write', 'ask'),
    'danger-full-access': ('danger-full-access', 'never'),
}


def full_access_enabled():
    from personai.config import load_app_config
    config = load_app_config()
    section = config.get('tools') if isinstance(config, dict) else None
    return isinstance(section, dict) and section.get('allowFullAccess') is True


def initial_policy(spec=None, parent_session_id=''):
    if parent_session_id:
        parent = get(parent_session_id)
        if parent:
            if parent['mode'] == 'danger-full-access' and not full_access_enabled():
                raise ValueError('部署已关闭完全访问，不能把该策略继承到新会话')
            return {key: parent[key] for key in ('root', 'mode', 'approval', 'network_blocked')}
        raise ValueError('父会话没有固定工作区，不能为子会话推断目录')
    from personai.tools.policy import load_tools_config, validate_workspace_root
    config = load_tools_config()
    data = (spec or {}).get('filePolicy') or {}
    if not isinstance(data, dict):
        raise ValueError('Invalid filePolicy')
    root, error = validate_workspace_root(str(data.get('root') or config.workspace_root))
    if root is None:
        raise ValueError(error)
    preset = data.get('preset', 'read-only')
    if preset not in PRESETS or (preset == 'danger-full-access' and not full_access_enabled()):
        raise ValueError('权限预设不可用')
    mode, approval = PRESETS[preset]
    return {'root': str(root), 'mode': mode, 'approval': approval, 'network_blocked': int(mode == 'danger-full-access')}


def insert(conn, session_id, policy):
    conn.execute("INSERT INTO agent_file_policies(session_id, root, mode, approval, revision, network_blocked) VALUES(?,?,?,?,1,?)", (session_id, policy['root'], policy['mode'], policy['approval'], int(policy.get('network_blocked', 0))))


def get(session_id):
    with sessions._connect() as conn:
        row = conn.execute('SELECT * FROM agent_file_policies WHERE session_id=?', (session_id,)).fetchone()
    if row is None:
        return None
    result = dict(row)
    if result.get('mode') not in MODES or result.get('approval') not in ('ask','never'):
        raise ValueError('会话文件权限状态无效，文件工具已关闭')
    result['preset'] = next((name for name, pair in PRESETS.items()
        if pair == (result['mode'], result['approval'])), 'custom')
    # 0022: reads are not confined to the workspace at any level (as in DSH).
    result.update(readScope='anywhere',
        networkTools='blocked' if result['network_blocked'] else 'configured',
        enforcement='partial', enforcementKind='application',
        limitation='工具能力与路径的软件层校验，没有操作系统隔离。普通文件读取不限于会话工作区（凭据文件与 PersonAI 自己的数据除外），写入限于会话工作区；专用记忆、学习记录单独控制。联网限制只约束工具，不包括模型请求和聊天回复。',
        fullAccessAvailable=full_access_enabled())
    return result


def ensure(session_id):
    saved = get(session_id)
    if saved:
        if saved['mode'] == 'danger-full-access' and not saved['fullAccessAvailable']:
            raise ValueError('部署已关闭完全访问，请切换到只读或工作区可写；文件工具已关闭')
        from personai.tools.policy import validate_workspace_root
        root, error = validate_workspace_root(saved['root'])
        if root is None or str(root) != saved['root']:
            raise ValueError(error or '会话工作区已被重定向')
        return saved
    session = sessions.get_session(session_id)
    if session is None:
        raise ValueError('会话不存在')
    raise ValueError('旧会话没有固定工作区，请选择目录后创建新会话；不会套用当前全局目录')


def set_policy(session_id, *, preset='', mode='', approval='', revision):
    current = get(session_id)
    if current is None:
        raise ValueError('此会话没有固定工作区，请新建会话')
    if preset:
        if preset not in PRESETS:
            raise ValueError('不能选择自定义或未知预设')
        mode, approval = PRESETS[preset]
    mode, approval = mode or current['mode'], approval or current['approval']
    if mode not in MODES or approval not in ('ask', 'never'):
        raise ValueError('Invalid permission policy')
    if mode == 'danger-full-access' and not full_access_enabled():
        raise ValueError('部署配置未开启完全文件访问')
    with sessions._write_lock, sessions._connect() as conn:
        saved = conn.execute('SELECT * FROM agent_file_policies WHERE session_id=?', (session_id,)).fetchone()
        if saved is None:
            raise ValueError('会话已删除')
        if int(revision) != saved['revision']:
            raise ValueError('权限已变化，请刷新后重试')
        if (mode, approval) == (saved['mode'], saved['approval']):
            return current
        conn.execute('UPDATE agent_file_policies SET mode=?,approval=?,network_blocked=MAX(network_blocked,?),revision=revision+1 WHERE session_id=?',
            (mode, approval, int(mode == 'danger-full-access'), session_id))
        conn.execute('INSERT INTO agent_permission_events(session_id,turn_id,event,payload_json) VALUES(?,?,?,?)',
            (session_id, '', 'permission/preset', json.dumps({'preset': preset or 'custom',
                'mode': mode, 'approval': approval}, ensure_ascii=False)))
    event_bus.publish('agent.session.policy_changed', {'sessionId': session_id})
    return get(session_id)


def audit(session_id, turn_id, event, payload):
    with sessions._write_lock, sessions._connect() as conn:
        turn = conn.execute('SELECT session_id,status FROM agent_turns WHERE id=?', (turn_id,)).fetchone()
        if not turn or turn['session_id'] != session_id or turn['status'] not in ('submitted', 'running', 'waiting', 'settling'):
            raise ValueError('审批必须属于有效运行轮次')
        conn.execute('INSERT INTO agent_permission_events(session_id,turn_id,event,payload_json) VALUES(?,?,?,?)',
            (session_id, turn_id, event, json.dumps(payload, ensure_ascii=False)))


def tools_config(session_id: str, config=None):
    """Resolve file checks by durable session identity, including background jobs."""
    from dataclasses import replace
    from personai.tools.policy import load_tools_config
    policy = ensure(session_id)
    root = Path(policy['root'])
    if not root.is_dir() or root.resolve(strict=True) != root:
        raise ValueError('会话工作区不存在或路径已被重定向')
    base = config if config is not None else load_tools_config()
    return replace(base, workspace_root=root,
        allowed_paths=base.allowed_paths if base.workspace_root.resolve() == root else [], extra_roots=(),
        read_scope=policy['readScope'],
        danger_full_access=policy['mode'] == 'danger-full-access')


def block_network(session_id):
    """Persist before any once-only broad file access, surviving retries/restarts."""
    with sessions._write_lock, sessions._connect() as conn:
        row = conn.execute('UPDATE agent_file_policies SET network_blocked=1,revision=revision+1 WHERE session_id=? AND network_blocked=0', (session_id,))
    if row.rowcount:
        event_bus.publish('agent.session.policy_changed', {'sessionId': session_id})

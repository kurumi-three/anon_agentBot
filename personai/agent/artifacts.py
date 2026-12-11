"""File delivery receipts linked to real tools; checking is explicit and bounded.

Registration/listing touch only SQLite. File checks run in a worker, never in
snapshots or background polling. Hash matches establish identity, not quality.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import uuid
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from personai.agent import sessions as agent_sessions
from personai.common import event_bus
from personai.common.redaction import redact_text
from personai.tools.tool_config import PathSandboxError, load_raw_tools_config as load_tools_config

MAX_CHECK_BYTES = 2_000_000
MAX_OUTPUTS = 20
# Plain-text reading is limited to these suffixes and character caps.
PREVIEW_SUFFIXES = ('.html', '.htm', '.svg')
TEXT_SUFFIXES = (
    '.md', '.markdown', '.txt', '.json', '.csv', '.yaml', '.yml',
    '.py', '.ts', '.tsx', '.js', '.css',
) + PREVIEW_SUFFIXES
SAFE_OPEN_SUFFIXES = (
    '.md', '.markdown', '.txt', '.html', '.htm', '.svg', '.pdf',
    '.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp',
    '.csv', '.json', '.yaml', '.yml', '.xlsx', '.docx', '.pptx',
)
PREVIEW_CHARS = 8000
HTML_PREVIEW_CHARS = 60000


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def normalize_outputs(value, *, secrets=()) -> list[dict]:
    """Pure validation: no filesystem access, URLs, credentials or free text."""
    outputs = []
    if not isinstance(value, list):
        return outputs
    for raw in value[:MAX_OUTPUTS]:
        if not isinstance(raw, dict):
            continue
        root, path = raw.get('workspaceRoot'), raw.get('path')
        digest, size, mtime = raw.get('sha256'), raw.get('sizeBytes'), raw.get('mtimeNs')
        if not isinstance(root, str) or not isinstance(path, str):
            continue
        if not root or len(root) > 2048 or not Path(root).is_absolute() or root.startswith(('\\\\', '//')):
            continue
        parts = path.split('/')
        if (not path or len(path) > 1000 or '\\' in path or ':' in path
                or any(p in ('', '.', '..') for p in parts)
                or any(ord(c) < 32 for c in root + path)):
            continue
        if redact_text(root, secrets=secrets, limit=2048) != root or redact_text(path, secrets=secrets, limit=1000) != path:
            continue  # A redacted locator must never be used as a filesystem path.
        if not isinstance(digest, str) or not re.fullmatch('[a-f0-9]{64}', digest):
            continue
        if type(size) is not int or not 0 <= size <= MAX_CHECK_BYTES or type(mtime) is not int or not 0 <= mtime < 2**63:
            continue
        if any(x['path'] == path and x['workspaceRoot'] == root for x in outputs):
            continue
        desc = redact_text(raw.get('description'), secrets=secrets, limit=240).strip() if isinstance(raw.get('description'), str) else ''
        outputs.append({
            **dict(workspaceRoot=root, path=path, sha256=digest, sizeBytes=size, mtimeNs=mtime),
            **({'description': desc} if desc else {}),
        })
    return outputs


def _receipt_config(config=None):
    if config is not None:
        return config
    from personai.agent.tool_context import optional_current
    scope = optional_current()
    if scope is not None:
        from personai.agent.file_permissions import tools_config
        return tools_config(scope[0], load_tools_config())
    return load_tools_config()


def receipt_for_written_file(path, *, config=None):
    """Receipt for a file a local tool has just written, read back from disk.

    Returns None when the file lies outside the current tool workspace, is not a
    regular local file, exceeds MAX_CHECK_BYTES or changes while being read. A
    missing receipt never fails the tool; the file is simply not registered.
    """
    cfg = _receipt_config(config)
    try:
        root = cfg.workspace_root.resolve()
        relative = Path(path).resolve().relative_to(root).as_posix()
        absolute = root.joinpath(*relative.split('/'))
    except (OSError, ValueError, RuntimeError):
        return None
    if not relative or len(relative) > 1000 or any(p in ('', '.', '..') for p in relative.split('/')):
        return None
    flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
    try:
        with os.fdopen(os.open(absolute, flags), 'rb') as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_CHECK_BYTES:
                return None
            data = stream.read(MAX_CHECK_BYTES + 1)
            after = os.fstat(stream.fileno())
    except OSError:
        return None
    if len(data) != after.st_size or (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        return None
    return dict(workspaceRoot=str(root), path=relative, sha256=hashlib.sha256(data).hexdigest(),
                sizeBytes=len(data), mtimeNs=after.st_mtime_ns)


def receipts_for_written_files(paths, *, config=None, limit=MAX_OUTPUTS) -> list[dict]:
    """Receipts for the first `limit` distinct files, in write order; unreadable ones are skipped."""
    cfg = _receipt_config(config)
    receipts, seen = [], set()
    for path in list(paths)[:max(0, int(limit))]:
        receipt = receipt_for_written_file(path, config=cfg)
        if receipt and receipt['path'] not in seen:
            seen.add(receipt['path'])
            receipts.append(receipt)
    return receipts


def safe_local_path(root: Path, relative: str, config, *, resolve_fn=None) -> Path:
    """Reject remote roots, traversal, symlinks/reparse points and sensitive files.

    ``resolve_fn(path, config) -> Path`` does the final workspace resolution.
    Tool-turn callers pass ``resolve_in_workspace`` (session policy applies).
    The default is the host-side equivalent: outside a tool context
    ``file_sandbox.apply`` returns the config unchanged, so
    ``execution.resolve_path`` reduces to ``_locate_workspace_path`` (0031).
    """
    root = Path(os.path.abspath(root))
    if str(root).startswith(('\\\\', '//')):
        raise PathSandboxError('不核实网络路径')
    if os.name == 'nt':
        import ctypes
        if ctypes.windll.kernel32.GetDriveTypeW(root.anchor) != 3:
            raise PathSandboxError('只支持本地固定磁盘')
    parts = PurePosixPath(relative).parts
    if not parts or relative.startswith('/') or '\\' in relative or ':' in relative or '..' in parts:
        raise PathSandboxError('路径无效')
    from personai.security.paths import sensitive_path, excluded_path, unsafe_local_path
    if sensitive_path(root / relative) or unsafe_local_path(root / relative):
        raise PathSandboxError('禁止读取凭据或非本地文件')
    if excluded_path(root / relative):
        raise PathSandboxError('禁止读取依赖目录')
    # Check each ancestor before resolve(), so reparse targets are never followed.
    target = root.joinpath(*parts)
    for item in reversed([target, *target.parents]):
        try:
            info = item.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise PathSandboxError('不跟随符号链接或重解析点')
    if root.resolve() != config.workspace_root.resolve():
        raise PathSandboxError('工作区已变化，不能在新工作区核实旧路径')
    if resolve_fn is None:
        from personai.tools.tool_config import _locate_workspace_path
        resolved = _locate_workspace_path(str(target), config)[2]
    else:
        resolved = resolve_fn(str(target), config)
    if resolved != root.resolve().joinpath(*parts):
        raise PathSandboxError('文件路径已被重定向')
    return resolved


_SELECT_ARTIFACT_COLUMNS = """
    SELECT a.*,
           COALESCE(e.turn_id, '') AS turn_id,
           COALESCE(e.tool_name, '') AS tool_name
      FROM agent_artifacts a
      LEFT JOIN agent_tool_executions e ON e.id = a.execution_id
"""


def _item(row) -> dict:
    value = dict(row)
    value['verification'] = json.loads(value.pop('verification_json'))
    tool_name = str(value.get('tool_name') or '')
    value['presented'] = bool(
        value.get('presented')
        or tool_name in ('present', 'save_document')
        or value.get('description')
    )
    return value


def record_outputs(conn, execution: dict, outputs: list[dict]) -> list[dict]:
    """Same transaction as the terminal tool receipt; no partial evidence save."""
    if execution['status'] != 'completed' or execution['executed'] is not True:
        return []
    is_present = 1 if execution.get('tool_name') in ('present', 'save_document') else 0
    registered = []
    for output in outputs:
        desc = str(output.get('description') or '').strip()
        existing = conn.execute(
            '''SELECT a.id, a.description, a.presented, COALESCE(e.turn_id, '') AS prev_turn_id
                 FROM agent_artifacts a
                 LEFT JOIN agent_tool_executions e ON e.id = a.execution_id
                WHERE a.session_id=? AND a.workspace_root=? AND a.path=?''',
            (execution['session_id'], output['workspaceRoot'], output['path']),
        ).fetchone()
        if existing is not None:
            identity = existing['id']
            same_turn = str(existing['prev_turn_id'] or '') == str(execution.get('turn_id') or '')
            merged_desc = desc or (str(existing['description'] or '') if same_turn else '')
            merged_present = 1 if (is_present or (same_turn and existing['presented'])) else 0
            conn.execute(
                '''UPDATE agent_artifacts
                   SET execution_id=?, sha256=?, size_bytes=?, mtime_ns=?, created_at=?,
                       description=?, presented=?, verification_json='{}'
                   WHERE id=?''',
                (execution['id'], output['sha256'], output['sizeBytes'], output['mtimeNs'],
                 execution['completed_at'], merged_desc, merged_present, identity),
            )
        else:
            identity = 'artifact-' + uuid.uuid5(uuid.NAMESPACE_URL, execution['id'] + ':' + output['path']).hex
            conn.execute('''INSERT OR IGNORE INTO agent_artifacts
                (id, session_id, execution_id, workspace_root, path, sha256, size_bytes, mtime_ns, created_at, description, presented)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                (identity, execution['session_id'], execution['id'], output['workspaceRoot'], output['path'],
                 output['sha256'], output['sizeBytes'], output['mtimeNs'], execution['completed_at'], desc, is_present))
        registered.append(_item(conn.execute(f'{_SELECT_ARTIFACT_COLUMNS} WHERE a.id=?', (identity,)).fetchone()))
    return registered


@agent_sessions.read_snapshot()
def page(session_id: str, *, before: int = 0, limit: int = 50) -> dict:
    size = max(1, min(int(limit), 100))
    with agent_sessions._connect() as conn:
        total = conn.execute('SELECT COUNT(*) FROM agent_artifacts WHERE session_id=?', (session_id,)).fetchone()[0]
        rows = conn.execute(f'''{_SELECT_ARTIFACT_COLUMNS} WHERE a.session_id=?
            AND (? <= 0 OR a.sequence < ?) ORDER BY a.sequence DESC LIMIT ?''',
            (session_id, before, before, size + 1)).fetchall()
    items = [_item(row) for row in reversed(rows[:size])]
    return dict(sessionId=session_id, items=items, total=total, hasMore=len(rows) > size,
                nextBefore=items[0]['sequence'] if items else 0)


def get(session_id: str, artifact_id: str):
    with agent_sessions._connect() as conn:
        row = conn.execute(f'{_SELECT_ARTIFACT_COLUMNS} WHERE a.session_id=? AND a.id=?', (session_id, artifact_id)).fetchone()
    return _item(row) if row else None


def _check(item: dict, config, *, keep_data: bool = False) -> dict:
    """Bounded identity check. With keep_data, a matching file's bytes ride along under 'data'."""
    try:
        if not config.enabled:
            raise PathSandboxError('文件工具已关闭')
        path = safe_local_path(Path(item['workspace_root']), item['path'], config)
        info = path.stat()
        if not stat.S_ISREG(info.st_mode):
            return dict(status='unavailable', message='不是普通文件，未读取')
        if info.st_size > min(MAX_CHECK_BYTES, config.max_file_bytes):
            return dict(status='too_large', message='超过核实大小上限，未读取')
        flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
        with os.fdopen(os.open(path, flags), 'rb') as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_size > min(MAX_CHECK_BYTES, config.max_file_bytes):
                return dict(status='unavailable', message='打开时文件类型或大小发生变化')
            data = stream.read(min(MAX_CHECK_BYTES, config.max_file_bytes) + 1)
            after = os.fstat(stream.fileno())
        final_path = safe_local_path(Path(item['workspace_root']), item['path'], config)
        final = final_path.stat()
        signature = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns)
        if signature(info) != signature(before) or signature(before) != signature(after) or signature(after) != signature(final) or len(data) != after.st_size:
            return dict(status='unstable', message='核实期间文件变化，请稍后重试')
        digest = hashlib.sha256(data).hexdigest()
        same = digest == item['sha256'] and len(data) == item['size_bytes']
        result = dict(status='matches' if same else 'changed', sha256=digest, sizeBytes=len(data),
                      message='与工具交付时内容一致，不代表验收通过' if same else '文件已变化，不再是交付时的内容')
        if keep_data and same:
            result['data'] = data
        return result
    except FileNotFoundError:
        return dict(status='missing', message='文件不存在或已移动')
    except PathSandboxError as exc:
        return dict(status='restricted', message=str(exc))
    except (OSError, ValueError):
        return dict(status='unavailable', message='无法安全读取文件，请检查路径与权限')


def _persist(session_id: str, artifact_id: str, item: dict, checked: dict) -> bool:
    with agent_sessions._write_lock, agent_sessions._connect() as conn:
        cursor = conn.execute('UPDATE agent_artifacts SET verification_json=? WHERE id=? AND session_id=?',
                              (json.dumps(checked, ensure_ascii=False), artifact_id, session_id))
        if not cursor.rowcount:
            return False
    item['verification'] = checked
    event_bus.publish('agent.artifact.updated', dict(sessionId=session_id, artifact=item), source='artifacts')
    return True


def _check_for_session(session_id, item, config=None, *, keep_data=False):
    try:
        from personai.agent.file_permissions import tools_config
        cfg = config if config is not None else tools_config(session_id, load_tools_config())
        return _check(item, cfg, keep_data=keep_data)
    except (ValueError, OSError) as exc:
        return dict(status='restricted', message=str(exc))


def verify(session_id: str, artifact_id: str, *, config=None) -> dict:
    item = get(session_id, artifact_id)
    if item is None:
        return dict(ok=False, reason='artifact_not_found')
    checked = {**_check_for_session(session_id, item, config), 'checkedAt': _now()}
    if not _persist(session_id, artifact_id, item, checked):
        return dict(ok=False, reason='artifact_not_found')
    return dict(ok=True, artifact=item)


def read_text(session_id: str, artifact_id: str, *, config=None, limit: int | None = None) -> dict:
    """Bounded plain-text read for people and the reviewer.

    Text is returned only when the current file still matches its receipt; the
    identity check is saved like an explicit verification. Other statuses come
    back as the failure reason with no content, so nobody judges a changed file
    as the delivered one. Never renders, executes or follows anything.
    """
    item = get(session_id, artifact_id)
    if item is None:
        return dict(ok=False, reason='artifact_not_found')
    lower_path = item['path'].lower()
    if not lower_path.endswith(TEXT_SUFFIXES):
        return dict(ok=False, reason='not_text', artifact=item)
    checked = _check_for_session(session_id, item, config, keep_data=True)
    data = checked.pop('data', None)
    checked['checkedAt'] = _now()
    if not _persist(session_id, artifact_id, item, checked):
        return dict(ok=False, reason='artifact_not_found')
    if data is None:
        return dict(ok=False, reason=checked['status'], artifact=item)
    try:
        text, decode_errors = data.decode('utf-8-sig'), False
    except UnicodeDecodeError:
        text, decode_errors = data.decode('utf-8-sig', errors='replace'), True
    cap = HTML_PREVIEW_CHARS if lower_path.endswith(PREVIEW_SUFFIXES) else PREVIEW_CHARS
    size = cap if limit is None else max(1, min(int(limit), cap))
    return dict(ok=True, artifact=item, text=text[:size], truncated=len(text) > size,
                totalChars=len(text), decodeErrors=decode_errors)


def open_local(session_id: str, artifact_id: str, *, mode: str = 'reveal', config=None) -> dict:
    """Reveal a delivered file in Explorer, or open safe document/media files with default app."""
    if mode not in ('reveal', 'open'):
        return dict(ok=False, reason='invalid_mode')
    item = get(session_id, artifact_id)
    if item is None:
        return dict(ok=False, reason='artifact_not_found')
    if mode == 'open' and not item['path'].lower().endswith(SAFE_OPEN_SUFFIXES):
        return dict(ok=False, reason='unsafe_extension', artifact=item)
    try:
        from personai.agent.file_permissions import tools_config
        from personai.platform_adapter import desktop as desktop_adapter
        cfg = config if config is not None else tools_config(session_id, load_tools_config())
        if not cfg.enabled:
            return dict(ok=False, reason='restricted', artifact=item)
        resolved = safe_local_path(Path(item['workspace_root']), item['path'], cfg)
        info = resolved.stat()
        if not stat.S_ISREG(info.st_mode):
            return dict(ok=False, reason='unavailable', artifact=item)
        if mode == 'reveal':
            desktop_adapter.reveal_in_file_manager(resolved)
        else:
            desktop_adapter.open_with_default_app(resolved)
        return dict(ok=True, artifact=item)
    except FileNotFoundError:
        return dict(ok=False, reason='missing', artifact=item)
    except PathSandboxError:
        return dict(ok=False, reason='restricted', artifact=item)
    except OSError:
        return dict(ok=False, reason='unavailable', artifact=item)

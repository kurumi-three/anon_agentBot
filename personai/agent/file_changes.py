"""First and last bytes of built-in edits, owned by the turn in the session DB."""
from __future__ import annotations

import difflib
from pathlib import Path

from personai.agent import file_permissions, sessions
from personai.agent.artifacts import safe_local_path
from personai.agent.file_change_store import TERMINAL, matches
from personai.common.redaction import redact_text
from personai.platform_adapter import files as fsio

_PREVIEW_CHARS = 64000


def turn_counts(session_id, turns):
    ids = [t['id'] for t in turns if t['status'] in TERMINAL]
    if not ids:
        return {}
    placeholders = ','.join('?' for _ in ids)
    with sessions._connect() as conn:
        return dict(conn.execute(f"""SELECT f.turn_id, count(*) FROM agent_file_changes f
            JOIN agent_turns t ON t.id=f.turn_id WHERE t.session_id=? AND f.turn_id IN ({placeholders})
            GROUP BY f.turn_id""", (session_id, *ids)).fetchall())


def _diff(row):
    original = row['original']
    latest = row['pending'] if row['pending'] is not None else row['written']
    before = (original or b'').decode('utf-8-sig').splitlines(keepends=True)
    after = latest.decode('utf-8-sig').splitlines(keepends=True)
    lines = difflib.unified_diff(before, after,
                                 fromfile='/dev/null' if original is None else 'a/' + row['path'],
                                 tofile='b/' + row['path'])
    parts = []
    length = 0
    for line in lines:
        text = line.removesuffix('\n').removesuffix('\r')
        if not line.endswith(('\r', '\n')):
            text += '\n\\ No newline at end of file'
        if length + len(text) + 1 > _PREVIEW_CHARS:
            parts.append(text[:max(0, _PREVIEW_CHARS - length)])
            parts.append('… 差异预览已截断')
            break
        parts.append(text)
        length += len(text) + 1
    if not parts:
        if original is None:
            return '新建空文件' if not latest else '新建文件（含编码标记）'
        return '文件字节未变化' if original == latest else '文件编码或换行已变化'
    return redact_text('\n'.join(parts), limit=None, preserve_lines=True)


def review(session_id, turn_id, file_id=0):
    with sessions.read_snapshot(), sessions._connect() as conn:
        turn = conn.execute('SELECT status FROM agent_turns WHERE id=? AND session_id=?',
                            (turn_id, session_id)).fetchone()
        if not turn:
            return dict(ok=False, error='找不到本轮记录')
        if file_id:
            row = conn.execute('SELECT * FROM agent_file_changes WHERE turn_id=? AND id=?',
                               (turn_id, file_id)).fetchone()
            return dict(ok=True, diff=_diff(row)) if row else dict(ok=False, error='找不到文件检查点')
        rows = conn.execute("""SELECT f.id,path,state,original IS NULL AS created,
            pending IS NOT NULL AS uncertain,mixed,s.status AS syntaxStatus,s.line AS syntaxLine,
            s.message AS syntaxMessage FROM agent_file_changes f LEFT JOIN agent_file_syntax s
            ON s.change_id=f.id AND f.state='applied' AND f.pending IS NULL
            WHERE f.turn_id=? ORDER BY path""", (turn_id,)).fetchall()
        return dict(ok=True, files=[dict(r) for r in rows], settled=turn['status'] in TERMINAL)


def syntax_report(session_id, turn_id):
    """Report only failures whose checkpoint still matches this workspace file."""
    with sessions.read_snapshot(), sessions._connect() as conn:
        rows = conn.execute("""SELECT f.root,f.path,f.written,s.line,s.message
            FROM agent_file_changes f JOIN agent_file_syntax s ON s.change_id=f.id
            JOIN agent_turns t ON t.id=f.turn_id WHERE t.session_id=? AND t.id=?
            AND f.state='applied' AND f.pending IS NULL AND s.status='error' ORDER BY f.path""",
            (session_id, turn_id))
        cfg = None
        errors = []
        for row in rows:
            try:
                if cfg is None:
                    cfg = file_permissions.tools_config(session_id)
                path = safe_local_path(Path(row['root']), row['path'], cfg)
                if not matches(path, row['written']):
                    continue
            except (OSError, ValueError):
                continue
            if len(errors) == 6:
                errors.append('更多文件见本轮文件改动。')
                break
            location = f" · 第 {row['line']} 行" if row['line'] else ''
            name = redact_text(row['path'], limit=220)
            errors.append(f"{name}{location} · {row['message'] or '语法错误'}")
    return 'Python 语法检查未通过。\n' + '\n'.join(errors) if errors else ''


def _undo_target(row, cfg):
    path = safe_local_path(Path(row['root']), row['path'], cfg)
    if row['pending'] is not None or row['mixed']:
        raise ValueError('写入状态不确定，或两次编辑之间有外部修改')
    if row['state'] == 'restoring' and matches(path, row['original']):
        return path, True
    if not matches(path, row['written']):
        raise ValueError('文件已在本轮写入后变化')
    return path, False


def undo(session_id, turn_id):
    turn = sessions.get_turn(turn_id)
    if not turn or turn['session_id'] != session_id or turn['status'] not in TERMINAL:
        return dict(ok=False, error='只能撤销当前会话中已结束的轮次')
    try:
        cfg = file_permissions.tools_config(session_id)
        with sessions._write_lock, sessions._connect() as conn:
            rows = conn.execute('SELECT id,path,state FROM agent_file_changes WHERE turn_id=? ORDER BY id',
                                (turn_id,)).fetchall()
            if not rows:
                return dict(ok=False, error='本轮没有工作区文件检查点')
            pending = [r for r in rows if r['state'] != 'undone']
            # Check the entire set before the first mutation. Fetch one blob pair at a time.
            def load(row):
                return conn.execute('SELECT * FROM agent_file_changes WHERE id=?', (row['id'],)).fetchone()
            conflicts = []
            for item in pending:
                try:
                    _undo_target(load(item), cfg)
                except (OSError, ValueError) as exc:
                    conflicts.append(f"{item['path']} · {exc}")
            if conflicts:
                return dict(ok=False, error='撤销前发现冲突', conflicts=conflicts)
            for item in pending:
                row = load(item)
                try:
                    path, recovered = _undo_target(row, cfg)
                    if not recovered:
                        conn.execute("UPDATE agent_file_changes SET state='restoring' WHERE id=?", (row['id'],))
                        conn.commit()
                        path, recovered = _undo_target(row, cfg)
                        if not recovered:
                            if row['original'] is None:
                                fsio.remove_file(path)
                            else:
                                fsio.replace_atomically(path, row['original'])
                    conn.execute("UPDATE agent_file_changes SET state='undone' WHERE id=?", (row['id'],))
                    conn.commit()
                except (ValueError, OSError) as exc:
                    return dict(ok=False, error=f"撤销在 {item['path']} 处停止，可核对后重试：{exc}")
        return dict(ok=True)
    except (ValueError, OSError) as exc:
        return dict(ok=False, error=str(exc))

"""Capture exact file bytes before publishing an in-workspace tool write."""
from contextlib import contextmanager
import os

from personai.platform_adapter import files as fsio


TERMINAL = {'completed', 'cancelled', 'failed', 'interrupted'}


def matches(path, expected):
    if fsio.link_in_path(path) is not None:
        return False
    try:
        info = fsio.info(path)
    except FileNotFoundError:
        return expected is None
    return (expected is not None and info.regular and info.size == len(expected)
            and fsio.read_bytes(path) == expected)


@contextmanager
def capture(conn, session_id, turn_id, path, root, original, written, *, syntax=None):
    root = root.resolve()
    if not path.is_relative_to(root):
        # Scratch and explicitly authorized external paths keep their existing write semantics.
        yield
        return
    relative = path.relative_to(root).as_posix()
    key = os.path.normcase(str(path))
    turn = conn.execute('SELECT status FROM agent_turns WHERE id=? AND session_id=?',
                        (turn_id, session_id)).fetchone()
    if not turn or turn['status'] in TERMINAL:
        raise ValueError('本轮已结束')
    if not matches(path, original):
        raise ValueError('文件在准备写入期间已变化，请重新读取')
    row = conn.execute('SELECT * FROM agent_file_changes WHERE turn_id=? AND path_key=?',
                       (turn_id, key)).fetchone()
    if row and (row['pending'] is not None or row['state'] != 'applied'):
        raise ValueError('该文件上一次操作的结果尚未确认')
    if row:
        identity = row['id']
        conn.execute('UPDATE agent_file_changes SET pending=? WHERE id=?', (written, identity))
    else:
        identity = conn.execute(
            'INSERT INTO agent_file_changes(turn_id,root,path,path_key,original,pending) VALUES(?,?,?,?,?,?)',
            (turn_id, str(root), relative, key, original, written)).lastrowid
    conn.commit()  # Make the original durable before changing the workspace.
    try:
        yield
    except Exception:
        if matches(path, original):
            if row:
                conn.execute('UPDATE agent_file_changes SET pending=NULL WHERE id=?', (identity,))
            else:
                conn.execute('DELETE FROM agent_file_changes WHERE id=?', (identity,))
            conn.commit()
        raise
    mixed = bool(row and row['written'] != original)
    conn.execute('UPDATE agent_file_changes SET written=pending,pending=NULL,mixed=MAX(mixed,?) WHERE id=?',
                 (mixed, identity))
    if syntax is not None:
        conn.execute("""INSERT INTO agent_file_syntax(change_id,status,line,message) VALUES(?,?,?,?)
            ON CONFLICT(change_id) DO UPDATE SET status=excluded.status,line=excluded.line,message=excluded.message""",
                     (identity, syntax.status, syntax.line, syntax.message))

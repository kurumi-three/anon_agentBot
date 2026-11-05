"""Bounded, retryable owner-only episode extraction. No UI or startup inference.

Episodes are the durable backlog. Receipts are saved atomically with candidates
in facts.py; SQLite leases prevent concurrent workers and record diagnostics.
"""
from pathlib import Path
import threading
import time
import uuid

from personai.config import get_personai_dir
from personai.common.log import get_logger
from personai.memory import store

_log = get_logger('memory.consolidation')
_gate = threading.Lock()
_SCHEMA = """CREATE TABLE IF NOT EXISTS fact_consolidation (
    turn_id TEXT NOT NULL, revision INTEGER NOT NULL, state TEXT NOT NULL,
    token TEXT NOT NULL DEFAULT '', next_attempt REAL NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0, error_kind TEXT NOT NULL DEFAULT '',
    PRIMARY KEY(turn_id,revision))"""


def episode(turn_id, *, root):
    with store.connection(root=root) as conn:
        if conn is None:
            return None
        row = conn.execute('SELECT * FROM episodes WHERE turn_id=?', (turn_id,)).fetchone()
        return dict(row) if row else None


def _eligible(row):
    from personai.agent import sessions
    from personai.agent.conversation_learning import _eligible as owner_eligible
    from personai.agent.session_identity import SessionIdentity
    if not sessions.completed_turn_exists(row['session_id'], row['turn_id'], root=get_personai_dir().resolve()):
        return None
    session = sessions.get_session(row['session_id'])
    profile = (sessions.get_harness_spec(row['session_id']) or {}).get('conversation')
    if not owner_eligible(session, profile):
        return None
    identity = SessionIdentity.from_session(session, profile)
    if (identity.channel, identity.memory_scope) != (row['channel'], row['scope']):
        return None
    if not sessions.completed_turn_exists(row['session_id'], row['turn_id'], root=get_personai_dir().resolve()):
        return None
    return identity


def _pending(root):
    with store.connection(write=True, root=root) as conn:
        conn.execute(_SCHEMA)
        return [dict(row) for row in conn.execute("""SELECT e.* FROM episodes e
            LEFT JOIN fact_consolidation f ON f.turn_id=e.turn_id AND f.revision=e.revision
            WHERE f.turn_id IS NULL OR (f.state IN ('retry','running') AND f.next_attempt<=?)
            ORDER BY e.id LIMIT 64""", (time.time(),))]


def _claim(row, root):
    token = uuid.uuid4().hex
    with store.connection(write=True, root=root) as conn:
        current = conn.execute('SELECT revision FROM episodes WHERE turn_id=?', (row['turn_id'],)).fetchone()
        if not current or current[0] != row['revision']:
            return ''
        changed = conn.execute("""INSERT INTO fact_consolidation
            (turn_id,revision,state,token,next_attempt,attempts) VALUES(?,?,'running',?,?,1)
            ON CONFLICT(turn_id,revision) DO UPDATE SET state='running', token=excluded.token,
            next_attempt=excluded.next_attempt, attempts=fact_consolidation.attempts+1
            WHERE fact_consolidation.state IN ('retry','running') AND fact_consolidation.next_attempt<=?""",
            (row['turn_id'],row['revision'],token,time.time()+300,time.time())).rowcount
        return token if changed else ''


def _finish(row, token, root, state, error=''):
    if get_personai_dir().resolve() != root or not store.db_path(root).exists():
        return
    with store.connection(write=True, root=root) as conn:
        conn.execute("""UPDATE fact_consolidation SET state=?,error_kind=?,next_attempt=?
            WHERE turn_id=? AND revision=? AND token=?""",
            (state,error,time.time()+300 if state=='retry' else 0,row['turn_id'],row['revision'],token))


def run_pending(*, root=None, limit=3, should_stop=lambda: False):
    from personai.memory import facts
    root = Path(root or get_personai_dir()).resolve()
    if not store.db_path(root).exists() or not _gate.acquire(blocking=False):
        return {'processed': 0, 'retried': 0, 'skipped': 0}
    result = {'processed': 0, 'retried': 0, 'skipped': 0}
    try:
        def stopped():
            return should_stop() or get_personai_dir().resolve() != root or not facts.is_auto_memory_enabled()
        if stopped():
            return result
        for row in _pending(root):
            if stopped() or result['processed'] + result['retried'] >= max(1, min(8, limit)):
                break
            identity = _eligible(row)
            token = _claim(row, root)
            if not token:
                continue
            if identity is None:
                _finish(row,token,root,'skipped')
                result['skipped'] += 1
                continue
            def revoked():
                if stopped() or _eligible(row) is None:
                    return True
                current = episode(row['turn_id'], root=root)
                return current is None or any(current[k] != row[k] for k in ('revision','channel','scope','user_text','assistant_text'))
            try:
                if revoked():
                    _finish(row,token,root,'retry','SourceChanged')
                    continue
                source = {'key': row['turn_id'] + ':' + str(row['revision']),
                          'turnId': row['turn_id'], 'sessionId': row['session_id'], 'revision': row['revision']}
                facts.extract_from_conversation(row['user_text'], row['assistant_text'],
                    workspace_id=identity.fact_scope, should_stop=revoked, pending=True,
                    source=source, observed_at=row['created_at'], raise_on_error=True)
                if revoked():
                    _finish(row,token,root,'retry','SourceChanged')
                    continue
                _finish(row,token,root,'completed')
                result['processed'] += 1
            except Exception as exc:
                if get_personai_dir().resolve() == root and store.db_path(root).exists():
                    _finish(row,token,root,'retry',type(exc).__name__)
                result['retried'] += 1
                _log.info('情节事实归纳等待重试（%s）', type(exc).__name__)
                break  # Avoid repeatedly charging a broken provider in one batch.
        return result
    finally:
        _gate.release()


def status(*, root=None):
    with store.connection(root=root) as conn:
        if conn is None or not conn.execute("SELECT 1 FROM sqlite_master WHERE name='fact_consolidation'").fetchone():
            return {}
        return {row['state']: row['n'] for row in conn.execute(
            'SELECT f.state,COUNT(*) AS n FROM fact_consolidation f JOIN episodes e ON e.turn_id=f.turn_id AND e.revision=f.revision GROUP BY f.state')}

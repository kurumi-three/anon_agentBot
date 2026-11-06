"""Local episodic memory, lexical index and optional vectors. No model/UI imports."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import math
import sqlite3
import struct

from personai.config import get_personai_dir
from personai.learning.study_index import tokenize

_SCHEMA = '''
CREATE TABLE IF NOT EXISTS episodes (
    id INTEGER PRIMARY KEY, turn_id TEXT NOT NULL UNIQUE, session_id TEXT NOT NULL,
    channel TEXT NOT NULL, scope TEXT NOT NULL, created_at TEXT NOT NULL,
    user_text TEXT NOT NULL, assistant_text TEXT NOT NULL,
    vector_key TEXT NOT NULL DEFAULT '', vector BLOB, dimensions INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS conversation_summaries (
    session_id TEXT PRIMARY KEY, through_id INTEGER NOT NULL, content TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS episodes_scope ON episodes(channel, scope, id);
CREATE INDEX IF NOT EXISTS episodes_session ON episodes(session_id);
CREATE VIRTUAL TABLE IF NOT EXISTS episodes_fts USING fts5(user_terms, assistant_terms);
CREATE TABLE IF NOT EXISTS forgotten_turns (turn_id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS forgotten_sessions (session_id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS memory_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS episodes_vectors ON episodes(channel,scope,vector_key,dimensions,id);
INSERT OR IGNORE INTO memory_meta VALUES('vector_epoch', lower(hex(randomblob(16))));
CREATE TRIGGER IF NOT EXISTS episodes_vector_update AFTER UPDATE OF vector,vector_key,dimensions,channel,scope ON episodes
WHEN OLD.vector IS NOT NULL BEGIN
    INSERT OR REPLACE INTO memory_meta VALUES('vector_epoch', lower(hex(randomblob(16))));
END;
CREATE TRIGGER IF NOT EXISTS episodes_vector_delete AFTER DELETE ON episodes BEGIN
    INSERT OR REPLACE INTO memory_meta VALUES('vector_epoch', lower(hex(randomblob(16))));
END;
'''


def db_path(root: Path | None = None) -> Path:
    return (root or get_personai_dir()).resolve() / 'memory' / 'episodes.db'


@contextmanager
def connection(*, write=False, root: Path | None = None):
    path = db_path(root)
    if not write and not path.exists():
        yield None
        return
    if write:
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path.as_uri() + ('?mode=rwc' if write else '?mode=rw'), uri=True, timeout=1.0)
    conn.row_factory = sqlite3.Row
    try:
        if write:
            conn.execute('PRAGMA journal_mode=WAL')
            conn.executescript(_SCHEMA)
            conn.execute('BEGIN IMMEDIATE')
            if 'revision' not in {row[1] for row in conn.execute('PRAGMA table_info(episodes)')}:
                conn.execute('ALTER TABLE episodes ADD COLUMN revision INTEGER NOT NULL DEFAULT 1')
        else:
            conn.execute('PRAGMA query_only=ON')
            conn.execute('BEGIN')
        yield conn
        if write:
            conn.commit()
    finally:
        conn.close()


def insert(*, session_id: str, turn_id: str, channel: str, scope: str,
           created_at: str, user_text: str, assistant_text: str, root=None) -> bool:
    with connection(write=True, root=root) as conn:
        cutoff = conn.execute("SELECT value FROM memory_meta WHERE key='cleared_at'").fetchone()
        if cutoff and created_at <= cutoff[0]:
            return False
        if conn.execute('SELECT 1 FROM forgotten_turns WHERE turn_id=?', (turn_id,)).fetchone():
            return False
        if conn.execute('SELECT 1 FROM forgotten_sessions WHERE session_id=?', (session_id,)).fetchone():
            return False
        cursor = conn.execute('''INSERT OR IGNORE INTO episodes
            (session_id,turn_id,channel,scope,created_at,user_text,assistant_text)
            VALUES(?,?,?,?,?,?,?)''', (session_id, turn_id, channel, scope, created_at, user_text, assistant_text))
        if not cursor.rowcount:
            return False
        conn.execute('INSERT INTO episodes_fts(rowid,user_terms,assistant_terms) VALUES(?,?,?)',
                     (cursor.lastrowid, ' '.join(tokenize(user_text)), ' '.join(tokenize(assistant_text))))
        return True


def query_terms(query: str) -> list[str]:
    noise = {'之前', '记得', '以前', '上次', '我们', '说过', '记忆', '帮忙', '一下', '我说', '那次'}
    return [term for term in tokenize(query[:2000], for_query=True) if len(term) >= 2 and term not in noise][:32]


def search(query: str, *, channel: str, scope: str, exclude_turns=(), limit=24, root=None) -> list[dict]:
    terms = query_terms(query)
    if not terms:
        return []
    expression = ' OR '.join('"' + term.replace('"', '""') + '"' for term in terms)
    excluded = tuple(exclude_turns)[:500]
    exclusion = (' AND e.turn_id NOT IN (' + ','.join('?' for _ in excluded) + ')') if excluded else ''
    with connection(root=root) as conn:
        if conn is None:
            return []
        rows = conn.execute('''SELECT e.*, bm25(episodes_fts, 2.0, 1.0) AS rank
            FROM episodes_fts JOIN episodes e ON e.id=episodes_fts.rowid
            WHERE episodes_fts MATCH ? AND e.channel=? AND e.scope=?''' + exclusion +
            ' ORDER BY rank, e.id DESC LIMIT ?', (expression, channel, scope, *excluded, min(60, max(1, limit))))
        return [dict(row) for row in rows]


def list_entries(query: str = '', *, before: int = 0, limit: int = 100, root=None) -> list[dict]:
    with connection(root=root) as conn:
        if conn is None:
            return []
        clauses, values = [], []
        if before:
            clauses.append('id < ?')
            values.append(before)
        if query.strip():
            clauses.append('(instr(lower(user_text), ?) > 0 OR instr(lower(assistant_text), ?) > 0)')
            values.extend([query.strip().lower()] * 2)
        where = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
        rows = conn.execute('SELECT id,turn_id,session_id,channel,scope,created_at,user_text,assistant_text FROM episodes' +
                            where + ' ORDER BY id DESC LIMIT ?', (*values, min(500, max(1, limit))))
        return [dict(row) for row in rows]


def count(*, root=None) -> int:
    with connection(root=root) as conn:
        return int(conn.execute('SELECT COUNT(*) FROM episodes').fetchone()[0]) if conn else 0


def forget(turn_id: str, *, root=None) -> bool:
    with connection(write=True, root=root) as conn:
        _invalidate_summaries(conn)
        conn.execute('INSERT OR IGNORE INTO forgotten_turns VALUES(?)', (turn_id,))
        conn.execute('DELETE FROM episodes_fts WHERE rowid IN (SELECT id FROM episodes WHERE turn_id=?)', (turn_id,))
        return bool(conn.execute('DELETE FROM episodes WHERE turn_id=?', (turn_id,)).rowcount)


def forget_session(session_id: str, *, root=None) -> None:
    # A tombstone blocks a completed callback/import racing with archive deletion.
    with connection(write=True, root=root) as conn:
        _invalidate_summaries(conn)
        conn.execute('INSERT OR IGNORE INTO forgotten_sessions VALUES(?)', (session_id,))
        conn.execute('DELETE FROM episodes_fts WHERE rowid IN (SELECT id FROM episodes WHERE session_id=?)', (session_id,))
        conn.execute('DELETE FROM episodes WHERE session_id=?', (session_id,))


def clear(*, root=None) -> None:
    with connection(write=True, root=root) as conn:
        _invalidate_summaries(conn)
        conn.execute('INSERT OR IGNORE INTO forgotten_turns SELECT turn_id FROM episodes')
        conn.execute('DELETE FROM episodes_fts')
        conn.execute('DELETE FROM episodes')
        stamp = datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')
        conn.execute("INSERT OR REPLACE INTO memory_meta VALUES('cleared_at', ?)", (stamp,))


def normalized_vector(raw) -> list[float]:
    if not isinstance(raw, list) or not 1 <= len(raw) <= 4096:
        raise ValueError('Invalid embedding dimensions')
    vector = [float(n) for n in raw]
    if not all(math.isfinite(n) for n in vector):
        raise ValueError('Nonfinite embedding')
    norm = math.sqrt(sum(n*n for n in vector))
    if not math.isfinite(norm) or norm <= 0:
        raise ValueError('Empty embedding')
    return [n/norm for n in vector]


def save_vector(turn_id: str, key: str, vector: list[float], *, root=None, revision=None) -> bool:
    vector = normalized_vector(vector)
    with connection(write=True, root=root) as conn:
        # UPDATE only: a delayed embedding response never resurrects deleted text.
        return bool(conn.execute('UPDATE episodes SET vector_key=?,vector=?,dimensions=? WHERE turn_id=?'
                     + (' AND revision=?' if revision is not None else ''),
                     (key, struct.pack('<' + 'f' * len(vector), *vector), len(vector), turn_id,
                      *((revision,) if revision is not None else ()))).rowcount)


def unembedded(key: str, *, limit=16, root=None) -> list[dict]:
    with connection(root=root) as conn:
        if conn is None:
            return []
        revision = 'revision' if 'revision' in {r[1] for r in conn.execute('PRAGMA table_info(episodes)')} else '1 AS revision'
        return [dict(row) for row in conn.execute('SELECT turn_id,session_id,user_text,assistant_text,' + revision + ''' FROM episodes
            WHERE vector_key != ? OR vector IS NULL ORDER BY id DESC LIMIT ?''', (key, limit))]


def has_vectors(key: str, *, channel: str, scope: str, root=None) -> bool:
    with connection(root=root) as conn:
        return bool(conn and conn.execute('''SELECT 1 FROM episodes WHERE vector_key=?
            AND channel=? AND scope=? AND vector IS NOT NULL LIMIT 1''', (key, channel, scope)).fetchone())


def semantic_search(vector, key: str, *, channel: str, scope: str, exclude_turns=(), root=None) -> list[dict]:
    from . import vector_index, embeddings
    query = normalized_vector(vector)
    settings = embeddings.load_settings(root=root)
    with connection(root=root) as conn:
        if conn is None:
            return []
        return vector_index.search(conn, db_path(root), query, key, channel=channel, scope=scope,
            exclude_turns=exclude_turns, backend=settings['vectorBackend'], threshold=settings['similarityThreshold'])


def statistics(key: str = '', *, root=None) -> dict:
    with connection(root=root) as conn:
        if conn is None:
            return {'episodes': 0, 'embedded': 0, 'pending': 0, 'summaries': 0}
        total, embedded = conn.execute("SELECT COUNT(*),COALESCE(SUM(vector_key=? AND vector IS NOT NULL),0) FROM episodes", (key,)).fetchone()
        has_summaries = conn.execute("SELECT 1 FROM sqlite_master WHERE name='conversation_summaries'").fetchone()
        summaries = conn.execute('SELECT COUNT(*) FROM conversation_summaries').fetchone()[0] if has_summaries else 0
        return {'episodes': total, 'embedded': embedded if key else 0,
                'pending': total - embedded if key else total, 'summaries': summaries}


def _invalidate_summaries(conn):
    conn.execute('DELETE FROM conversation_summaries')
    conn.execute("INSERT INTO memory_meta VALUES('revision','1') ON CONFLICT(key) DO UPDATE SET value=CAST(value AS INTEGER)+1")


def correct(turn_id: str, user_text: str, assistant_text: str, *, expected_user: str, expected_assistant: str) -> bool:
    """Explicit user correction; optimistic comparison prevents overwriting newer edits."""
    from personai.agent.tool_evidence import redact_text
    user_text, assistant_text = redact_text(user_text, limit=4000), redact_text(assistant_text, limit=6000)
    if not user_text.strip() or not assistant_text.strip():
        raise ValueError('用户内容和回复内容都不能为空')
    with connection(write=True) as conn:
        row = conn.execute('SELECT * FROM episodes WHERE turn_id=?', (turn_id,)).fetchone()
        if not row or row['user_text'] != expected_user or row['assistant_text'] != expected_assistant:
            return False
        conn.execute('''UPDATE episodes SET user_text=?,assistant_text=?,revision=revision+1,
            vector_key='',vector=NULL,dimensions=0 WHERE turn_id=?''', (user_text, assistant_text, turn_id))
        conn.execute('DELETE FROM episodes_fts WHERE rowid=?', (row['id'],))
        conn.execute('INSERT INTO episodes_fts(rowid,user_terms,assistant_terms) VALUES(?,?,?)',
                     (row['id'], ' '.join(tokenize(user_text)), ' '.join(tokenize(assistant_text))))
        _invalidate_summaries(conn)
    return True


def summary_state(session_id: str, exclude_turns=(), *, root=None) -> tuple[dict, list[dict], str]:
    excluded = tuple(exclude_turns)
    with connection(root=root) as conn:
        if conn is None:
            return {}, [], '0'
        # Older stores gain summary tables on their next write.
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='conversation_summaries'").fetchone():
            return {}, [], '0'
        row = conn.execute('SELECT * FROM conversation_summaries WHERE session_id=?', (session_id,)).fetchone()
        summary = dict(row) if row else {}
        revision = conn.execute("SELECT value FROM memory_meta WHERE key='revision'").fetchone()
        boundary = None
        if excluded:
            boundary = conn.execute('SELECT MIN(id) FROM episodes WHERE session_id=? AND turn_id IN (' +
                ','.join('?' for _ in excluded) + ')', (session_id, *excluded)).fetchone()[0]
        if boundary is not None and summary.get('through_id', 0) >= boundary:
            summary = {}  # A larger history window now contains summarized turns.
        clause = ' AND id<?' if boundary is not None else ''
        rows = conn.execute('SELECT id,turn_id,created_at,user_text,assistant_text FROM episodes WHERE session_id=? AND id>?'
            + clause + ' ORDER BY id LIMIT 16', (session_id, summary.get('through_id', 0),
                *((boundary,) if boundary is not None else ()))).fetchall()
        return summary, [dict(row) for row in rows], revision[0] if revision else '0'


def save_summary(session_id: str, through_id: int, content: str, revision: str, *, root=None) -> bool:
    with connection(write=True, root=root) as conn:
        current = conn.execute("SELECT value FROM memory_meta WHERE key='revision'").fetchone()
        if (current[0] if current else '0') != revision:
            return False  # A delete, clear or correction happened during the request.
        existing = conn.execute('SELECT through_id FROM conversation_summaries WHERE session_id=?', (session_id,)).fetchone()
        if existing and existing[0] >= through_id:
            return False
        conn.execute('INSERT OR REPLACE INTO conversation_summaries VALUES(?,?,?)', (session_id, through_id, content[:2400]))
        return True

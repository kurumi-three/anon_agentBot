"""SQLite usage ledger. No provider, report, UI or source-context dependencies."""
from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from personai.config import get_personai_dir
from personai.metrics.usage_values import Usage

TABLE = 'llm_usage'
RETENTION_DAYS = 400
_write_lock = threading.Lock()
_last_pruned: dict[str, float] = {}

_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'other',
    session_id TEXT NOT NULL DEFAULT '',
    provider_id TEXT NOT NULL DEFAULT '',
    provider_name TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    reasoning_tokens INTEGER NOT NULL DEFAULT 0,
    estimated INTEGER NOT NULL DEFAULT 0,
    streamed INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'ok',
    latency_ms INTEGER,
    cache_reported INTEGER NOT NULL DEFAULT 0,
    served_model TEXT NOT NULL DEFAULT ''
)
"""

# Columns added after the first release, with their DDL; an older usage.db
# gains them on its next write.
_ADDED_COLUMNS = {
    'cache_reported': 'cache_reported INTEGER NOT NULL DEFAULT 0',
    # The model the vendor's reply named, when it named one (2026-11-16):
    # a relay may answer with another model than the one asked for.
    'served_model': "served_model TEXT NOT NULL DEFAULT ''",
}


def db_path() -> Path:
    return (get_personai_dir() / 'usage.db').resolve()


def append(usage: Usage, *, source: str, session_id: str = '',
           provider_id: str = '', provider_name: str = '', model: str = '',
           streamed: bool = False, status: str = 'ok', latency_ms=None,
           served_model: str = '') -> None:
    """Append one call. Schema and rows remain compatible with existing usage.db."""
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    with _write_lock, contextlib.closing(sqlite3.connect(path, timeout=3.0)) as conn:
        conn.execute('PRAGMA busy_timeout = 3000')
        conn.execute('PRAGMA journal_mode = WAL')
        # Idempotent DDL also handles a database cleared/replaced while the app
        # stays open; a path-only schema cache cannot detect that replacement.
        conn.execute(_SCHEMA)
        present = {r[1] for r in conn.execute(f'PRAGMA table_info({TABLE})')}
        for name, ddl in _ADDED_COLUMNS.items():
            if name not in present:
                conn.execute(f'ALTER TABLE {TABLE} ADD COLUMN {ddl}')
        conn.execute(f'CREATE INDEX IF NOT EXISTS idx_llm_usage_session ON {TABLE}(session_id)')
        conn.execute(f'CREATE INDEX IF NOT EXISTS idx_llm_usage_created ON {TABLE}(created_at)')
        conn.execute(f"""INSERT INTO {TABLE}
            (created_at, source, session_id, provider_id, provider_name, model,
             prompt_tokens, completion_tokens, cached_tokens, reasoning_tokens,
             estimated, streamed, status, latency_ms, cache_reported, served_model)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (now.strftime('%Y-%m-%dT%H:%M:%S.000Z'), str(source or 'other'), str(session_id or ''),
             str(provider_id or ''), str(provider_name or ''), str(model or ''),
             usage.prompt_tokens, usage.completion_tokens, usage.cached_tokens, usage.reasoning_tokens,
             int(usage.estimated), int(streamed), str(status or 'ok'),
             None if latency_ms is None else int(latency_ms), int(usage.cache_reported or usage.cached_tokens > 0),
             str(served_model or '').strip()[:200]))
        clock = time.monotonic()
        should_prune = clock - _last_pruned.get(str(path), float('-inf')) >= 86400
        if should_prune:
            cutoff = (now - timedelta(days=RETENTION_DAYS)).strftime('%Y-%m-%dT%H:%M:%S.000Z')
            conn.execute(f'DELETE FROM {TABLE} WHERE created_at < ?', (cutoff,))
        conn.commit()
        if should_prune:
            _last_pruned[str(path)] = clock


@contextlib.contextmanager
def read_records(since_iso: str, *, session_ids: list[str] | None = None):
    """Yield (first record time, cursor) in one read snapshot, without buffering rows.

    mode=rw supports ordinary WAL reads but refuses to create a missing database;
    query_only prevents writes. Only a missing file/table is an empty report.
    Locked/corrupt databases propagate to the UI as an error, not a fake zero.
    """
    path = db_path()
    if not path.is_file():
        yield None, iter(())
        return
    with contextlib.closing(sqlite3.connect(path.as_uri() + '?mode=rw', uri=True, timeout=3.0)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA query_only = ON')
        conn.execute('BEGIN')
        exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (TABLE,)).fetchone()
        if exists is None:
            yield None, iter(())
            return
        scope = ''
        params = ()
        if session_ids is not None:
            scope = ' WHERE session_id IN (SELECT value FROM json_each(?))'
            params = (json.dumps(session_ids),)
        first = conn.execute(f'SELECT MIN(created_at) FROM {TABLE}{scope}', params).fetchone()[0]
        date_filter = ' AND' if scope else ' WHERE'
        # The read path never alters the table: an older database without a
        # later column reads it as its default.
        present = {r[1] for r in conn.execute(f'PRAGMA table_info({TABLE})')}
        cache_column = 'cache_reported' if 'cache_reported' in present else '0'
        served_column = 'served_model' if 'served_model' in present else "''"
        rows = conn.execute(f"""SELECT {cache_column} AS cache_reported, {served_column} AS served_model,
            created_at, source, session_id, provider_id, provider_name, model,
            prompt_tokens, completion_tokens, cached_tokens, reasoning_tokens, estimated
            FROM {TABLE}{scope}{date_filter} created_at >= ? ORDER BY created_at, id""", (*params, since_iso))
        yield first, rows
